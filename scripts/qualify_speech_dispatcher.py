#!/usr/bin/env python3
"""Non-root, silent qualification of a private Speech Dispatcher instance."""

import json
import os
from pathlib import Path
import signal
import socket
import subprocess
import tempfile
import time

DISPATCHER = Path("/usr/bin/speech-dispatcher")
DUMMY = Path("/usr/lib64/speech-dispatcher-modules/sd_dummy")
MODULE = "qualification-dummy"


def read_modules(stream):
    """Parse a bounded SSIP multiline success reply, not arbitrary text."""
    modules = []
    code = None
    for _ in range(32):
        line = stream.readline(1024)
        if not line.endswith(b"\r\n") or len(line) < 6:
            raise ValueError("incomplete SSIP response")
        if not line[:3].isdigit() or line[:1] != b"2":
            raise ValueError("SSIP command refused")
        if code is None:
            code = line[:3]
        if line[:3] != code:
            raise ValueError("inconsistent SSIP response code")
        if line[3:4] == b" ":
            return modules
        if line[3:4] != b"-":
            raise ValueError("invalid SSIP reply separator")
        modules.append(line[4:-2].decode("ascii"))
    raise ValueError("SSIP reply exceeds limit")


def require_modules(modules):
    if modules != [MODULE]:
        raise ValueError("unexpected exposed output module set")


def query(proc, endpoint):
    deadline = time.monotonic() + 15
    while time.monotonic() < deadline:
        if proc.poll() is not None:
            raise RuntimeError("private dispatcher exited before query")
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as client:
            client.settimeout(3)
            try:
                client.connect(str(endpoint))
            except (FileNotFoundError, ConnectionRefusedError):
                time.sleep(0.1)
                continue
            client.sendall(b"LIST OUTPUT_MODULES\r\n")
            with client.makefile("rb") as stream:
                return read_modules(stream)
    raise TimeoutError("private socket not ready")


def terminate(proc):
    # Own session only; never signal a user's existing dispatcher.
    try:
        os.killpg(proc.pid, signal.SIGTERM)
    except ProcessLookupError:
        pass
    try:
        proc.wait(timeout=5)
    except subprocess.TimeoutExpired:
        os.killpg(proc.pid, signal.SIGKILL)
        proc.wait(timeout=5)


def qualify():
    if os.geteuid() == 0 or os.getuid() != os.geteuid():
        raise PermissionError("run as the normal user, not sudo")
    if not DISPATCHER.is_file() or not DUMMY.is_file():
        raise FileNotFoundError("reviewed Fedora dispatcher or dummy module absent")
    with tempfile.TemporaryDirectory(prefix="fs-spd-", dir="/tmp") as temp:
        root = Path(temp)
        for name in ("config", "modules", "logs", "home", "cache", "data", "runtime"):
            (root / name).mkdir(mode=0o700)
        (root / "modules" / "sd_dummy").symlink_to(DUMMY)
        (root / "config" / "speechd.conf").write_text(
            'LogLevel 2\n'
            'AddModule "qualification-dummy" "sd_dummy" ""\n'
            'DefaultModule qualification-dummy\n', encoding="ascii"
        )
        env = {
            "PATH": "/usr/bin:/usr/sbin", "LANG": "C.UTF-8",
            "HOME": str(root / "home"), "XDG_CONFIG_HOME": str(root / "config"),
            "XDG_CACHE_HOME": str(root / "cache"),
            "XDG_DATA_HOME": str(root / "data"),
            "XDG_RUNTIME_DIR": str(root / "runtime"),
        }
        endpoint = root / "speechd.sock"
        with (root / "launcher.log").open("wb") as log:
            proc = subprocess.Popen(
                [str(DISPATCHER), "--run-single", "--communication-method", "unix_socket",
                 "--socket-path", str(endpoint), "--pid-file", str(root / "speechd.pid"),
                 "--config-dir", str(root / "config"), "--module-dir", str(root / "modules"),
                 "--log-dir", str(root / "logs"), "--timeout", "0"],
                env=env, cwd=root, stdin=subprocess.DEVNULL, stdout=log, stderr=log,
                start_new_session=True,
            )
            try:
                modules = query(proc, endpoint)
                require_modules(modules)
            finally:
                terminate(proc)
    return {"passed": True, "modules": modules, "scope": "private_unix_socket_list_only",
            "speech_requested": False, "activation_authorized": False}


def on_term(_signum, _frame):
    raise InterruptedError("qualification interrupted")


if __name__ == "__main__":
    signal.signal(signal.SIGTERM, on_term)
    try:
        print(json.dumps(qualify(), sort_keys=True))
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError, KeyboardInterrupt) as exc:
        print(json.dumps({"passed": False, "error": str(exc) or type(exc).__name__,
                          "activation_authorized": False}, sort_keys=True))
        raise SystemExit(1)
