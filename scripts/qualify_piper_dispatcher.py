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
import time

ROOT = Path(__file__).resolve().parents[1]
MODULE = "qualification-piper"
PCM_TEST_TEXT = "Cori qualification"
P19_FRAME_BYTES = 10000
P19_TIMEOUT = 5.0
P19_QUIET_SECONDS = 0.25
MAX_P19_LOG_BYTES = 2 * 1024 * 1024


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


class InterruptionProbe:
    """One private SSIP connection with strict per-message event correlation."""

    def __init__(self, client, stream):
        self.client = client
        self.stream = stream
        self.ids = set()
        self.client_id = None

    def send(self, command):
        self.client.sendall(command.encode("ascii") + b"\r\n")

    def setup(self):
        # MESSAGE preserves a same-priority active request while another is queued;
        # 0.12.1 TEXT priority can stop earlier text as a side effect of submission.
        for command, expected in (("SET SELF OUTPUT_MODULE qualification-piper", 216),
                                  ("SET SELF PRIORITY MESSAGE", 202),
                                  ("SET SELF NOTIFICATION BEGIN ON", 220),
                                  ("SET SELF NOTIFICATION END ON", 220),
                                  ("SET SELF NOTIFICATION CANCEL ON", 220)):
            self.send(command)
            if read_frame(self.stream) != (expected, []):
                raise ValueError("P19 SSIP setting refused")

    def event(self, code, data):
        if code not in (701, 702, 703) or len(data) != 2 or not all(x.isdigit() for x in data):
            raise ValueError(f"unexpected P19 SSIP event {code}")
        message, client_id = map(int, data)
        if message <= 0 or client_id <= 0 or (self.client_id is not None and self.client_id != client_id):
            raise ValueError("P19 inconsistent message or client identity")
        self.client_id = client_id
        return code, message

    def submit(self):
        self.send("SPEAK")
        if read_frame(self.stream) != (230, []):
            raise ValueError("P19 SSIP SPEAK refused")
        self.client.sendall(PCM_TEST_TEXT.encode("ascii") + b"\r\n.\r\n")
        early = []
        # Speech may begin/end before the queued reply reaches the client.
        for _ in range(4):
            code, data = read_frame(self.stream)
            if code == 225 and len(data) == 1 and data[0].isdigit():
                message = int(data[0])
                if message <= 0 or message in self.ids:
                    raise ValueError("P19 duplicate or invalid message identity")
                self.ids.add(message)
                return message, early
            early.append(self.event(code, data))
        raise ValueError("P19 missing queued reply")

    def lifecycle(self, message, early, codes):
        expected = [(code, message) for code in codes]
        if early != expected[:len(early)]:
            raise ValueError("P19 unexpected early speech notification")
        for wanted in expected[len(early):]:
            if self.event(*read_frame(self.stream)) != wanted:
                raise ValueError("P19 wrong speech lifecycle or identity")

    def cancel(self, active, queued):
        expected = {active, queued}
        cancelled = {}
        ack = None
        started = time.monotonic()
        self.send("CANCEL SELF")
        # Queued/active cancellation may interleave with the command reply.
        for _ in range(3):
            code, data = read_frame(self.stream)
            elapsed = time.monotonic() - started
            if elapsed > P19_TIMEOUT:
                raise ValueError("P19 cancellation exceeded diagnostic timeout")
            if code == 213 and data == [] and ack is None:
                ack = elapsed
                continue
            event, message = self.event(code, data)
            if event != 703 or message not in expected or message in cancelled:
                raise ValueError("P19 cancellation lifecycle mismatch")
            cancelled[message] = elapsed
        if ack is None or set(cancelled) != expected:
            raise ValueError("P19 incomplete cancellation evidence")
        return {"active_cancel_seconds": round(cancelled[active], 6),
                "queued_cancel_seconds": round(cancelled[queued], 6),
                "cancel_ack_seconds": round(ack, 6)}


def read_p19_log(root, relative):
    path = root / relative
    if path.is_symlink() or not path.is_file():
        raise ValueError("P19 private qualification log unavailable")
    with path.open("rb") as stream:
        value = stream.read(MAX_P19_LOG_BYTES + 1)
    if len(value) > MAX_P19_LOG_BYTES:
        raise ValueError("P19 private log exceeds diagnostic bound")
    return value.decode("utf-8", "replace")


def require_p19_dispatcher(root):
    launcher = read_p19_log(root, "launcher.log")
    observed = re.findall(r"Speech Dispatcher ([^\s]+) starting\s*$", launcher, re.MULTILINE)
    if observed != ["0.12.1"]:
        raise ValueError("P19 requires the reviewed Speech Dispatcher 0.12.1 startup identity")
    return observed[0]


def read_p19_logs(root):
    return [read_p19_log(root, relative) for relative in
            ("logs/qualification-piper.log", "logs/speech-dispatcher.log")]


def dispatcher_frame_groups(log):
    # The 0.12.1 server logs each SPEAK command before any of its audio frames.
    parts = re.split(r"Command sent to output module: \|SPEAK\n\|", log)
    frames = lambda part: [int(n) for n in re.findall(r"Got audio: eventually (\d+) bytes", part)]
    if frames(parts[0]):
        raise ValueError("P19 audio without a preceding SPEAK")
    return [frames(part) for part in parts[1:]]


def wait_for_p19_gate(root):
    deadline = time.monotonic() + P19_TIMEOUT
    while time.monotonic() < deadline:
        module_log, daemon_log = read_p19_logs(root)
        groups = dispatcher_frame_groups(daemon_log)
        if len(groups) > 2 or (len(groups) == 2 and len(groups[1]) > 1):
            raise ValueError("P19 active request escaped the first-frame gate")
        if ("P19_READY 2\n" in module_log and len(groups) == 2 and groups[0]
                and groups[1] == [P19_FRAME_BYTES]):
            return
        time.sleep(0.01)
    raise ValueError("P19 first-frame gate not independently observed")


