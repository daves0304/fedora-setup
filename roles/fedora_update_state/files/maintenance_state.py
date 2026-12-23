#!/usr/bin/python3
"""Per-job due state and non-executing maintenance eligibility diagnostics."""

import argparse
from contextlib import contextmanager
import fcntl
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import stat
import tempfile
import time

STATE_DIR = Path("/var/lib/fedora-setup/maintenance")
LOCK_PATH = Path("/run/lock/fedora-setup-maintenance.lock")
POWER_SUPPLY_PATH = Path("/sys/class/power_supply")
JOBS = ("security", "routine", "flatpak")
INTERVALS = {"daily": 86400, "weekly": 604800}
MAX_RECORD_BYTES = 4096


def checked_time(value):
    if type(value) is not int or not 0 < value <= 253402300799:
        raise ValueError("invalid UTC epoch timestamp")
    return value


def check_directory(directory):
    info = directory.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.geteuid():
        raise ValueError("state directory must be owned by the executing identity and not a symlink")
    if stat.S_IMODE(info.st_mode) != 0o700:
        raise ValueError("state directory must have mode 0700")


def record_path(directory, job):
    if job not in JOBS:
        raise ValueError("unknown maintenance job")
    return directory / (job + ".json")


def read_success(directory, job):
    """Return the last verified completion timestamp, or None for no record."""
    path = record_path(directory, job)
    try:
        check_directory(directory)
    except FileNotFoundError:
        return None
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except FileNotFoundError:
        return None
    with os.fdopen(fd, "rb") as stream:
        info = os.fstat(stream.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid():
            raise ValueError("state record must be an owned regular file")
        if stat.S_IMODE(info.st_mode) != 0o600 or info.st_nlink != 1:
            raise ValueError("state record must have mode 0600 and a single link")
        contents = stream.read(MAX_RECORD_BYTES + 1)
    if len(contents) > MAX_RECORD_BYTES:
        raise ValueError("state record too large")
    try:
        data = json.loads(contents)
    except (UnicodeError, ValueError) as exc:
        raise ValueError("invalid maintenance state JSON") from exc
    if (not isinstance(data, dict)
            or set(data) != {"version", "job", "last_success_epoch"}
            or type(data["version"]) is not int or data["version"] != 1
            or data["job"] != job):
        raise ValueError("unsupported or mismatched maintenance state record")
    return checked_time(data["last_success_epoch"])


def utc_text(epoch):
    return datetime.fromtimestamp(epoch, timezone.utc).isoformat()


def status(directory, job, frequency, now):
    """Evaluate due state without changing persistent state."""
    now = checked_time(now)
    if frequency not in INTERVALS:
        raise ValueError("unsupported maintenance frequency")
    last = read_success(directory, job)
    if last is not None and last > now:
        raise ValueError("last success is in the future; check system clock")
    next_due = None if last is None else checked_time(last + INTERVALS[frequency])
    return {
        "job": job,
        "frequency": frequency,
        "due": next_due is None or now >= next_due,
        "last_success_utc": None if last is None else utc_text(last),
        "next_due_utc": None if next_due is None else utc_text(next_due),
    }


def record_success(directory, job, completed_at):
    """Future transaction caller only: record verified success under the shared lock.

    Never call for a failure, deferral, interrupted transaction or mere attempt.
    This function is exercised only in isolated tests in the current increment.
    """
    completed_at = checked_time(completed_at)
    if completed_at > int(time.time()):
        raise ValueError("completion cannot be in the future")
    check_directory(directory)
    path = record_path(directory, job)
    previous = read_success(directory, job)
    if previous is not None and completed_at < previous:
        raise ValueError("completion would move success state backwards")
    if previous == completed_at:
        return
    payload = {"version": 1, "job": job, "last_success_epoch": completed_at}
    fd, temporary = tempfile.mkstemp(prefix="." + job + "-", dir=directory)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            os.fchmod(stream.fileno(), 0o600)
            json.dump(payload, stream, sort_keys=True)
            stream.write("\n")
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
        dir_fd = os.open(directory, os.O_DIRECTORY | os.O_RDONLY | os.O_NOFOLLOW)
        try:
            os.fsync(dir_fd)
        finally:
            os.close(dir_fd)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def mains_power_state(directory=POWER_SUPPLY_PATH):
    """Require positive Linux Mains/online evidence, not absence of a battery."""
    known_offline = False
    uncertain = False
    try:
        for supply in directory.iterdir():
            try:
                kind = (supply / "type").read_text().strip()
                if kind != "Mains":
                    continue
                online = (supply / "online").read_text().strip()
                if online == "1":
                    return "mains_online"
                if online == "0":
                    known_offline = True
                else:
                    uncertain = True
            except (OSError, UnicodeError):
                uncertain = True
    except OSError:
        return "unknown"
    return "mains_offline" if known_offline and not uncertain else "unknown"


@contextmanager
def shared_maintenance_lock(path=LOCK_PATH):
    """Use the same nonblocking flock as the currently blocked services.

    A busy lock is a normal deferral. Other errors are not contention.
    Keep the lock file in place: removing it could split the shared lock.
    """
    fd = os.open(path, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW |
                 os.O_NONBLOCK | os.O_CLOEXEC, 0o600)
    try:
        info = os.fstat(fd)
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid()
                or stat.S_IMODE(info.st_mode) & 0o022 or info.st_nlink != 1):
            raise ValueError("maintenance lock must be an owned, protected regular file")
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            yield False
            return
        try:
            current = path.lstat()
            if (current.st_dev, current.st_ino) != (info.st_dev, info.st_ino):
                raise ValueError("maintenance lock identity changed")
            yield True
        finally:
            fcntl.flock(fd, fcntl.LOCK_UN)
    finally:
        os.close(fd)


