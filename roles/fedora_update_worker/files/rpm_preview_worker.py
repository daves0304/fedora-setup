#!/usr/bin/python3
"""Root-owned RPM preview worker. No installation or success-recording mode."""
import argparse
from contextlib import contextmanager
import ctypes
import hashlib
import json
import os
from pathlib import Path
import stat
import signal
import subprocess
import sys
import time

RUNTIME = Path("/var/lib/fedora-setup/maintenance-worker")
RUNTIME_FILES = ("rpm_preview_worker.py", "maintenance_state.py", "policy.json",
                 "rpm-preview.yml", "initialise.yml", "validate.yml", "preview_command.yml")
JOBS = ("security", "routine")
MANIFEST = "runtime-manifest.json"


def validate_runtime_manifest(runtime):
    manifest_path = runtime / MANIFEST
    for name in (*RUNTIME_FILES, MANIFEST):
        path = runtime / name
        info = path.lstat()
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid()
                or info.st_gid != os.getegid() or stat.S_IMODE(info.st_mode) != 0o600
                or info.st_nlink != 1):
            raise ValueError("unsafe maintenance runtime file: " + name)
    raw = manifest_path.read_bytes()
    manifest = json.loads(raw)
    if (not isinstance(manifest, dict) or set(manifest) != {"version", "sha256"}
            or type(manifest["version"]) is not int or manifest["version"] != 1
            or not isinstance(manifest["sha256"], dict)
            or set(manifest["sha256"]) != set(RUNTIME_FILES)):
        raise ValueError("invalid maintenance runtime manifest")
    for name in RUNTIME_FILES:
        if hashlib.sha256((runtime / name).read_bytes()).hexdigest() != manifest["sha256"][name]:
            raise ValueError("maintenance runtime content mismatch: " + name)
    return hashlib.sha256(raw).hexdigest()


def require_runtime():
    if os.geteuid() != 0:
        raise ValueError("preview worker requires root")
    if Path(__file__).absolute().parent != RUNTIME:
        raise ValueError("run the installed root-owned preview worker")
    for directory in (RUNTIME.parent, RUNTIME):
        info = directory.lstat()
        if not stat.S_ISDIR(info.st_mode) or info.st_uid != 0 or info.st_gid != 0 or stat.S_IMODE(info.st_mode) != 0o700:
            raise ValueError("unsafe maintenance runtime directory")
    return validate_runtime_manifest(RUNTIME)


def evaluate_preview(state, job, policy, due_probe, power_probe, lock_factory, run_preview):
    """Run preview only while eligibility's shared lock is continuously held."""
    if job not in JOBS:
        raise ValueError("RPM preview supports security and routine only")
    completed = False

    def preview_with_closed_gate():
        nonlocal completed
        run_preview(job)
        completed = True
        return False  # Intentionally no authorisation even after a successful preview.

    result = state.eligibility(job, policy["automatic"], due_probe,
                               policy["requires_ac"], power_probe,
                               lock_factory, preview_with_closed_gate)
    result["preview_completed"] = completed
    return result


class PreviewInterrupted(Exception):
    def __init__(self, signum):
        self.signum = signum
        super().__init__(f"preview interrupted by {signal.Signals(signum).name}; child group stopped")


class PreviewProcessError(Exception):
    pass


@contextmanager
def linux_subreaper():
    """Reap descendants orphaned within our supervised Linux process group."""
    libc = ctypes.CDLL(None, use_errno=True)
    previous = ctypes.c_int()
    if libc.prctl(37, ctypes.byref(previous), 0, 0, 0) != 0:  # PR_GET_CHILD_SUBREAPER
        raise OSError(ctypes.get_errno(), "cannot inspect child subreaper state")
    if libc.prctl(36, 1, 0, 0, 0) != 0:  # PR_SET_CHILD_SUBREAPER
        raise OSError(ctypes.get_errno(), "cannot establish child subreaper")
    try:
        yield
    finally:
        if libc.prctl(36, previous.value, 0, 0, 0) != 0:
            raise OSError(ctypes.get_errno(), "cannot restore child subreaper state")


def group_exists(pgid):
    try:
        os.killpg(pgid, 0)
    except ProcessLookupError:
        return False
    return True


def signal_group(pgid, signum):
    try:
        os.killpg(pgid, signum)
    except ProcessLookupError:
        pass


def reap_adopted_group(pgid):
    # Call only after Popen.poll() has reaped its direct child.
    while True:
        try:
            reaped, _ = os.waitpid(-pgid, os.WNOHANG)
        except ChildProcessError:
            return
        if not reaped:
            return


