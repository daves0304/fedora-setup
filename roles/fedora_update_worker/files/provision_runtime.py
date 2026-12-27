"""Provision one root-owned RPM preview runtime under the maintenance lock."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import shutil
import stat
import sys
import tempfile
import types

RUNTIME = Path("/var/lib/fedora-setup/maintenance-worker")
FILES = ("initialise.yml", "maintenance_state.py", "policy.json",
         "preview_command.yml", "rpm-preview.yml", "rpm_preview_worker.py", "validate.yml")
MANIFEST = "runtime-manifest.json"


class RuntimeBusy(Exception):
    pass


def owned_directory(path):
    info = path.lstat()
    if (not stat.S_ISDIR(info.st_mode) or info.st_uid != os.geteuid()
            or info.st_gid != os.getegid() or stat.S_IMODE(info.st_mode) != 0o700):
        raise ValueError("unsafe runtime directory: " + path.name)


def read_owned(path):
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except FileNotFoundError:
        return None
    with os.fdopen(fd, "rb") as stream:
        info = os.fstat(stream.fileno())
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid()
                or info.st_gid != os.getegid() or stat.S_IMODE(info.st_mode) != 0o600
                or info.st_nlink != 1):
            raise ValueError("unsafe runtime file: " + path.name)
        return stream.read()


def desired_bundle(files):
    if not isinstance(files, dict) or set(files) != set(FILES):
        raise ValueError("incomplete runtime bundle")
    if any(not isinstance(value, str) for value in files.values()):
        raise ValueError("runtime bundle must contain text files")
    bundle = {name: files[name].encode("utf-8") for name in FILES}
    manifest = {"version": 1, "sha256": {
        name: hashlib.sha256(value).hexdigest() for name, value in bundle.items()}}
    bundle[MANIFEST] = (json.dumps(manifest, sort_keys=True, indent=2) + "\n").encode()
    return bundle


def atomic_write(path, data):
    fd, temp = tempfile.mkstemp(prefix=".provision-", dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as stream:
            os.fchmod(stream.fileno(), 0o600)
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temp, path)
    finally:
        if os.path.exists(temp):
            os.unlink(temp)


def sync_directory(path):
    fd = os.open(path, os.O_DIRECTORY | os.O_RDONLY | os.O_NOFOLLOW)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def provision(runtime, files, lock_factory, check=False):
    bundle = desired_bundle(files)

    def inspect():
        owned_directory(runtime.parent)
        try:
            owned_directory(runtime)
        except FileNotFoundError:
            return True, list(bundle), False
        changed = [name for name, content in bundle.items()
                   if read_owned(runtime / name) != content]
        cache = runtime / "__pycache__"
        try:
            info = cache.lstat()
        except FileNotFoundError:
            cache_exists = False
        else:
            if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.geteuid():
                raise ValueError("unsafe runtime bytecode cache")
            cache_exists = True
        return False, changed, cache_exists

    def report(create, changed, cache, outcome):
        return {"outcome": outcome, "changed": bool(create or changed or cache),
                "directory_created": create, "files_changed": changed,
                "cache_removed": cache}

    if check:
        # No runtime mutation or lock acquisition in check mode.
        return report(*inspect(), "checked")
    with lock_factory() as acquired:
        if not acquired:
            raise RuntimeBusy("shared maintenance lock busy; provisioning deferred")
        create, changed, cache = inspect()
        if create:
            runtime.mkdir(mode=0o700)
            sync_directory(runtime.parent)
        # Always publish manifest last. A partially updated runtime fails
        # verification until a complete subsequent provisioning repairs it.
        for name in FILES:
            if name in changed:
                atomic_write(runtime / name, bundle[name])
        if cache:
            shutil.rmtree(runtime / "__pycache__")
        if create or changed or cache:
            sync_directory(runtime)
        if MANIFEST in changed:
            atomic_write(runtime / MANIFEST, bundle[MANIFEST])
            sync_directory(runtime)
        return report(create, changed, cache, "applied")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true")
    args = parser.parse_args()
    try:
        if os.geteuid() != 0 or os.getegid() != 0:
            raise ValueError("runtime provisioning requires root")
        files = json.load(sys.stdin)
        # The state helper is supplied from the same trusted checkout as the
        # provisioning code; reuse its existing validated flock implementation.
        module = types.ModuleType("maintenance_state")
        exec(compile(files["maintenance_state.py"], "maintenance_state.py", "exec"),
             module.__dict__)
        result = provision(RUNTIME, files, module.shared_maintenance_lock, args.check)
    except RuntimeBusy as exc:
        result = {"outcome": "deferred", "reason": str(exc), "changed": False}
    except (OSError, ValueError, TypeError, KeyError) as exc:
        result = {"outcome": "error", "reason": str(exc), "changed": False}
    print(json.dumps(result))


if __name__ == "__main__":
    main()
