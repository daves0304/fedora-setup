#!/usr/bin/env python3
"""Qualify verified Cori in a private Speech Dispatcher module."""
import argparse
import importlib.util
from importlib.metadata import version
import json
import os
import re
from pathlib import Path
import shutil
import socket
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]
MODULE = "qualification-piper"
PCM_TEST_TEXT = "Cori qualification"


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


def read_frame(stream):
    code = None
    data = []
    for _ in range(32):
        line = stream.readline(1024)
        if len(line) < 6 or not line.endswith(b"\r\n") or not line[:3].isdigit():
            raise ValueError("invalid SSIP frame")
        if code is None:
            code = int(line[:3])
        if int(line[:3]) != code:
            raise ValueError("inconsistent SSIP frame")
        if line[3:4] == b" ":
            return code, data
        if line[3:4] != b"-":
            raise ValueError("invalid SSIP separator")
        data.append(line[4:-2].decode("ascii"))
    raise ValueError("oversized SSIP frame")


def speak_query(endpoint):
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as client:
        client.settimeout(15)
        client.connect(str(endpoint))
        with client.makefile("rb") as stream:
            for command in ("SET SELF OUTPUT_MODULE qualification-piper",
                            "SET SELF PRIORITY TEXT", "SET SELF NOTIFICATION BEGIN ON",
                            "SET SELF NOTIFICATION END ON", "SET SELF NOTIFICATION CANCEL ON"):
                client.sendall(command.encode("ascii") + b"\r\n")
                code, _ = read_frame(stream)
                if code // 100 != 2:
                    raise ValueError("SSIP setting refused")
            client.sendall(b"SPEAK\r\n")
            if read_frame(stream)[0] != 230:
                raise ValueError("SSIP speak refused")
            client.sendall(PCM_TEST_TEXT.encode("ascii") + b"\r\n.\r\n")
            message = None
            events = []
            for _ in range(12):
                code, data = read_frame(stream)
                if code == 225 and len(data) == 1 and data[0].isdigit():
                    message = data[0]
                elif code in (701, 702) and len(data) == 2 and all(x.isdigit() for x in data):
                    events.append((code, data[0]))
                else:
                    raise ValueError(f"unexpected SSIP speech event {code}")
                if message is not None and len(events) == 2:
                    if events != [(701, message), (702, message)]:
                        raise ValueError("incorrect speech event order or message identity")
                    return {"message_id": int(message), "begin": True, "end": True}
            raise ValueError("incomplete SSIP speech lifecycle")


def pcm_evidence(root):
    # Only fixed test text is submitted; private logs never read live session data.
    daemon_log = (root / "logs/speech-dispatcher.log").read_text(errors="replace")
    module_log = (root / "logs/qualification-piper.log").read_text(errors="replace")
    emitted = re.findall(r"^QUALIFICATION_PCM_BYTES=(\d+)$", module_log, re.MULTILINE)
    received = re.findall(r"Got audio: eventually (\d+) bytes", daemon_log)
    if ("Opening audio failed:" in daemon_log or len(emitted) != 1 or not received
            or int(emitted[0]) <= 0 or sum(map(int, received)) != int(emitted[0])):
        raise ValueError("module and dispatcher PCM byte counts do not match")
    return {"module_pcm_bytes": int(emitted[0]), "dispatcher_pcm_bytes": sum(map(int, received)),
            "dispatcher_frames": len(received)}


def failure_diagnostics(root):
    diagnostics = DISPATCHER.collect_diagnostics(root)
    # Capture before shutdown so the cause is not displaced by cleanup logs.
    for relative, limit in (("logs/speech-dispatcher.log", 8192),
                            ("logs/qualification-piper.log", 4096)):
        path = root / relative
        if path.is_file() and not path.is_symlink():
            with path.open("rb") as log:
                log.seek(max(0, path.stat().st_size - limit))
                diagnostics[relative] = log.read(limit).decode("utf-8", "replace")
    return diagnostics


def qualify(candidate, pcm_test=False):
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
            settings = {"verified_model": str(root / "model" / (INFERENCE.VOICE + ".onnx"))}
            if pcm_test:
                engine = root / "piper_engine.py"
                shutil.copyfile(ROOT / "roles/fedora_accessibility_speech/files/piper_engine.py", engine)
                settings["engine"] = str(engine)
            config.write_text(json.dumps(settings))
            (root / "config/speechd.conf").write_text(
                ('LogLevel 5\n' if pcm_test else 'LogLevel 4\n') +
                'AudioOutputMethod "alsa"\nAudioALSADevice "qualification_null"\n'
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
                    speech = speak_query(endpoint) if pcm_test else None
                    evidence = pcm_evidence(root) if pcm_test else None
                except (OSError, ValueError, RuntimeError, INFERENCE.InferenceError) as exc:
                    failure, code = exc, proc.poll()
                    diagnostics = failure_diagnostics(root)
                finally:
                    DISPATCHER.terminate(proc)
                if failure is not None:
                    raise DISPATCHER.QualificationError(str(failure), code, diagnostics)
            if pcm_test:
                return {"passed": True, "modules": modules, "voices": voices,
                        "model_verified": True, "scope": "private_fixed_text_null_audio",
                        "speech_requested": True, "audio_target": "private_alsa_null",
                        "speech": speech, "pcm": evidence,
                        "audible_playback_tested": False, "interruption_tested": False,
                        "activation_authorized": False}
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
    parser.add_argument("--pcm-test", action="store_true")
    args = parser.parse_args()
    try:
        print(json.dumps(qualify(args.candidate, args.pcm_test), indent=2))
    except DISPATCHER.QualificationError as exc:
        print(json.dumps({"passed": False, "error": str(exc), "dispatcher_exit_code": exc.exit_code,
                          "diagnostics": exc.diagnostics, "activation_authorized": False}))
        sys.exit(1)
    except (OSError, ValueError, RuntimeError, INFERENCE.InferenceError, KeyboardInterrupt) as exc:
        print(json.dumps({"passed": False, "error": str(exc) or type(exc).__name__,
                          "activation_authorized": False}))
        sys.exit(1)
