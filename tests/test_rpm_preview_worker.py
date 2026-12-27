"""Test the RPM preview worker and shared preview command without real packages."""
import base64
from contextlib import redirect_stdout
import hashlib
import io
import json
import os
import signal
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

import yaml

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "roles/fedora_update_state/files"))
sys.path.insert(0, str(ROOT / "roles/fedora_update_worker/files"))
import maintenance_state as state
import rpm_preview_worker as worker

COMMAND = yaml.safe_load((ROOT / "roles/fedora_package_trust/tasks/preview_command.yml").read_text())[0]["ansible.builtin.command"]["argv"][2]


class WorkerTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.directory = Path(self.temp.name)
        self.lock = self.directory / "maintenance.lock"

    def evaluate(self, callback, automatic=True):
        return worker.evaluate_preview(state, "security",
            {"automatic": automatic, "requires_ac": True}, lambda: True,
            lambda: "mains_online", lambda: state.shared_maintenance_lock(self.lock), callback)

    def test_preview_holds_real_lock_and_stays_blocked(self):
        def callback(job):
            self.assertEqual(job, "security")
            with state.shared_maintenance_lock(self.lock) as acquired:
                self.assertFalse(acquired)
        result = self.evaluate(callback)
        self.assertTrue(result["preview_completed"])
        self.assertEqual(result["outcome"], "blocked")
        self.assertEqual(result["trust_gate"], "closed")
        with state.shared_maintenance_lock(self.lock) as acquired:
            self.assertTrue(acquired)
        self.assertEqual(list(self.directory.iterdir()), [self.lock])

    def test_busy_and_policy_disabled_do_not_preview(self):
        forbidden = lambda job: self.fail("preview should not be called")
        result = self.evaluate(forbidden, automatic=False)
        self.assertEqual(result["reason"], "automatic_policy_disabled")
        self.assertFalse(result["preview_completed"])
        with state.shared_maintenance_lock(self.lock):
            result = self.evaluate(forbidden)
        self.assertEqual(result["reason"], "lock_busy")
        self.assertFalse(result["preview_completed"])

    def test_preview_failure_releases_lock(self):
        def callback(job):
            raise subprocess.CalledProcessError(1, "test")
        with self.assertRaises(subprocess.CalledProcessError):
            self.evaluate(callback)
        with state.shared_maintenance_lock(self.lock) as acquired:
            self.assertTrue(acquired)


class RuntimeCacheTests(unittest.TestCase):
    def test_runtime_helper_import_does_not_create_bytecode(self):
        with tempfile.TemporaryDirectory() as directory:
            runtime = Path(directory)
            source = ROOT / "roles/fedora_update_state/files/maintenance_state.py"
            (runtime / source.name).write_bytes(source.read_bytes())
            worker_source = ROOT / "roles/fedora_update_worker/files/rpm_preview_worker.py"
            driver = """
import pathlib, runpy, sys
# Deliberately omit -B: the worker must inhibit its own cache creation.
namespace = runpy.run_path(sys.argv[1])
module = namespace['load_state_helper'](pathlib.Path(sys.argv[2]))
assert sys.dont_write_bytecode
assert pathlib.Path(module.__file__).parent == pathlib.Path(sys.argv[2])
"""
            # -I prevents inherited Python options from making this a false pass.
            subprocess.run([sys.executable, "-I", "-c", driver,
                            str(worker_source), str(runtime)], check=True)
            self.assertEqual([p.name for p in runtime.iterdir()], ["maintenance_state.py"])