def run_supervised(argv, *, cwd=None, env=None, grace_seconds=5):
    """Keep control until the child and its original process group are gone.

    Signals record a cancellation request instead of unwinding the lock.
    Descendants that escape this process group and SIGKILL of the worker
    itself are deliberately not claimed as contained by this preview worker.
    """
    requested = []
    watched = (signal.SIGINT, signal.SIGTERM, signal.SIGHUP)
    previous = {sig: signal.getsignal(sig) for sig in watched}

    def request_stop(signum, _frame):
        requested.append(signum)

    def monitor(process, *, forced_cleanup=False):
        pgid = process.pid  # start_new_session creates this process group.
        deadline = None
        escalated = False
        unexpected = forced_cleanup
        while True:
            rc = process.poll()
            if rc is not None:
                reap_adopted_group(pgid)
                if not group_exists(pgid):
                    return rc, unexpected
                if not requested and deadline is None:
                    unexpected = True
            if requested or unexpected:
                if deadline is None:
                    signal_group(pgid, signal.SIGTERM)
                    deadline = time.monotonic() + grace_seconds
                elif not escalated and (time.monotonic() >= deadline or len(requested) > 1):
                    signal_group(pgid, signal.SIGKILL)
                    escalated = True
                # No finite cleanup timeout: if a group member has not exited,
                # do not return to the caller and release the maintenance lock.
            time.sleep(0.05)

    with linux_subreaper():
        try:
            for sig in watched:
                signal.signal(sig, request_stop)
            if requested:
                raise PreviewInterrupted(requested[0])
            process = subprocess.Popen(argv, cwd=cwd, env=env,
                                       stdin=subprocess.DEVNULL, start_new_session=True)
            try:
                rc, unexpected = monitor(process)
            except BaseException:
                # Unexpected Python exceptions after launch also drain the
                # process group before the outer lock context unwinds.
                monitor(process, forced_cleanup=True)
                raise
            if requested:
                raise PreviewInterrupted(requested[0])
            if unexpected:
                raise PreviewProcessError("preview leader exited with surviving group members; group stopped")
            if rc:
                raise subprocess.CalledProcessError(rc, argv)
        finally:
            for sig, handler in previous.items():
                signal.signal(sig, handler)


def run_installed_preview(job, expected_manifest):
    # Called only inside the shared maintenance lock. Refuse if provisioning
    # changed any part of the runtime during initial eligibility checks.
    if require_runtime() != expected_manifest:
        raise ValueError("maintenance runtime changed before lock acquisition; retry")
    # No inherited Ansible/Python settings, no user checkout, no shell.
    env = {"PATH": "/usr/sbin:/usr/bin", "HOME": "/root", "USER": "root",
           "LOGNAME": "root", "LANG": "C.UTF-8", "LC_ALL": "C.UTF-8",
           "ANSIBLE_NOCOLOR": "1", "ANSIBLE_STDOUT_CALLBACK": "default"}
    run_supervised(
        ["/usr/bin/ansible-playbook", "-i", "localhost,", "-c", "local",
         "-e", "@" + str(RUNTIME / "policy.json"),
         "-e", json.dumps({"maintenance_preview_job": job}),
         str(RUNTIME / "rpm-preview.yml")],
        cwd=RUNTIME, env=env)


def load_state_helper(runtime):
    # The installed runtime contains source, not managed Python caches.
    # Provisioning removes any bytecode left by older workers.
    sys.dont_write_bytecode = True
    sys.path.insert(0, str(runtime))
    import maintenance_state as state
    return state


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("job", choices=JOBS)
    args = parser.parse_args()
    try:
        expected_manifest = require_runtime()
        # Isolated Python mode excludes the script directory; add only the
        # validated root-owned runtime directory.
        state = load_state_helper(RUNTIME)
        with (RUNTIME / "policy.json").open(encoding="utf-8") as stream:
            policy = json.load(stream)
        if require_runtime() != expected_manifest:
            raise ValueError("maintenance runtime changed during initial policy read; retry")
        job_policy = policy["maintenance_preview_jobs"][args.job]
        frequency = job_policy["frequency"]
        if frequency not in state.INTERVALS:
            raise ValueError("invalid worker frequency")
        eligible_policy = {"automatic": job_policy["automatic"],
                           "requires_ac": policy["maintenance_requires_ac"]}
        state.check_directory(state.STATE_DIR.parent)
        result = evaluate_preview(
            state, args.job, eligible_policy,
            lambda: state.status(state.STATE_DIR, args.job, frequency, int(time.time()))["due"],
            state.mains_power_state, state.shared_maintenance_lock,
            lambda job: run_installed_preview(job, expected_manifest))
        print(json.dumps(result))
    except PreviewInterrupted as exc:
        parser.exit(128 + exc.signum, f"RPM preview interrupted: {exc}; no success recorded\\n")
    except (OSError, ValueError, KeyError, subprocess.CalledProcessError, PreviewProcessError) as exc:
        parser.exit(1, f"RPM preview refused or failed: {exc}\n")


if __name__ == "__main__":
    main()