def interruption_query(endpoint, root):
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as client:
        client.settimeout(P19_TIMEOUT)
        client.connect(str(endpoint))
        with client.makefile("rb") as stream:
            probe = InterruptionProbe(client, stream)
            probe.setup()
            first, early = probe.submit()
            probe.lifecycle(first, early, (701, 702))
            active, early = probe.submit()
            probe.lifecycle(active, early, (701,))
            wait_for_p19_gate(root)
            queued, early = probe.submit()
            if early:
                raise ValueError("P19 queued request started before cancellation")
            timing = probe.cancel(active, queued)
            recovery, early = probe.submit()
            probe.lifecycle(recovery, early, (701, 702))
            client.settimeout(P19_QUIET_SECONDS)
            try:
                stream.peek(1)
            except socket.timeout:
                pass
            else:
                raise ValueError("unexpected SSIP data or close after recovery")
            return {"client_id": probe.client_id, "first_completed_message_id": first,
                    "active_cancelled_message_id": active, "queued_cancelled_message_id": queued,
                    "recovery_completed_message_id": recovery, "queued_message_not_started": True,
                    "post_recovery_quiet_seconds": P19_QUIET_SECONDS, **timing}


def interruption_evidence(root):
    module_log, daemon_log = read_p19_logs(root)
    markers = [line for line in module_log.splitlines() if line.startswith("P19_")]
    if (len(markers) != 9 or markers[:2] != ["P19_MODEL_LOADED", "P19_START 1"]
            or markers[3:6] != ["P19_START 2", "P19_READY 2", "P19_STOP 2"]
            or markers[7] != "P19_START 3" or "Opening audio failed:" in daemon_log
            or "Discarding audio still coming from the synth" in daemon_log):
        raise ValueError("P19 unexpected model, request or stop lifecycle")
    groups = dispatcher_frame_groups(daemon_log)
    if len(groups) != 3:
        raise ValueError("P19 unexpected module request count")
    evidence = []
    for number, (line, frames) in enumerate(zip((markers[2], markers[6], markers[8]), groups), 1):
        outcome = "cancelled" if number == 2 else "completed"
        match = re.fullmatch(rf"P19_RESULT {number} {outcome} (\d+) (\d+)", line)
        if (match is None or not frames or any(n <= 0 or n % 2 or n > P19_FRAME_BYTES for n in frames)
                or int(match[1]) != sum(frames) or int(match[2]) != len(frames)):
            raise ValueError("P19 per-request PCM counts do not match")
        evidence.append({"outcome": outcome, "pcm_bytes": sum(frames), "frames": len(frames)})
    if groups[1] != [P19_FRAME_BYTES] or any(len(groups[i]) <= 1 for i in (0, 2)):
        raise ValueError("P19 active PCM was not demonstrably truncated")
    return {"model_loads": 1, "module_requests": 3, "requests": evidence,
            "dispatcher_queue_clear_logged": "Clearing playback queue." in daemon_log}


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


def qualify(candidate, pcm_test=False, interruption_test=False):
    INFERENCE.require(not (pcm_test and interruption_test), "Select one qualification mode")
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
            if pcm_test or interruption_test:
                engine = root / "piper_engine.py"
                shutil.copyfile(ROOT / "roles/fedora_accessibility_speech/files/piper_engine.py", engine)
                settings["engine"] = str(engine)
            if interruption_test:
                settings["interruption_test"] = True
            config.write_text(json.dumps(settings))
            (root / "config/speechd.conf").write_text(
                ('LogLevel 5\n' if pcm_test or interruption_test else 'LogLevel 4\n') +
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
                    if interruption_test:
                        dispatcher_version = require_p19_dispatcher(root)
                        speech = interruption_query(endpoint, root)
                        evidence = interruption_evidence(root)
                    else:
                        speech = speak_query(endpoint) if pcm_test else None
                        evidence = pcm_evidence(root) if pcm_test else None
                except (OSError, ValueError, RuntimeError, INFERENCE.InferenceError) as exc:
                    failure, code = exc, proc.poll()
                    diagnostics = failure_diagnostics(root)
                finally:
                    DISPATCHER.terminate(proc)
                if failure is not None:
                    raise DISPATCHER.QualificationError(str(failure), code, diagnostics)
            if interruption_test:
                return {"passed": True, "modules": modules, "voices": voices,
                        "model_verified": True, "scope": "private_controlled_first_frame_cancellation",
                        "speech_requested": True, "audio_target": "private_alsa_null",
                        "dispatcher_version": dispatcher_version,
                        "speech": speech, "pcm": evidence, "controlled_gate": True,
                        "protocol_interruption_tested": True, "native_inference_preemption_tested": False,
                        "audible_playback_tested": False, "audible_interruption_tested": False,
                        "activation_authorized": False}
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
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--pcm-test", action="store_true")
    mode.add_argument("--interruption-test", action="store_true")
    args = parser.parse_args()
    try:
        print(json.dumps(qualify(args.candidate, args.pcm_test, args.interruption_test), indent=2))
    except DISPATCHER.QualificationError as exc:
        print(json.dumps({"passed": False, "error": str(exc), "dispatcher_exit_code": exc.exit_code,
                          "diagnostics": exc.diagnostics, "activation_authorized": False}))
        sys.exit(1)
    except (OSError, ValueError, RuntimeError, INFERENCE.InferenceError, KeyboardInterrupt) as exc:
        print(json.dumps({"passed": False, "error": str(exc) or type(exc).__name__,
                          "activation_authorized": False}))
        sys.exit(1)
