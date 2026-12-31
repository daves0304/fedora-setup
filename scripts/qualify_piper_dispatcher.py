#!/usr/bin/env python3
"""Load verified Cori in a private Speech Dispatcher module, no speech request."""
import argparse
import importlib.util
from importlib.metadata import version
import json
import os
from pathlib import Path
import shutil
import socket
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]
MODULE = "qualification-piper"


def load_local(name):
    spec = importlib.util.spec_from_file_location(name, ROOT / "scripts" / (name + ".py"))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


INFERENCE = load_local("qualify_piper_inference")
DISPATCHER = load_local("qualify_speech_dispatcher")


def voice_query(endpoint):
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as client:
        client.settimeout(5)
        client.connect(str(endpoint))
        with client.makefile("rb") as stream:
            client.sendall(b"SET SELF OUTPUT_MODULE qualification-piper\r\n")
            DISPATCHER.read_modules(stream)
            client.sendall(b"LIST SYNTHESIS_VOICES\r\n")
            return DISPATCHER.read_modules(stream)


def qualify(candidate):
    INFERENCE.require(os.getuid() == os.geteuid() and os.geteuid() != 0, "Run as ordinary user")
    policy = INFERENCE.load_policy()
    INFERENCE.require(version("piper-tts") == policy["runtime_version"], "Unreviewed Piper runtime")
    fd = INFERENCE.private_candidate(candidate)
    try:
        with tempfile.TemporaryDirectory(prefix="fs-piper-", dir="/tmp") as tmp:
            root = Path(tmp)
            for name in ("config", "config/modules", "modules", "logs", "home", "cache", "data", "runtime", "model"):
                (root / name).mkdir(mode=0o700)
            for artifact in policy["artifacts"]:
                INFERENCE.verified_copy(fd, root / "model", artifact)
            module = root / "modules" / "qualification_piper"
            shutil.copyfile(ROOT / "tests/fixtures/speechd_piper_handshake.py", module)
            module.chmod(0o700)
            config = root / "config/modules/qualification-piper.json"
            config.write_text(json.dumps({"verified_model": str(root / "model" / (INFERENCE.VOICE + ".onnx"))}))
            (root / "config/speechd.conf").write_text(
                'LogLevel 4\nAudioOutputMethod "alsa"\nAudioALSADevice "qualification_null"\n'
                'AddModule "qualification-piper" "qualification_piper" "qualification-piper.json"\n'
                'DefaultModule qualification-piper\n', encoding="ascii")
            alsa = DISPATCHER.write_null_audio_config(root)
            env = {"PATH": "/usr/bin:/usr/sbin", "LANG": "C.UTF-8", "HOME": str(root / "home"),
                   "XDG_CONFIG_HOME": str(root / "config"), "XDG_CACHE_HOME": str(root / "cache"),
                   "XDG_DATA_HOME": str(root / "data"), "XDG_RUNTIME_DIR": str(root / "runtime"),
                   "ALSA_CONFIG_PATH": str(alsa)}
            endpoint = root / "speechd.sock"
            with (root / "launcher.log").open("wb") as log:
                proc = subprocess.Popen(
                    [str(DISPATCHER.DISPATCHER), "--run-single", "--communication-method", "unix_socket",
                     "--socket-path", str(endpoint), "--pid-file", str(root / "speechd.pid"),
                     "--config-dir", str(root / "config"), "--module-dir", str(root / "modules"),
                     "--log-dir", str(root / "logs"), "--timeout", "0"],
                    env=env, cwd=root, stdin=subprocess.DEVNULL, stdout=log, stderr=log,
                    start_new_session=True)
                failure = None
                code = None
                try:
                    modules = DISPATCHER.query(proc, endpoint)
                    INFERENCE.require(modules == [MODULE], "Unexpected effective module set")
                    voices = voice_query(endpoint)
                    INFERENCE.require(voices == [INFERENCE.VOICE + "\ten-GB\tnone"], "Unexpected voice list")
                except (OSError, ValueError, RuntimeError, INFERENCE.InferenceError) as exc:
                    failure, code = exc, proc.poll()
                finally:
                    DISPATCHER.terminate(proc)
                if failure is not None:
                    diagnostics = DISPATCHER.collect_diagnostics(root)
                    module_log = root / "logs/qualification-piper.log"
                    if module_log.is_file() and not module_log.is_symlink():
                        with module_log.open("rb") as log:
                            log.seek(max(0, module_log.stat().st_size - DISPATCHER.LOG_TAIL_BYTES))
                            diagnostics["logs/qualification-piper.log"] = log.read(DISPATCHER.LOG_TAIL_BYTES).decode("utf-8", "replace")
                    raise DISPATCHER.QualificationError(str(failure), code, diagnostics)
            return {"passed": True, "modules": modules, "voices": voices,
                    "model_verified": True, "scope": "private_module_handshake_only",
                    "speech_requested": False, "activation_authorized": False}
    finally:
        os.close(fd)


if __name__ == "__main__":
    import signal
    signal.signal(signal.SIGTERM, DISPATCHER.on_term)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("candidate", type=Path)
    try:
        print(json.dumps(qualify(parser.parse_args().candidate), indent=2))
    except DISPATCHER.QualificationError as exc:
        print(json.dumps({"passed": False, "error": str(exc), "dispatcher_exit_code": exc.exit_code,
                          "diagnostics": exc.diagnostics, "activation_authorized": False}))
        sys.exit(1)
    except (OSError, ValueError, RuntimeError, INFERENCE.InferenceError, KeyboardInterrupt) as exc:
        print(json.dumps({"passed": False, "error": str(exc) or type(exc).__name__,
                          "activation_authorized": False}))
        sys.exit(1)
