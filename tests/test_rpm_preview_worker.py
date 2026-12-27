"""Test the RPM preview worker and shared preview command without real packages."""
import base64
from contextlib import redirect_stdout
import hashlib
import io
import json
from pathlib import Path
import subprocess
import sys
import tempfile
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
