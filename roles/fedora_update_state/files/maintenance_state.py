#!/usr/bin/python3
"""Persistent per-job success state; the command-line interface is read-only."""

import argparse
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import stat
import tempfile
import time

STATE_DIR = Path("/var/lib/fedora-setup/maintenance")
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


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("job", choices=JOBS)
    parser.add_argument("frequency", choices=INTERVALS)
    args = parser.parse_args()
    if os.geteuid() != 0:
        parser.exit(1, "maintenance state inspection requires root\n")
    try:
        # The lifecycle state parent is shared with initialisation.
        try:
            check_directory(STATE_DIR.parent)
        except FileNotFoundError:
            pass
        print(json.dumps(status(STATE_DIR, args.job, args.frequency, int(time.time()))))
    except (OSError, ValueError) as exc:
        parser.exit(1, f"{args.job}: cannot establish maintenance due state: {exc}\n")


if __name__ == "__main__":
    main()