def eligibility(job, automatic, due_probe, requires_ac, power_probe,
                lock_factory, trust_probe):
    """Decision-only diagnostic; no transaction or success-recording call.

    Test fixtures can supply a positive trust result. The real CLI always
    supplies a closed gate. An eligible test result is not authorisation.
    """
    if job not in JOBS:
        raise ValueError("unknown maintenance job")
    if type(automatic) is not bool or type(requires_ac) is not bool:
        raise ValueError("eligibility policy must use booleans")
    result = {"job": job, "outcome": "deferred", "reason": None,
              "due": None, "power": "not_checked", "lock": "not_checked",
              "trust_gate": "not_checked"}
    if not automatic:
        result["reason"] = "automatic_policy_disabled"
        return result
    result["due"] = due_probe()
    if type(result["due"]) is not bool:
        raise ValueError("due-state probe must return a boolean")
    if not result["due"]:
        result["reason"] = "not_due"
        return result
    if requires_ac:
        result["power"] = power_probe()
        if result["power"] != "mains_online":
            result["reason"] = ("mains_offline" if result["power"] == "mains_offline"
                                else "power_unknown")
            return result
    else:
        result["power"] = "not_required"
    with lock_factory() as acquired:
        if not acquired:
            result["lock"] = "busy"
            result["reason"] = "lock_busy"
            return result
        result["lock"] = "acquired"
        # A different job may have completed, or power may have changed,
        # between our initial observations and acquisition of the lock.
        result["due"] = due_probe()
        if type(result["due"]) is not bool:
            raise ValueError("due-state probe must return a boolean")
        if not result["due"]:
            result["reason"] = "not_due_after_lock"
            return result
        if requires_ac:
            result["power"] = power_probe()
            if result["power"] != "mains_online":
                result["reason"] = ("mains_offline" if result["power"] == "mains_offline"
                                    else "power_unknown")
                return result
        trusted = trust_probe()
        if type(trusted) is not bool:
            raise ValueError("trust probe must return a boolean")
        result["trust_gate"] = "verified" if trusted else "closed"
        result["outcome"] = "eligible" if trusted else "blocked"
        result["reason"] = "checks_passed" if trusted else "package_trust_incomplete"
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("job", choices=JOBS)
    parser.add_argument("frequency", choices=INTERVALS)
    parser.add_argument("--eligibility", action="store_true",
                        help="probe eligibility without executing maintenance")
    parser.add_argument("--automatic", choices=("true", "false"))
    parser.add_argument("--requires-ac", choices=("true", "false"))
    args = parser.parse_args()
    if args.eligibility and (args.automatic is None or args.requires_ac is None):
        parser.error("--eligibility requires --automatic and --requires-ac")
    if not args.eligibility and (args.automatic is not None or args.requires_ac is not None):
        parser.error("eligibility policy arguments require --eligibility")
    if os.geteuid() != 0:
        parser.exit(1, "maintenance state inspection requires root\n")
    try:
        # The lifecycle state parent is shared with initialisation.
        try:
            check_directory(STATE_DIR.parent)
        except FileNotFoundError:
            pass
        def due_status():
            return status(STATE_DIR, args.job, args.frequency, int(time.time()))
        if args.eligibility:
            result = eligibility(args.job, args.automatic == "true",
                                 lambda: due_status()["due"], args.requires_ac == "true",
                                 mains_power_state, shared_maintenance_lock,
                                 lambda: False)  # No package-authorisation path exists.
        else:
            result = due_status()
        print(json.dumps(result))
    except (OSError, ValueError) as exc:
        parser.exit(1, f"{args.job}: cannot establish maintenance state or eligibility: {exc}\n")


if __name__ == "__main__":
    main()
