#!/usr/bin/python3
"""Root-owned RPM preview worker. No installation or success-recording mode."""
import argparse
import json
import os
from pathlib import Path
import stat
import subprocess
import sys
import time

RUNTIME = Path("/var/lib/fedora-setup/maintenance-worker")
RUNTIME_FILES = ("rpm_preview_worker.py", "maintenance_state.py", "policy.json",
                 "rpm-preview.yml", "initialise.yml", "validate.yml", "preview_command.yml")
JOBS = ("security", "routine")


def require_runtime():
    if os.geteuid() != 0:
        raise ValueError("preview worker requires root")
    if Path(__file__).absolute().parent != RUNTIME:
        raise ValueError("run the installed root-owned preview worker")
    for directory in (RUNTIME.parent, RUNTIME):
        info = directory.lstat()
        if not stat.S_ISDIR(info.st_mode) or info.st_uid != 0 or info.st_gid != 0 or stat.S_IMODE(info.st_mode) != 0o700:
            raise ValueError("unsafe maintenance runtime directory")
    for name in RUNTIME_FILES:
        info = (RUNTIME / name).lstat()
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != 0 or info.st_gid != 0
                or stat.S_IMODE(info.st_mode) != 0o600 or info.st_nlink != 1):
            raise ValueError("unsafe maintenance runtime file: " + name)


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


def run_installed_preview(job):
    # No inherited Ansible/Python settings, no user checkout, no shell.
    env = {"PATH": "/usr/sbin:/usr/bin", "HOME": "/root", "USER": "root",
           "LOGNAME": "root", "LANG": "C.UTF-8", "LC_ALL": "C.UTF-8",
           "ANSIBLE_NOCOLOR": "1", "ANSIBLE_STDOUT_CALLBACK": "default"}
    subprocess.run(
        ["/usr/bin/ansible-playbook", "-i", "localhost,", "-c", "local",
         "-e", "@" + str(RUNTIME / "policy.json"),
         "-e", json.dumps({"maintenance_preview_job": job}),
         str(RUNTIME / "rpm-preview.yml")],
        cwd=RUNTIME, env=env, stdin=subprocess.DEVNULL, check=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("job", choices=JOBS)
    args = parser.parse_args()
    try:
        require_runtime()
        # Isolated Python mode excludes the script directory; add only the
        # validated root-owned runtime directory.
        sys.path.insert(0, str(RUNTIME))
        import maintenance_state as state
        with (RUNTIME / "policy.json").open(encoding="utf-8") as stream:
            policy = json.load(stream)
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
            state.mains_power_state, state.shared_maintenance_lock, run_installed_preview)
        print(json.dumps(result))
    except (OSError, ValueError, KeyError, subprocess.CalledProcessError) as exc:
        parser.exit(1, f"RPM preview refused or failed: {exc}\n")


if __name__ == "__main__":
    main()