class InterruptionTests(unittest.TestCase):
    """Use only throwaway Python children and a temporary real flock."""
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.directory = Path(self.temp.name)
        self.lock = self.directory / "lock"
        self.ready = self.directory / "ready"
        self.stopping = self.directory / "stopping"

    def wait_for(self, path, timeout=8):
        deadline = time.monotonic() + timeout
        while not path.exists() or not path.read_text().strip():
            if time.monotonic() >= deadline:
                self.fail("timed out waiting for " + path.name)
            time.sleep(0.02)

    def start_driver(self, child_code, grace):
        driver_code = """
import pathlib, sys
sys.path[:0] = [sys.argv[1], sys.argv[2]]
import maintenance_state as state
import rpm_preview_worker as worker
with state.shared_maintenance_lock(pathlib.Path(sys.argv[3])) as acquired:
    assert acquired
    try:
        worker.run_supervised([sys.executable, '-c', sys.argv[4], sys.argv[5], sys.argv[6]],
                              grace_seconds=float(sys.argv[7]))
    except worker.PreviewInterrupted as exc:
        sys.exit(128 + exc.signum)
    except worker.PreviewProcessError:
        sys.exit(2)
"""
        driver = subprocess.Popen([sys.executable, "-B", "-c", driver_code,
            str(ROOT / "roles/fedora_update_state/files"),
            str(ROOT / "roles/fedora_update_worker/files"), str(self.lock),
            child_code, str(self.ready), str(self.stopping), str(grace)],
            start_new_session=True)

        def cleanup():
            if driver.poll() is None:
                if self.ready.exists():
                    try:
                        os.killpg(int(self.ready.read_text().strip()), signal.SIGKILL)
                    except (ValueError, ProcessLookupError):
                        pass
                driver.kill()
                driver.wait(timeout=5)
        self.addCleanup(cleanup)
        self.wait_for(self.ready)
        return driver

    def assert_lock_busy(self):
        with state.shared_maintenance_lock(self.lock) as acquired:
            self.assertFalse(acquired)

    def assert_lock_free_and_group_gone(self):
        self.assertFalse(worker.group_exists(int(self.ready.read_text())))
        with state.shared_maintenance_lock(self.lock) as acquired:
            self.assertTrue(acquired)

    def test_normal_supervised_exit_restores_handlers(self):
        watched = (signal.SIGINT, signal.SIGTERM, signal.SIGHUP)
        before = [signal.getsignal(sig) for sig in watched]
        worker.run_supervised([sys.executable, '-c', 'pass'])
        self.assertEqual([signal.getsignal(sig) for sig in watched], before)

    def test_supervised_nonzero_exit_propagates(self):
        with self.assertRaises(subprocess.CalledProcessError) as error:
            worker.run_supervised([sys.executable, '-c', 'raise SystemExit(7)'])
        self.assertEqual(error.exception.returncode, 7)

    def test_sigint_graceful_shutdown_retains_lock(self):
        child = """
import os, pathlib, signal, sys, time
def stop(sig, frame):
    pathlib.Path(sys.argv[2]).write_text('stopping')
    ack = pathlib.Path(sys.argv[2] + '.ack')
    deadline = time.monotonic() + 6
    while not ack.exists() and time.monotonic() < deadline:
        time.sleep(0.05)
    sys.exit(0)
signal.signal(signal.SIGTERM, stop)
pathlib.Path(sys.argv[1]).write_text(str(os.getpid()))
while True:
    time.sleep(0.1)
"""
        process = self.start_driver(child, 8)
        self.assert_lock_busy()
        process.send_signal(signal.SIGINT)
        self.wait_for(self.stopping)
        self.assert_lock_busy()
        Path(str(self.stopping) + '.ack').touch()
        self.assertEqual(process.wait(timeout=8), 128 + signal.SIGINT)
        self.assert_lock_free_and_group_gone()

    def test_sigterm_escalates_for_ignoring_descendants(self):
        child = """
import os, pathlib, signal, subprocess, sys, time
def ignore(sig, frame):
    pathlib.Path(sys.argv[2]).write_text('ignoring')
signal.signal(signal.SIGTERM, ignore)
subprocess.Popen([sys.executable, '-c',
    'import signal,time; signal.signal(signal.SIGTERM,signal.SIG_IGN); time.sleep(30)'])
time.sleep(0.2)
pathlib.Path(sys.argv[1]).write_text(str(os.getpid()))
while True:
    time.sleep(0.1)
"""
        process = self.start_driver(child, 2)
        process.send_signal(signal.SIGTERM)
        self.wait_for(self.stopping)
        self.assert_lock_busy()
        self.assertEqual(process.wait(timeout=8), 128 + signal.SIGTERM)
        self.assert_lock_free_and_group_gone()

    def test_sighup_and_repeated_interrupt(self):
        child = """
import os, pathlib, signal, sys, time
def ignore(sig, frame):
    pathlib.Path(sys.argv[2]).write_text('ignoring')
signal.signal(signal.SIGTERM, ignore)
pathlib.Path(sys.argv[1]).write_text(str(os.getpid()))
while True:
    time.sleep(0.1)
"""
        process = self.start_driver(child, 30)
        process.send_signal(signal.SIGHUP)
        self.wait_for(self.stopping)
        self.assert_lock_busy()
        process.send_signal(signal.SIGINT)
        self.assertEqual(process.wait(timeout=8), 128 + signal.SIGHUP)
        self.assert_lock_free_and_group_gone()

    def test_orphaned_group_members_are_drained_on_leader_exit(self):
        child = """
import os, pathlib, subprocess, sys, time
subprocess.Popen([sys.executable, '-c',
    'import signal,time; signal.signal(signal.SIGTERM,signal.SIG_IGN); time.sleep(30)'])
time.sleep(0.2)
pathlib.Path(sys.argv[1]).write_text(str(os.getpid()))
"""
        process = self.start_driver(child, 0.3)
        self.assertEqual(process.wait(timeout=8), 2)
        self.assert_lock_free_and_group_gone()


class SharedPreviewTests(unittest.TestCase):
    def run_command(self, mode, digest=None, mismatched=False):
        data = b"fixture key material"
        policy = {"fedora": {"key_data": base64.b64encode(data).decode(),
                             "sha256": digest or hashlib.sha256(data).hexdigest()}}
        calls = []
        def fake_run(args, **kwargs):
            calls.append(args)
            if args[0] == "rpm":
                return subprocess.CompletedProcess(args, 1, "", "")
            if any(x.startswith("--dump-repo-config=") for x in args):
                key = next(x.split("=", 2)[-1] for x in args if x.startswith("--setopt=fedora.gpgkey="))
                output = "pkg_gpgcheck = 1\ngpgkey = " + ("wrong" if mismatched else key)
                return subprocess.CompletedProcess(args, 0, output, "")
            self.assertIn("--assumeno", args)
            self.assertIn("--setopt=assumeyes=False", args)
            self.assertIn("--disable-repo=*", args)
            self.assertIn("--enable-repo=fedora", args)
            return subprocess.CompletedProcess(args, 1, "Transaction Summary\nOperation aborted", "")
        out = io.StringIO()
        with patch.object(sys, "argv", ["preview", mode]), patch.object(sys, "stdin", io.StringIO(json.dumps(policy))), patch.object(subprocess, "run", fake_run), redirect_stdout(out):
            exec(compile(COMMAND, "<shared preview>", "exec"), {})
        return json.loads(out.getvalue()), calls

    def test_security_preview_declines_and_uses_security_filter(self):
        result, calls = self.run_command("security")
        self.assertTrue(result["verified"])
        self.assertIn("--security", calls[-1])
        self.assertFalse(any("install" in args for args in calls))

    def test_routine_preview_declines_without_security_filter(self):
        result, calls = self.run_command("routine")
        self.assertTrue(result["verified"])
        self.assertNotIn("--security", calls[-1])
        self.assertFalse(any("install" in args for args in calls))

    def test_qualification_preserves_absent_package_probe(self):
        result, calls = self.run_command("qualification")
        self.assertTrue(result["verified"])
        self.assertTrue(result["declined"])
        self.assertTrue(result["package_absent"])
        self.assertTrue(any("install" in args for args in calls))

    def test_bad_digest_binding_or_mode_refuses(self):
        for mode, digest, mismatch in (("security", "bad", False),
                                        ("routine", None, True),
                                        ("install", None, False)):
            with self.assertRaises(ValueError):
                self.run_command(mode, digest, mismatch)


if __name__ == "__main__":
    unittest.main(verbosity=2)
