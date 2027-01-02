#!/usr/bin/env python3
"""Qualify verified Cori in a private Speech Dispatcher module."""
import argparse
import hashlib
import importlib.util
from importlib.metadata import version
import json
import math
import os
import re
from pathlib import Path
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import unicodedata

ROOT = Path(__file__).resolve().parents[1]
MODULE = "qualification-piper"
PCM_TEST_TEXT = "Cori qualification"
P20_LONG_TEXT = ("Cori is reading a longer qualification passage. "
                 "The first sentence checks ordinary speech generation. "
                 "The next sentence continues without waiting for a command. "
                 "The remaining sentences allow interruption during streaming. "
                 "A new request should succeed after cancellation. "
                 "The final sentence ends the test")
P19_FRAME_BYTES = 10000
P19_TIMEOUT = 5.0
P19_QUIET_SECONDS = 0.25
MAX_P19_LOG_BYTES = 2 * 1024 * 1024
P21_PLAY_SECONDS = 1.5
P21_LISTEN_SECONDS = 1.5
P22_TRACE_LIMIT = 24
P22_RUNS = 3
P22_BETWEEN_RUN_SECONDS = 3.0
# Qualification safety budget, NOT a PipeWire timing guarantee or fixed delay.
P22_INITIAL_LINK_BUDGET = 0.5
P23_RATES = (0, -100, 100, 0)
P24_RATES = (0, -100, 100, -100, 100, 0)
P25_VOLUMES = (100, 0, -50, -100, 100)
P26_SETTINGS = ((0, 100), (-100, 0), (100, -50), (-100, 0),
                (100, 100), (0, -100), (0, 100))

# Cori qualification-only mapping; not a universal pronunciation profile.
P27_EVENTS = (("CHAR", "a", "A"), ("CHAR", "b", "bee"), ("CHAR", "7", "seven"),
              ("CHAR", "space", "space"), ("CHAR", ".", "full stop"),
              ("CHAR", "é", "ee acute"), ("KEY", "enter", "enter"),
              ("KEY", "backspace", "backspace"), ("KEY", "left", "left arrow"),
              ("KEY", "shift_a", "shift A"), ("SPEAK", PCM_TEST_TEXT, PCM_TEST_TEXT))

# Preserve historical comparison candidates; comparison runs never change the current mapping.
P27_COMPARE_GROUPS = (("reference", "CHAR", "a", "ay"),
                      ("original", "KEY", "shift_a", "shift ay"),
                      ("literal", "KEY", "shift_a", "shift A"),
                      ("explicit_letter", "KEY", "shift_a", "shift, letter A"),
                      ("alpha_context", "KEY", "shift_a", "shift A as in alpha"))
P27_COMPARE_REPEATS = 3
P27_COMPARE_GROUP_GAP = 3.0  # operator listening boundary, not a timeout
P27_COMPARE_CASES = tuple((group[0], repeat, *group[1:]) for group in P27_COMPARE_GROUPS
                          for repeat in range(1, P27_COMPARE_REPEATS + 1)) + (
                              ("recovery", 1, *P27_EVENTS[-1]),)
P27_COMPARE_EVENTS = tuple(case[2:] for case in P27_COMPARE_CASES)
P27_LETTER_GROUPS = (("literal", "CHAR", "a", "A"),
                     ("explicit_letter", "CHAR", "a", "letter A"),
                     ("alpha_context", "CHAR", "a", "A as in alpha"))
P27_LETTER_CASES = tuple((group[0], repeat, *group[1:]) for group in P27_LETTER_GROUPS
                         for repeat in range(1, P27_COMPARE_REPEATS + 1)) + (
                             ("recovery", 1, *P27_EVENTS[-1]),)
P27_LETTER_EVENTS = tuple(case[2:] for case in P27_LETTER_CASES)


# Separate controlled echo cancellation: exact corrected vocabulary, two active
# and two queued events. Queued events must never be sent to the module.
P28_EVENTS = tuple(P27_EVENTS[i] for i in (0, 8, 2, 4, 9, 10))
P28_GATED = (2, 4)
P28_QUEUED = {2: P27_EVENTS[1], 4: P27_EVENTS[6]}


def echo_scenario(comparison, standalone_comparison):
    """Select one fixed, independent qualification sequence; no arbitrary text."""
    if comparison and standalone_comparison:
        raise ValueError("Select one pronunciation comparison")
    if standalone_comparison:
        return P27_LETTER_EVENTS, P27_LETTER_CASES, "P27_LETTER_MODEL_LOADED"
    if comparison:
        return P27_COMPARE_EVENTS, P27_COMPARE_CASES, "P27_COMPARE_MODEL_LOADED"
    return P27_EVENTS, (), "P27_MODEL_LOADED"


def load_local(name):
    spec = importlib.util.spec_from_file_location(name, ROOT / "scripts" / (name + ".py"))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


INFERENCE = load_local("qualify_piper_inference")
DISPATCHER = load_local("qualify_speech_dispatcher")
AUDIO_ROUTE = load_local("qualify_piper_audio_route")
MANUAL_PROMPTS = load_local("qualify_piper_manual_prompts")
PUNCTUATION = load_local("qualify_piper_punctuation")


def voice_query(endpoint):
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as client:
        client.settimeout(5)
        client.connect(str(endpoint))
        with client.makefile("rb") as stream:
            client.sendall(b"SET SELF OUTPUT_MODULE qualification-piper\r\n")
            DISPATCHER.read_modules(stream)
            client.sendall(b"LIST SYNTHESIS_VOICES\r\n")
            return DISPATCHER.read_modules(stream)


def read_frame(stream, *, before_line=None):
    code = None
    data = []
    for _ in range(32):
        if before_line is not None:
            before_line()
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

    def submit(self, text=PCM_TEST_TEXT):
        if text not in (PCM_TEST_TEXT, P20_LONG_TEXT):
            raise ValueError("unexpected qualification text")
        self.send("SPEAK")
        if read_frame(self.stream) != (230, []):
            raise ValueError("P19 SSIP SPEAK refused")
        self.client.sendall(text.encode("ascii") + b"\r\n.\r\n")
        return self.queued_reply()

    def submit_echo(self, command, token):
        if command not in ("CHAR", "KEY") or not any(
                (command, token) == event[:2] for event in P27_EVENTS):
            raise ValueError("P27 unexpected qualification echo")
        self.client.sendall(f"{command} {token}\r\n".encode("utf-8"))
        return self.queued_reply()

    def queued_reply(self):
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

    def cancel(self, active, queued=None):
        expected = {active} if queued is None else {active, queued}
        cancelled = {}
        ack = None
        started = time.monotonic()
        self.send("CANCEL SELF")
        # Queued/active cancellation may interleave with the command reply.
        for _ in range(len(expected) + 1):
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
        timing = {"active_cancel_seconds": round(cancelled[active], 6),
                  "cancel_ack_seconds": round(ack, 6)}
        if queued is not None:
            timing["queued_cancel_seconds"] = round(cancelled[queued], 6)
        return timing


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


def dispatcher_echo_groups(log):
    """Recognize every 0.12.1 speech command, not just SPEAK."""
    parts = re.split(r"Command sent to output module: \|(SPEAK|CHAR|KEY|SOUND_ICON)\n\|", log)
    PCM = r"Got audio: eventually (\d+) bytes"
    if re.search(PCM, parts[0]):
        raise ValueError("P27 PCM without a preceding speech command")
    return [(parts[i], list(map(int, re.findall(PCM, parts[i + 1]))))
            for i in range(1, len(parts), 2)]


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


def wait_for_p20_stage(root, number, after_pcm):
    """Observe native progress, never hold the module at a cancellation gate."""
    deadline = time.monotonic() + P19_TIMEOUT
    while time.monotonic() < deadline:
        module_log, daemon_log = read_p19_logs(root)
        groups = dispatcher_frame_groups(daemon_log)
        if (f"P20_RESULT {number} " in module_log or "P20_ERROR " in module_log
                or len(groups) > number):
            raise ValueError("P20 synthesis finished before requested cancellation stage")
        if f"P20_ENTER {number}\n" in module_log and len(groups) == number:
            if after_pcm:
                if groups[-1]:
                    return
            else:
                if f"P20_FRAME {number} " in module_log or groups[-1]:
                    raise ValueError("P20 missed pre-PCM cancellation window")
                return
        time.sleep(0.002)
    raise ValueError("P20 requested cancellation stage not observed")


def async_interruption_query(endpoint, root):
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as client:
        client.settimeout(P19_TIMEOUT)
        client.connect(str(endpoint))
        with client.makefile("rb") as stream:
            probe = InterruptionProbe(client, stream)
            probe.setup()
            requests = []
            for number in range(1, 6):
                cancel = number in (2, 4)
                message, early = probe.submit(P20_LONG_TEXT if cancel else PCM_TEST_TEXT)
                probe.lifecycle(message, early, (701,) if cancel else (701, 702))
                item = {"message_id": message, "outcome": "cancelled" if cancel else "completed"}
                if cancel:
                    wait_for_p20_stage(root, number, after_pcm=number == 4)
                    item["stage"] = "after_decoded_pcm" if number == 4 else "before_pcm"
                    item.update(probe.cancel(message))
                requests.append(item)
            client.settimeout(P19_QUIET_SECONDS)
            try:
                stream.peek(1)
            except socket.timeout:
                pass
            else:
                raise ValueError("P20 unexpected SSIP data or close after recovery")
            return {"client_id": probe.client_id, "requests": requests,
                    "post_recovery_quiet_seconds": P19_QUIET_SECONDS}


def async_interruption_evidence(root, audible=False, rate_async=False, combined=False):
    if rate_async and combined:
        raise ValueError("select one asynchronous evidence mode")
    module_log, daemon_log = read_p19_logs(root)
    prefixes = ("P20_", "P26_") if combined else ("P20_",)
    lines = [line for line in module_log.splitlines() if line.startswith(prefixes)]
    rate_lines = [line for line in module_log.splitlines() if line.startswith("P24_")]
    parts = re.split(r"Command sent to output module: \|SPEAK\n\|", daemon_log)
    event_pattern = r"Got audio: eventually (\d+) bytes|Discarding audio still coming from the synth"
    request_count = len(P26_SETTINGS) if combined else len(P24_RATES) if rate_async else (3 if audible else 5)
    cancel_numbers = (4,) if rate_async or combined else (2, 4)
    if (not lines or lines.pop(0) != "P20_MODEL_LOADED" or len(parts) != request_count + 1
            or re.search(event_pattern, parts[0]) or "Opening audio failed:" in daemon_log
            or (combined and any(marker in module_log for marker in
                                ("QUALIFICATION_ERROR", "FIXED_TEXT_REFUSED", "QUALIFICATION_SPEECH_REFUSED")))
            or (not combined and "P26_" in module_log)):
        raise ValueError("P20 unexpected model, audio or request count")
    evidence = []
    default_scale = None
    for number, part in enumerate(parts[1:], 1):
        if combined:
            rate, volume = P26_SETTINGS[number - 1]
            multiplier = 2.0 ** (-rate / 100.0)
            gain = (volume + 100) / 200.0
            expected_start = [f"P26_SET {number} {rate} {volume}", f"P20_START {number}",
                              f"P26_START {number} {rate} {volume} {multiplier} {gain}",
                              f"P20_ENTER {number}"]
        else:
            expected_start = [f"P20_START {number}", f"P20_ENTER {number}"]
        if lines[:len(expected_start)] != expected_start:
            raise ValueError("P20/P26 unexpected request start or settings")
        del lines[:len(expected_start)]
        emitted = []
        peak = energy = 0
        while lines and (match := re.fullmatch(rf"P20_FRAME {number} (\d+)", lines[0])):
            emitted.append(int(match[1]))
            lines.pop(0)
            if not 0 < emitted[-1] <= P19_FRAME_BYTES or emitted[-1] % 2:
                raise ValueError("P20 invalid PCM frame")
            if combined:
                # The amplitude record must immediately follow the exact
                # frame claim, under the same lock, before STOP can be logged.
                amp = re.fullmatch(rf"P26_FRAME {number} (\d+) (\d+) (\d+)",
                                   lines.pop(0) if lines else "")
                if amp is None or int(amp[1]) != emitted[-1]:
                    raise ValueError("P26 missing or mismatched claimed PCM amplitude")
                size, frame_peak, frame_energy = map(int, amp.groups())
                if not valid_amplitude(size, frame_peak, frame_energy):
                    raise ValueError("P26 invalid PCM frame amplitude")
                peak = max(peak, frame_peak)
                energy += frame_energy
        cancelled = number in cancel_numbers
        # When real playback is slower than synthesis, the engine may finish
        # while the daemon still owns queued/playing audio. In P21 only,
        # allow daemon-side cancellation of that already-completed synthesis.
        module_cancelled = cancelled and (not audible or lines[:1] == [f"P20_STOP {number}"])
        if module_cancelled:
            if not lines or lines.pop(0) != f"P20_STOP {number}":
                raise ValueError("P20 missing independently processed STOP")
        outcome = "cancelled" if module_cancelled else "completed"
        if combined:
            params = re.fullmatch(rf"P26_PARAMS {number} ([0-9.eE+-]+) ([0-9.eE+-]+)",
                                  lines.pop(0) if lines else "")
            if params is None:
                raise ValueError("P26 missing effective synthesis parameters")
            scale, actual_gain = map(float, params.groups())
            if not math.isfinite(scale) or scale <= 0 or actual_gain != gain:
                raise ValueError("P26 invalid effective rate or gain")
            if default_scale is None:
                default_scale = scale
            if not math.isclose(scale, default_scale * multiplier, rel_tol=1e-9):
                raise ValueError("P26 effective length scale did not follow rate")
        match = re.fullmatch(rf"P20_RESULT {number} {outcome} (\d+) (\d+) (\d+) (\d+|-)",
                             lines.pop(0) if lines else "")
        if (match is None or int(match[1]) != sum(emitted) or int(match[2]) != len(emitted)
                or not sum(emitted) <= int(match[3]) <= 60 * 22050 * 2):
            raise ValueError("P20 terminal outcome or PCM count mismatch")
        events = [int(m[1]) if m[1] else None for m in re.finditer(event_pattern, part)]
        discarded = events.count(None)
        decoded = [n for n in events if n is not None]
        # STOP may cause already-emitted audio to be discarded before decoding.
        # Every frame must be accounted for, with discards only as a suffix.
        if events != decoded + [None] * discarded or len(events) != len(emitted) or decoded != emitted[:len(decoded)]:
            raise ValueError("P20 emitted and dispatcher PCM frame evidence differs")
        cleared = "Clearing playback queue." in part
        if cancelled:
            if not cleared or (module_cancelled and
                               (match[4] == "-" or int(match[4]) > P19_TIMEOUT * 1e9)):
                raise ValueError("P20 incomplete stop or queue clear evidence")
            if not audible and ((not rate_async and not combined and number == 2 and emitted)
                                or (number == 4 and not decoded)):
                raise ValueError("P20 cancellation stage was missed")
            if audible:
                if not decoded:
                    raise ValueError("P21 no decoded PCM before audible-stage cancellation")
                if not module_cancelled and (
                        match[4] != "-" or int(match[3]) != sum(emitted)
                        or not any(marker in part for marker in (
                            "module is already done, stop speak_queue directly",
                            "we sent STOP too late, now tell the speak queue"))):
                    raise ValueError("P21 missing daemon-side cancellation of completed synthesis")
        elif (match[4] != "-" or discarded or not decoded or int(match[3]) != sum(emitted)
              or (combined and cleared)):
            raise ValueError("P20 incomplete recovery PCM or unexpected discard/clear")
        item = {"outcome": outcome, "module_pcm_bytes": sum(emitted),
                         "engine_chunk_bytes": int(match[3]), "module_frames": len(emitted),
                         "dispatcher_decoded_bytes": sum(decoded), "dispatcher_decoded_frames": len(decoded),
                         "dispatcher_discarded_frames": discarded,
                         "queue_clear_logged": cleared,
                         "stop_to_module_terminal_seconds": round(int(match[4]) / 1e9, 6)
                         if module_cancelled else None}
        if combined:
            # A cancelled prefix need not contain the normalization maximum.
            # Still prove nonzero attenuated PCM and no samples above gain.
            # For completed synthesis (including daemon-side cancellation),
            # the full native normalized peak must match the selected gain.
            validate_peak(peak, energy, gain, partial=module_cancelled)
            item.update(rate=rate, volume=volume, length_scale_multiplier=multiplier,
                        effective_length_scale=scale, volume_gain=gain,
                        module_pcm_peak=peak,
                        module_pcm_rms=round(math.sqrt(energy / (sum(emitted) // 2)), 6),
                        module_pcm_sum_squares=energy,
                        dispatcher_decoded_duration_seconds=round(sum(decoded) / (22050 * 2), 6),
                        module_amplitude_is_cancelled_prefix=module_cancelled)
        elif rate_async:
            rate = P24_RATES[number - 1]
            multiplier = 2.0 ** (-rate / 100.0)
            if rate_lines[:2] != [f"P24_SET {number} {rate}", f"P24_START {number} {rate} {multiplier}"]:
                raise ValueError("P24 missing or incorrect per-request rate")
            del rate_lines[:2]
            scale_match = re.fullmatch(rf"P24_SCALE {number} ([0-9.eE+-]+)",
                                       rate_lines.pop(0) if rate_lines else "")
            if scale_match is None:
                raise ValueError("P24 missing effective length scale")
            scale = float(scale_match[1])
            if not math.isfinite(scale) or scale <= 0:
                raise ValueError("P24 invalid effective length scale")
            if default_scale is None:
                default_scale = scale
            if not math.isclose(scale, default_scale * multiplier, rel_tol=1e-9):
                raise ValueError("P24 effective length scale did not follow rate")
            item.update(rate=rate, length_scale_multiplier=multiplier,
                        effective_length_scale=scale,
                        dispatcher_decoded_duration_seconds=round(sum(decoded) / (22050 * 2), 6))
        evidence.append(item)
    if lines or rate_lines:
        raise ValueError("P20 extra module activity after final recovery")
    result = {"model_loads": 1, "module_requests": request_count, "requests": evidence}
    if combined:
        default, slow, fast, _, recovery, mute, reset = [r["module_pcm_bytes"] for r in evidence]
        if not max(fast, recovery) < min(default, mute, reset) <= max(default, mute, reset) < slow:
            raise ValueError("P26 PCM duration does not demonstrate rate and recovery/reset")
        normal_peak, half, quarter, _, recovery_peak, muted, reset_peak = [
            r["module_pcm_peak"] for r in evidence]
        if not 0 == muted < quarter < half < min(normal_peak, recovery_peak, reset_peak):
            raise ValueError("P26 PCM peak order and restored unity not demonstrated")
        result.update(duration_order_verified=True, peak_order_verified=True,
                      mute_pcm_zero_verified=True, cancelled_gain_bound_verified=True,
                      amplitude_observation="module_emitted_signed_int16_pcm")
    elif rate_async:
        default, slow, fast, _, recovery, reset = [r["module_pcm_bytes"] for r in evidence]
        if not max(fast, recovery) < min(default, reset) <= max(default, reset) < slow:
            raise ValueError("P24 PCM duration does not demonstrate rate changes and recovery/reset")
        result["duration_order_verified"] = True
    return result


def rate_query(endpoint):
    """Correlate four identical fixed phrases at default, slow, fast, reset."""
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as client:
        client.settimeout(P19_TIMEOUT)
        client.connect(str(endpoint))
        with client.makefile("rb") as stream:
            probe = InterruptionProbe(client, stream)
            probe.setup()

            def read_rate(expected):
                probe.send("GET RATE")
                if read_frame(stream) != (251, [str(expected)]):
                    raise ValueError("P23 SSIP rate readback mismatch")

            requests = []
            for number, rate in enumerate(P23_RATES, 1):
                probe.send(f"SET SELF RATE {rate}")
                if read_frame(stream) != (203, []):
                    raise ValueError("P23 SSIP rate setting refused")
                read_rate(rate)
                if number == 1:
                    for invalid, code in ((-101, 410), (101, 409)):
                        probe.send(f"SET SELF RATE {invalid}")
                        if read_frame(stream) != (code, []):
                            raise ValueError("P23 out-of-range SSIP rate not refused")
                        read_rate(rate)
                message, early = probe.submit()
                probe.lifecycle(message, early, (701, 702))
                requests.append({"message_id": message, "rate": rate, "outcome": "completed"})
            client.settimeout(P19_QUIET_SECONDS)
            try:
                stream.peek(1)
            except socket.timeout:
                pass
            else:
                raise ValueError("P23 unexpected SSIP data or close after reset")
            return {"client_id": probe.client_id, "requests": requests,
                    "out_of_range_rates_refused": [-101, 101],
                    "post_reset_quiet_seconds": P19_QUIET_SECONDS}


def rate_evidence(root):
    """Require independent per-message PCM accounting and actual duration order."""
    module_log, daemon_log = read_p19_logs(root)
    lines = [line for line in module_log.splitlines() if line.startswith("P23_")]
    groups = dispatcher_frame_groups(daemon_log)
    if (not lines or lines.pop(0) != "P23_MODEL_LOADED" or len(groups) != len(P23_RATES)
            or "Opening audio failed:" in daemon_log
            or "Discarding audio still coming from the synth" in daemon_log
            or "QUALIFICATION_ERROR" in module_log):
        raise ValueError("P23 unexpected model, audio or request count")
    evidence = []
    default_scale = None
    for number, (rate, decoded) in enumerate(zip(P23_RATES, groups), 1):
        multiplier = 2.0 ** (-rate / 100.0)
        if lines[:2] != [f"P23_SET {number} {rate}", f"P23_START {number} {rate} {multiplier}"]:
            raise ValueError("P23 missing or incorrect per-request rate")
        del lines[:2]
        emitted = []
        while lines and (match := re.fullmatch(rf"P23_FRAME {number} (\d+)", lines[0])):
            emitted.append(int(match[1]))
            lines.pop(0)
            if not 0 < emitted[-1] <= P19_FRAME_BYTES or emitted[-1] % 2:
                raise ValueError("P23 invalid PCM frame")
        match = re.fullmatch(rf"P23_RESULT {number} (\d+) (\d+) ([0-9.eE+-]+)",
                             lines.pop(0) if lines else "")
        total = sum(emitted)
        if (match is None or not 0 < total <= 60 * 22050 * 2
                or int(match[1]) != total or int(match[2]) != len(emitted) or decoded != emitted):
            raise ValueError("P23 emitted and dispatcher PCM evidence differs")
        scale = float(match[3])
        if not math.isfinite(scale) or scale <= 0:
            raise ValueError("P23 invalid effective length scale")
        if default_scale is None:
            default_scale = scale
        if not math.isclose(scale, default_scale * multiplier, rel_tol=1e-9):
            raise ValueError("P23 effective length scale did not follow rate")
        evidence.append({"rate": rate, "length_scale_multiplier": multiplier,
                         "effective_length_scale": scale, "module_pcm_bytes": total,
                         "dispatcher_pcm_bytes": sum(decoded), "dispatcher_frames": len(decoded),
                         "pcm_duration_seconds": round(total / (22050 * 2), 6)})
    if lines:
        raise ValueError("P23 extra module activity after reset")
    default, slow, fast, reset = [item["module_pcm_bytes"] for item in evidence]
    # Piper duration can vary between repeated requests. Require strict
    # direction for both default observations, not bit-identical durations.
    if not fast < min(default, reset) <= max(default, reset) < slow:
        raise ValueError("P23 PCM duration does not demonstrate slower/faster and reset")
    return {"model_loads": 1, "module_requests": len(P23_RATES), "requests": evidence,
            "duration_order_verified": True}


def volume_query(endpoint, root=None, *, proc=None, env=None, route=None, trace=None):
    """Strict fixed-text amplitude sequence on one private SSIP client."""
    audible = proc is not None
    context = (root, env, route, trace)
    if (audible and any(item is None for item in context[:3])
            or not audible and any(item is not None for item in context)):
        raise ValueError("P25 inconsistent audio observation context")
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as client:
        client.settimeout(P19_TIMEOUT)
        client.connect(str(endpoint))
        with client.makefile("rb") as stream:
            probe = InterruptionProbe(client, stream)
            probe.setup()
            probe.send("SET SELF RATE 0")
            if read_frame(stream) != (203, []):
                raise ValueError("P25 default rate refused")
            probe.send("GET RATE")
            if read_frame(stream) != (251, ["0"]):
                raise ValueError("P25 default rate readback mismatch")

            def read_volume(expected):
                probe.send("GET VOLUME")
                if read_frame(stream) != (251, [str(expected)]):
                    raise ValueError("P25 SSIP volume readback mismatch")

            requests = []
            for number, volume in enumerate(P25_VOLUMES, 1):
                probe.send(f"SET SELF VOLUME {volume}")
                if read_frame(stream) != (218, []):
                    raise ValueError("P25 SSIP volume setting refused")
                read_volume(volume)
                if number == 1:
                    for invalid, code in ((-101, 414), (101, 413)):
                        probe.send(f"SET SELF VOLUME {invalid}")
                        if read_frame(stream) != (code, []):
                            raise ValueError("P25 out-of-range SSIP volume not refused")
                        read_volume(volume)
                message, early = probe.submit()
                item = {"message_id": message, "volume": volume, "outcome": "completed"}
                probe.lifecycle(message, early, (701,) if audible else (701, 702))
                if audible:
                    item["pulse_stream_index"] = wait_for_p21_stream(
                        proc, root, env, route, number, trace=trace)
                    probe.lifecycle(message, [], (702,))
                requests.append(item)
                if audible and number < len(P25_VOLUMES):
                    time.sleep(P21_LISTEN_SECONDS)
            probe.send("GET RATE")
            if read_frame(stream) != (251, ["0"]):
                raise ValueError("P25 rate changed during volume qualification")
            client.settimeout(P19_QUIET_SECONDS)
            try:
                stream.peek(1)
            except socket.timeout:
                pass
            else:
                raise ValueError("P25 unexpected SSIP data or close after reset")
            result = {"client_id": probe.client_id, "requests": requests, "rate": 0,
                      "out_of_range_volumes_refused": [-101, 101],
                      "post_reset_quiet_seconds": P19_QUIET_SECONDS}
            if audible:
                result["listening_gap_seconds"] = P21_LISTEN_SECONDS
            return result


def valid_amplitude(size, peak, energy):
    return (0 < size <= P19_FRAME_BYTES and size % 2 == 0 and 0 <= peak <= 32767
            and peak ** 2 <= energy <= (size // 2) * peak ** 2)


def validate_peak(peak, energy, gain, partial=False):
    # Piper normalizes each non-silent sentence before gain. Truncation to
    # int16 allows one quantization count; a partial prefix may not contain
    # the normalization peak, but may not exceed it.
    expected = int(32767 * gain)
    if gain == 0:
        if peak != 0 or energy != 0:
            raise ValueError("mute contains nonzero PCM")
    elif partial:
        if not 0 < peak <= expected + 1:
            raise ValueError("cancelled prefix lacks nonzero PCM within selected gain")
    elif abs(peak - expected) > 1:
        raise ValueError("normalized PCM peak does not demonstrate selected gain")


def volume_evidence(root, audible=False):
    """Native output peak/energy plus independent daemon PCM byte/frame coverage."""
    module_log, daemon_log = read_p19_logs(root)
    if audible:
        require_pulse_backend(root, module_log, daemon_log)
    lines = [line for line in module_log.splitlines() if line.startswith("P25_")]
    groups = dispatcher_frame_groups(daemon_log)
    if (not lines or lines.pop(0) != "P25_MODEL_LOADED" or len(groups) != len(P25_VOLUMES)
            or "Opening audio failed:" in daemon_log
            or "Discarding audio still coming from the synth" in daemon_log
            or "QUALIFICATION_ERROR" in module_log or "FIXED_TEXT_REFUSED" in module_log):
        raise ValueError("P25 unexpected model, audio or request count")
    evidence = []
    for number, (volume, decoded) in enumerate(zip(P25_VOLUMES, groups), 1):
        gain = (volume + 100) / 200.0
        if lines[:2] != [f"P25_SET {number} {volume}", f"P25_START {number} {volume} {gain}"]:
            raise ValueError("P25 missing or incorrect per-request volume")
        del lines[:2]
        emitted = []
        peak = energy = 0
        while lines and (match := re.fullmatch(rf"P25_FRAME {number} (\d+) (\d+) (\d+)", lines[0])):
            size, frame_peak, frame_energy = map(int, match.groups())
            lines.pop(0)
            if not valid_amplitude(size, frame_peak, frame_energy):
                raise ValueError("P25 invalid PCM frame or amplitude evidence")
            emitted.append(size)
            peak = max(peak, frame_peak)
            energy += frame_energy
        match = re.fullmatch(rf"P25_RESULT {number} (\d+) (\d+) ([0-9.eE+-]+)",
                             lines.pop(0) if lines else "")
        total = sum(emitted)
        if (match is None or not 0 < total <= 60 * 22050 * 2
                or int(match[1]) != total or int(match[2]) != len(emitted)
                or decoded != emitted or float(match[3]) != gain):
            raise ValueError("P25 emitted and dispatcher PCM or applied gain evidence differs")
        validate_peak(peak, energy, gain)
        evidence.append({"volume": volume, "volume_gain": gain, "module_pcm_bytes": total,
                         "dispatcher_pcm_bytes": sum(decoded), "dispatcher_frames": len(decoded),
                         "module_pcm_peak": peak, "module_pcm_rms": round(math.sqrt(energy / (total // 2)), 6),
                         "module_pcm_sum_squares": energy})
    if lines:
        raise ValueError("P25 extra module activity after reset")
    normal, half, quarter, muted, reset = [item["module_pcm_peak"] for item in evidence]
    if not 0 == muted < quarter < half < min(normal, reset):
        raise ValueError("P25 PCM peak order and restored unity not demonstrated")
    return {"model_loads": 1, "module_requests": len(P25_VOLUMES), "requests": evidence,
            "peak_order_verified": True, "mute_pcm_zero_verified": True,
            "amplitude_observation": "module_emitted_signed_int16_pcm"}


def echo_query(endpoint, root, *, proc=None, env=None, route=None, trace=None, comparison=False,
               standalone_comparison=False):
    """One warm model; exact ordered SSIP character/key requests, then text."""
    events, cases, _ = echo_scenario(comparison, standalone_comparison)
    audible = proc is not None
    if (audible and (env is None or route is None)
            or not audible and any(item is not None for item in (env, route, trace))):
        raise ValueError("P27 inconsistent audio observation context")
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as client:
        client.settimeout(P19_TIMEOUT)
        client.connect(str(endpoint))
        with client.makefile("rb") as stream:
            probe = InterruptionProbe(client, stream)
            probe.setup()

            def read_defaults():
                for name, wanted in (("RATE", "0"), ("VOLUME", "100"), ("LANGUAGE", "en-gb")):
                    probe.send(f"GET {name}")
                    if read_frame(stream) != (251, [wanted]):
                        raise ValueError("P27 default setting or language readback mismatch")

            for command, code in (("SET SELF RATE 0", 203), ("SET SELF VOLUME 100", 218),
                                  ("SET SELF LANGUAGE en-GB", 201)):
                probe.send(command)
                if read_frame(stream) != (code, []):
                    raise ValueError("P27 default setting or language refused")
            # 0.12.1 SET LANGUAGE lowercases the supplied language.
            read_defaults()
            requests = []
            for number, (command, token, text) in enumerate(events, 1):
                started = time.monotonic()
                message, early = (probe.submit(token) if command == "SPEAK"
                                  else probe.submit_echo(command, token))
                item = {"message_id": message, "command": command, "input": token,
                        "expected_spoken_text": text, "outcome": "completed"}
                if cases:
                    item.update(candidate=cases[number-1][0],
                                repetition=cases[number-1][1])
                probe.lifecycle(message, early, (701,) if audible else (701, 702))
                if audible:
                    item["pulse_stream_index"] = wait_for_p21_stream(
                        proc, root, env, route, number, trace=trace, echo_mode=True)
                    probe.lifecycle(message, [], (702,))
                item["request_to_terminal_observation_seconds"] = round(time.monotonic() - started, 6)
                requests.append(item)
                if audible and number < len(events):
                    group_boundary = cases and cases[number-1][0] != cases[number][0]
                    time.sleep(P27_COMPARE_GROUP_GAP if group_boundary else P21_LISTEN_SECONDS)
            read_defaults()
            client.settimeout(P19_QUIET_SECONDS)
            try:
                stream.peek(1)
            except socket.timeout:
                pass
            else:
                raise ValueError("P27 unexpected SSIP data or close after recovery")
            result = {"client_id": probe.client_id, "requests": requests, "rate": 0,
                      "volume": 100, "language": "en-gb",
                      "post_recovery_quiet_seconds": P19_QUIET_SECONDS}
            if cases:
                result["planned_repetitions_per_candidate"] = P27_COMPARE_REPEATS
            if audible:
                result["listening_gap_seconds"] = P21_LISTEN_SECONDS
                if cases:
                    result["between_candidate_groups_seconds"] = P27_COMPARE_GROUP_GAP
            return result


def echo_evidence(root, audible=False, comparison=False, standalone_comparison=False):
    """Exact command, fixed mapping, native PCM and diagnostic timing evidence."""
    module_log, daemon_log = read_p19_logs(root)
    if audible:
        require_pulse_backend(root, module_log, daemon_log)
    lines = [line for line in module_log.splitlines() if line.startswith("P27_")]
    events, cases, marker = echo_scenario(comparison, standalone_comparison)
    groups = dispatcher_echo_groups(daemon_log)
    if (not lines or lines.pop(0) != marker
            or [command for command, _ in groups] != [event[0] for event in events]
            or any(marker in daemon_log for marker in
                   ("Opening audio failed:", "Discarding audio still coming from the synth",
                    "Clearing playback queue."))
            or any(marker in module_log for marker in
                   ("QUALIFICATION_ERROR", "FIXED_TEXT_REFUSED", "QUALIFICATION_SPEECH_REFUSED"))):
        raise ValueError("P27 wrong model, speech command sequence or audio state")
    evidence = []
    for number, ((command, token, text), (_, decoded)) in enumerate(zip(events, groups), 1):
        if lines[:2] != [f"P27_SET {number} 0 100 en-gb",
                        f"P27_START {number} {command} {token!r} {text!r}"]:
            raise ValueError("P27 missing or incorrect fixed echo mapping")
        del lines[:2]
        emitted = []
        peak = energy = 0
        while lines and (match := re.fullmatch(rf"P27_FRAME {number} (\d+) (\d+) (\d+)", lines[0])):
            size, frame_peak, frame_energy = map(int, match.groups())
            lines.pop(0)
            if not valid_amplitude(size, frame_peak, frame_energy):
                raise ValueError("P27 invalid PCM frame or amplitude evidence")
            emitted.append(size)
            peak = max(peak, frame_peak)
            energy += frame_energy
        match = re.fullmatch(rf"P27_RESULT {number} (\d+) (\d+) ([0-9.eE+-]+) ([0-9.eE+-]+)",
                             lines.pop(0) if lines else "")
        total = sum(emitted)
        if (match is None or not 0 < total <= 60 * 22050 * 2
                or int(match[1]) != total or int(match[2]) != len(emitted) or decoded != emitted):
            raise ValueError("P27 emitted and dispatcher PCM evidence differs")
        first, elapsed = map(float, match.groups()[2:])
        if not math.isfinite(first) or not math.isfinite(elapsed) or not 0 <= first <= elapsed:
            raise ValueError("P27 invalid native timing evidence")
        validate_peak(peak, energy, 1.0)
        item = {"command": command, "input": token, "expected_spoken_text": text,
                "module_pcm_bytes": total, "dispatcher_pcm_bytes": sum(decoded),
                "dispatcher_frames": len(decoded), "module_pcm_peak": peak,
                "module_pcm_rms": round(math.sqrt(energy / (total // 2)), 6),
                "native_first_chunk_seconds": first, "native_elapsed_seconds": elapsed}
        if cases:
            item.update(candidate=cases[number-1][0],
                        repetition=cases[number-1][1])
        evidence.append(item)
    if lines:
        raise ValueError("P27 extra module activity after recovery")
    return {"model_loads": 1, "module_requests": len(events), "requests": evidence,
            "command_sequence_verified": True, "fixed_mapping_verified": True,
            "native_timing_observed": True,
            "amplitude_observation": "module_emitted_signed_int16_pcm"}


def wait_for_p28_gate(root, number):
    """Observe the withheld first frame independently before submitting queued echo."""
    if number not in P28_GATED:
        raise ValueError("P28 unexpected gate request")
    deadline = time.monotonic() + P19_TIMEOUT
    while time.monotonic() < deadline:
        module_log, daemon_log = read_p19_logs(root)
        groups = dispatcher_echo_groups(daemon_log)
        if (len(groups) > number or [cmd for cmd, _ in groups] !=
                [event[0] for event in P28_EVENTS[:len(groups)]]
                or "P28_ERROR " in module_log or f"P28_RESULT {number} " in module_log
                or f"P28_STOP {number}\n" in module_log):
            raise ValueError("P28 unexpected command or terminal activity before gate")
        if len(groups) == number:
            frames = groups[-1][1]
            if frames not in ([], [P19_FRAME_BYTES]):
                raise ValueError("P28 active request escaped the first-frame gate")
            if frames == [P19_FRAME_BYTES] and f"P28_READY {number}\n" in module_log:
                return
        time.sleep(0.01)
    raise ValueError("P28 first-frame gate not independently observed")


def echo_interruption_query(endpoint, root, *, proc=None, env=None, route=None, trace=None):
    """Controlled real-PCM gates for active KEY and CHAR with queued echoes."""
    audible = proc is not None
    if (audible and (env is None or route is None)
            or not audible and any(item is not None for item in (env, route, trace))):
        raise ValueError("P28 inconsistent audio observation context")
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as client:
        client.settimeout(P19_TIMEOUT)
        client.connect(str(endpoint))
        with client.makefile("rb") as stream:
            probe = InterruptionProbe(client, stream)
            probe.setup()

            def read_defaults():
                for name, wanted in (("RATE", "0"), ("VOLUME", "100"), ("LANGUAGE", "en-gb")):
                    probe.send(f"GET {name}")
                    if read_frame(stream) != (251, [wanted]):
                        raise ValueError("P28 default setting or language readback mismatch")

            for command, code in (("SET SELF RATE 0", 203), ("SET SELF VOLUME 100", 218),
                                  ("SET SELF LANGUAGE en-GB", 201)):
                probe.send(command)
                if read_frame(stream) != (code, []):
                    raise ValueError("P28 default setting or language refused")
            read_defaults()
            requests = []
            for number, (command, token, text) in enumerate(P28_EVENTS, 1):
                gated = number in P28_GATED
                message, early = (probe.submit(token) if command == "SPEAK"
                                  else probe.submit_echo(command, token))
                item = {"message_id": message, "module_request_number": number,
                        "command": command, "input": token, "expected_spoken_text": text,
                        "outcome": "cancelled" if gated else "completed"}
                probe.lifecycle(message, early, (701,) if gated or audible else (701, 702))
                if gated:
                    wait_for_p28_gate(root, number)
                if audible:
                    index = wait_for_p21_stream(proc, root, env, route, number, trace=trace, echo_mode=True)
                    item["pulse_stream_index"] = index
                if gated:
                    qcmd, qtoken, qtext = P28_QUEUED[number]
                    queued, early = probe.submit_echo(qcmd, qtoken)
                    if early:
                        raise ValueError("P28 queued request started or emitted an event before cancellation")
                    if audible:
                        observer = trace.observe("before_cancel", number) if trace else None
                        if AUDIO_ROUTE.require_stream(env, route, proc.pid, observe=observer) != index:
                            raise ValueError("P28 playback stream changed or disappeared before cancellation")
                    item.update(stage="controlled_first_decoded_frame", **probe.cancel(message, queued))
                    requests.append(item)
                    requests.append({"message_id": queued, "command": qcmd, "input": qtoken,
                                     "expected_spoken_text": qtext, "outcome": "cancelled_queued",
                                     "started": False, "module_request_number": None})
                else:
                    if audible:
                        probe.lifecycle(message, [], (702,))
                    requests.append(item)
                if audible and number < len(P28_EVENTS):
                    time.sleep(P21_LISTEN_SECONDS)
            read_defaults()
            client.settimeout(P19_QUIET_SECONDS)
            try:
                stream.peek(1)
            except socket.timeout:
                pass
            else:
                raise ValueError("P28 unexpected SSIP data or close after recovery")
            result = {"client_id": probe.client_id, "requests": requests, "priority": "MESSAGE",
                      "rate": 0, "volume": 100, "language": "en-gb",
                      "queued_messages_not_started": True, "post_recovery_quiet_seconds": P19_QUIET_SECONDS}
            if audible:
                result["listening_gap_seconds"] = P21_LISTEN_SECONDS
            return result


def echo_interruption_evidence(root, audible=False):
    """Exact mapped events and controlled STOP, with independent daemon coverage."""
    module_log, daemon_log = read_p19_logs(root)
    if audible:
        require_pulse_backend(root, module_log, daemon_log)
    lines = [line for line in module_log.splitlines() if line.startswith("P28_")]
    # Split on *every* speech command including unexpected SOUND_ICON.
    parts = re.split(r"Command sent to output module: \|(SPEAK|CHAR|KEY|SOUND_ICON)\n\|", daemon_log)
    commands = parts[1::2]
    frame_pattern = r"Got audio: eventually (\d+) bytes"
    if (not lines or lines.pop(0) != "P28_MODEL_LOADED"
            or commands != [event[0] for event in P28_EVENTS]
            or re.search(frame_pattern, parts[0])
            or "Opening audio failed:" in daemon_log
            or "Discarding audio still coming from the synth" in daemon_log
            or any(marker in module_log for marker in
                   ("P28_ERROR", "QUALIFICATION_ERROR", "FIXED_TEXT_REFUSED", "QUALIFICATION_SPEECH_REFUSED"))):
        raise ValueError("P28 wrong model, speech command sequence or audio state")
    evidence = []
    for number, ((command, token, text), part) in enumerate(zip(P28_EVENTS, parts[2::2]), 1):
        gated = number in P28_GATED
        expected_start = [f"P28_SET {number} 0 100 en-gb",
                          f"P28_START {number} {command} {token!r} {text!r}",
                          f"P28_ENTER {number}"]
        if lines[:3] != expected_start:
            raise ValueError("P28 incorrect settings, identity or fixed echo mapping")
        del lines[:3]
        emitted = []
        peak = energy = 0
        while lines and (match := re.fullmatch(rf"P28_FRAME {number} (\d+) (\d+) (\d+)", lines[0])):
            size, frame_peak, frame_energy = map(int, match.groups())
            lines.pop(0)
            if not valid_amplitude(size, frame_peak, frame_energy):
                raise ValueError("P28 invalid PCM frame or amplitude evidence")
            emitted.append(size)
            peak = max(peak, frame_peak)
            energy += frame_energy
        decoded = list(map(int, re.findall(frame_pattern, part)))
        total = sum(emitted)
        if not 0 < total <= 60 * 22050 * 2 or decoded != emitted:
            raise ValueError("P28 emitted and dispatcher PCM evidence differs")
        if gated:
            if lines[:2] != [f"P28_READY {number}", f"P28_STOP {number}"] or emitted != [P19_FRAME_BYTES]:
                raise ValueError("P28 missing gate/STOP or extra frame after gate")
            del lines[:2]
        outcome = "cancelled" if gated else "completed"
        match = re.fullmatch(rf"P28_RESULT {number} {outcome} (\d+) (\d+) (\d+) (\d+|-)",
                             lines.pop(0) if lines else "")
        cleared = "Clearing playback queue." in part
        if (not match or int(match[1]) != total or int(match[2]) != len(emitted)
                or cleared != gated):
            raise ValueError("P28 result or queue-clear evidence inconsistent")
        engine_bytes = int(match[3])
        if gated:
            if (not total < engine_bytes <= 60 * 22050 * 2 or engine_bytes % 2 or match[4] == "-"
                    or int(match[4]) > P19_TIMEOUT * 1e9):
                raise ValueError("P28 no withheld real PCM or bounded STOP terminal evidence")
        else:
            if engine_bytes != total or match[4] != "-":
                raise ValueError("P28 incomplete recovery PCM or unexpected stop")
            validate_peak(peak, energy, 1.0)
        evidence.append({"module_request_number": number, "command": command, "input": token,
                         "expected_spoken_text": text, "outcome": outcome,
                         "module_pcm_bytes": total, "engine_chunk_bytes": engine_bytes,
                         "module_frames": len(emitted), "dispatcher_decoded_bytes": sum(decoded),
                         "dispatcher_decoded_frames": len(decoded), "module_pcm_peak": peak,
                         "module_pcm_rms": round(math.sqrt(energy / (total // 2)), 6),
                         "controlled_gate": gated, "queue_clear_logged": cleared,
                         "stop_to_module_terminal_seconds": round(int(match[4]) / 1e9, 6) if gated else None})
    if lines:
        raise ValueError("P28 extra module activity after recovery")
    return {"model_loads": 1, "module_requests": len(P28_EVENTS), "requests": evidence,
            "command_sequence_verified": True, "queued_events_not_sent_to_module": True,
            "fixed_mapping_verified": True, "amplitude_observation": "module_emitted_signed_int16_pcm"}


class StreamTrace:
    """Bounded, change-only private stream observations, including refusals."""

    def __init__(self):
        self.started = time.monotonic()
        self.records = []
        self.samples = 0
        self.dropped_records = 0

    def observe(self, stage, request_number=None):
        def record(observation):
            elapsed = round(time.monotonic() - self.started, 6)
            entry = {"stage": stage, "request_number": request_number, **observation}
            self.samples += 1
            if self.records and self.records[-1]["observation"] == entry:
                self.records[-1]["samples"] += 1
                self.records[-1]["last_seconds"] = elapsed
                return
            if len(self.records) == P22_TRACE_LIMIT:
                self.records.pop(0)
                self.dropped_records += 1
            self.records.append({"observation": entry, "first_seconds": elapsed,
                                 "last_seconds": elapsed, "samples": 1})
        return record

    def evidence(self):
        return {"total_samples": self.samples, "dropped_records": self.dropped_records,
                "initial_pending_link_budget_seconds": P22_INITIAL_LINK_BUDGET,
                "records": self.records}


def wait_for_p21_stream(proc, root, env, route, number, trace=None, echo_mode=False):
    deadline = time.monotonic() + P19_TIMEOUT
    pending_index = None
    pending_deadline = deadline
    while time.monotonic() < pending_deadline:
        if proc.poll() is not None:
            raise ValueError("P21 private daemon exited before playback observation")
        _, daemon_log = read_p19_logs(root)
        groups = ([frames for _, frames in dispatcher_echo_groups(daemon_log)]
                  if echo_mode else dispatcher_frame_groups(daemon_log))
        if len(groups) > number:
            raise ValueError("P21 unexpected additional speech request")
        if len(groups) == number and groups[-1]:
            observer = trace.observe("await_playback", number) if trace else None
            remaining = pending_deadline - time.monotonic()
            if remaining <= 0:
                break
            try:
                index = AUDIO_ROUTE.require_stream(env, route, proc.pid, observe=observer,
                                                   allow_initial_pending=number == 1,
                                                   timeout=min(3, remaining))
            except subprocess.TimeoutExpired as exc:
                if pending_index is not None:
                    raise ValueError("P22 initial pending audio linkage query timed out") from exc
                raise
            observed = time.monotonic()
            if observed >= pending_deadline:
                break
            if isinstance(index, AUDIO_ROUTE.PendingPlaybackLink):
                if pending_index is None:
                    pending_index = index.stream_index
                    pending_deadline = min(deadline, observed + P22_INITIAL_LINK_BUDGET)
                elif pending_index != index.stream_index:
                    raise ValueError("P22 pending private playback stream identity changed")
            elif pending_index is not None and index != pending_index:
                raise ValueError("P22 pending private playback stream disappeared or changed")
            elif index is not None:
                return index
        remaining = pending_deadline - time.monotonic()
        if remaining > 0:
            time.sleep(min(0.02, remaining))
    if pending_index is not None:
        raise ValueError("P22 initial pending audio linkage did not resolve within qualification budget")
    raise ValueError("P21 expected private playback stream not independently observed")


def audible_query(proc, endpoint, root, env, route, trace=None):
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as client:
        client.settimeout(P19_TIMEOUT)
        client.connect(str(endpoint))
        with client.makefile("rb") as stream:
            probe = InterruptionProbe(client, stream)
            probe.setup()
            requests = []
            for number in range(1, 4):
                cancel = number == 2
                message, early = probe.submit(P20_LONG_TEXT if cancel else PCM_TEST_TEXT)
                probe.lifecycle(message, early, (701,))
                index = wait_for_p21_stream(proc, root, env, route, number, trace=trace)
                item = {"message_id": message, "pulse_stream_index": index,
                        "outcome": "cancelled" if cancel else "completed"}
                if cancel:
                    # Client-only listening window; synthesis is never gated.
                    time.sleep(P21_PLAY_SECONDS)
                    observer = trace.observe("before_cancel", number) if trace else None
                    if AUDIO_ROUTE.require_stream(env, route, proc.pid, observe=observer) != index:
                        raise ValueError("P21 playback stream changed or disappeared before cancellation")
                    item.update(probe.cancel(message))
                else:
                    probe.lifecycle(message, [], (702,))
                requests.append(item)
                if number != 3:
                    time.sleep(P21_LISTEN_SECONDS)
            client.settimeout(P19_QUIET_SECONDS)
            try:
                stream.peek(1)
            except socket.timeout:
                pass
            else:
                raise ValueError("P21 unexpected SSIP data or close after recovery")
            return {"client_id": probe.client_id, "requests": requests,
                    "cancel_delay_after_stream_observation_seconds": P21_PLAY_SECONDS,
                    "listening_gap_seconds": P21_LISTEN_SECONDS,
                    "post_recovery_quiet_seconds": P19_QUIET_SECONDS}


def require_pulse_backend(root, module_log, daemon_log):
    launcher = read_p19_log(root, "launcher.log")
    if ("Using pulse audio output method" not in daemon_log + launcher
            or any(marker in daemon_log + launcher + module_log for marker in
                   ("Opening audio failed:", "pa_simple_new() failed", "Pulse ERROR:",
                    "Audio: pulse_play()", "Can't use pulse:"))):
        raise ValueError("P21 PulseAudio backend not confirmed or reported an audio error")


def audible_evidence(root, rate_async=False, combined=False):
    module_log, daemon_log = read_p19_logs(root)
    require_pulse_backend(root, module_log, daemon_log)
    return async_interruption_evidence(root, audible=True, rate_async=rate_async, combined=combined)


def rate_interruption_query(endpoint, root, *, proc=None, env=None, route=None, trace=None,
                            combined=False):
    """One warm private worker: rate or combined settings, cancellation and recovery."""
    label = "P26" if combined else "P24"
    sequence = P26_SETTINGS if combined else tuple((rate, None) for rate in P24_RATES)
    audible = proc is not None
    if (audible and (env is None or route is None)
            or not audible and any(item is not None for item in (env, route, trace))):
        raise ValueError(f"{label} inconsistent audio observation context")
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as client:
        client.settimeout(P19_TIMEOUT)
        client.connect(str(endpoint))
        with client.makefile("rb") as stream:
            probe = InterruptionProbe(client, stream)
            probe.setup()
            requests = []

            def read_setting(name, expected):
                probe.send(f"GET {name}")
                if read_frame(stream) != (251, [str(expected)]):
                    raise ValueError(f"{label} SSIP {name.lower()} readback mismatch")

            for number, (rate, volume) in enumerate(sequence, 1):
                probe.send(f"SET SELF RATE {rate}")
                if read_frame(stream) != (203, []):
                    raise ValueError(f"{label} SSIP rate setting refused")
                if combined:
                    probe.send(f"SET SELF VOLUME {volume}")
                    if read_frame(stream) != (218, []):
                        raise ValueError("P26 SSIP volume setting refused")
                # Read both after both mutations to catch coupled/stale state.
                read_setting("RATE", rate)
                if combined:
                    read_setting("VOLUME", volume)
                    if number == 1:
                        for name, invalid, code in (("RATE", -101, 410), ("RATE", 101, 409),
                                                    ("VOLUME", -101, 414), ("VOLUME", 101, 413)):
                            probe.send(f"SET SELF {name} {invalid}")
                            if read_frame(stream) != (code, []):
                                raise ValueError("P26 out-of-range setting not refused")
                            read_setting("RATE", rate)
                            read_setting("VOLUME", volume)
                cancel = number == 4
                message, early = probe.submit(P20_LONG_TEXT if cancel else PCM_TEST_TEXT)
                item = {"message_id": message, "rate": rate,
                        "outcome": "cancelled" if cancel else "completed"}
                if combined:
                    item["volume"] = volume
                probe.lifecycle(message, early, (701,) if cancel or audible else (701, 702))
                if audible:
                    index = wait_for_p21_stream(proc, root, env, route, number, trace=trace)
                    item["pulse_stream_index"] = index
                    if cancel:
                        time.sleep(P21_PLAY_SECONDS)
                        observer = trace.observe("before_cancel", number) if trace else None
                        if AUDIO_ROUTE.require_stream(env, route, proc.pid, observe=observer) != index:
                            raise ValueError(f"{label} playback stream changed or disappeared before cancellation")
                    else:
                        probe.lifecycle(message, [], (702,))
                elif cancel:
                    wait_for_p20_stage(root, number, after_pcm=True)
                if cancel:
                    item["stage"] = "audible_playback" if audible else "after_decoded_pcm"
                    item.update(probe.cancel(message))
                requests.append(item)
                if audible and number < len(sequence):
                    time.sleep(P21_LISTEN_SECONDS)
            if combined:
                read_setting("RATE", 0)
                read_setting("VOLUME", 100)
            client.settimeout(P19_QUIET_SECONDS)
            try:
                stream.peek(1)
            except socket.timeout:
                pass
            else:
                raise ValueError(f"{label} unexpected SSIP data or close after reset")
            result = {"client_id": probe.client_id, "requests": requests,
                      "post_reset_quiet_seconds": P19_QUIET_SECONDS}
            if combined:
                result.update(out_of_range_rates_refused=[-101, 101],
                              out_of_range_volumes_refused=[-101, 101])
            if audible:
                result.update(cancel_delay_after_stream_observation_seconds=P21_PLAY_SECONDS,
                              listening_gap_seconds=P21_LISTEN_SECONDS)
            return result


# Synthetic-only inputs; never accept arbitrary caller text on the qualification CLI.
# Match the candidate engine's 60-second PCM cap (22,050 Hz, mono, signed int16).
# The audible END event follows playback, not the module's synthesis END.
P29_PCM_BYTES_PER_SECOND = 22050 * 2
P29_PCM_LIMIT_BYTES = 60 * P29_PCM_BYTES_PER_SECOND
P29_AUDIBLE_END_BUDGET = P29_PCM_LIMIT_BYTES / P29_PCM_BYTES_PER_SECOND + P19_TIMEOUT
P29_SAMPLE = "Build passed. Continue."
P29_COMPLEX = "Café résumé.\n.\nRead <tag> & continue."
P29_CASES = ((P29_SAMPLE, 0, 100, False), (P29_SAMPLE, -100, 0, False),
             (P29_SAMPLE, 100, -50, False), (P29_COMPLEX, 0, 100, False),
             (P20_LONG_TEXT, 0, 100, True),
             ("This sentence must not be heard.", 0, -100, False),
             ("Ready for the next task.", 0, 100, False))


# Separate fixed manual sequences, not a caller-supplied text interface.
P29_MANUAL_CASES = {
    "pronunciation": (("Café résumé. Read tag and continue.", 0, 100, False),
                      ("Café résumé.\n.\nRead tag and continue.", 0, 100, False),
                      P29_CASES[3]),
    "recovery": P29_CASES[4:],
}
P29_MANUAL_PROMPTS = {
    "pronunciation": ("Accented words, ordinary sentence punctuation.",
                      "Same words, with an isolated full stop on its own line.",
                      "Same accented words and isolated full stop, with angle brackets and ampersand."),
    "recovery": ("Long passage, automatically cancelled; may stop before audible onset.",
                 "Muted sentence. Expect silence.",
                 "Recovery sentence. Expect normal rate and volume."),
}


def p29_cases(manual=None):
    if manual is None:
        return P29_CASES
    if manual not in P29_MANUAL_CASES:
        raise ValueError("P29 unknown manual scenario")
    return P29_MANUAL_CASES[manual]


def p29_require_local_terminal(stage="P29"):
    if (not sys.stdin.isatty() or not sys.stderr.isatty()
            or any(os.environ.get(key) for key in ("SSH_CONNECTION", "SSH_CLIENT", "SSH_TTY"))):
        raise ValueError(f"{stage} manual listening requires a local interactive laptop terminal")


def p29_wait_for_enter(scenario, number, prompts):
    # The independent robotic instruction finishes before Enter can submit
    # any candidate speech. Keep a text equivalent on the ordinary terminal.
    label = P29_MANUAL_PROMPTS[scenario][number - 1]
    instruction = f"{scenario.capitalize()} {number} of {len(p29_cases(scenario))}: {label}"
    wait_for_manual_enter(instruction, f"{scenario}-{number}", prompts)


def wait_for_manual_enter(instruction, label, prompts, stage="P29"):
    ready = "Press Enter when ready, or Control C to stop."
    prompts.speak(instruction + " " + ready, label)
    print(instruction + " " + ready, file=sys.stderr, flush=True)
    while True:
        answer = sys.stdin.readline()
        if answer == "":
            raise ValueError(f"{stage} manual input closed before sample")
        if answer in ("\n", "\r\n"):
            return
        prompts.speak("Sample not started. Press Enter when ready.", "enter-again")
        print("Sample not started. Enter only.", file=sys.stderr, flush=True)


def p29_submit(probe, text, manual=None):
    if text not in {case[0] for case in p29_cases(manual)}:
        raise ValueError("P29 synthetic qualification text only")
    probe.send("SPEAK")
    if read_frame(probe.stream) != (230, []):
        raise ValueError("P29 SSIP SPEAK refused")
    wire = "\r\n".join("." + line if line.startswith(".") else line for line in text.split("\n"))
    probe.client.sendall(wire.encode("utf-8") + b"\r\n.\r\n")
    return probe.queued_reply()


def wait_for_p29_pcm(root, number):
    deadline = time.monotonic() + P19_TIMEOUT
    while time.monotonic() < deadline:
        module_log, daemon_log = read_p19_logs(root)
        groups = dispatcher_echo_groups(daemon_log)
        if (f"P29_RESULT {number} " in module_log or "P29_ERROR" in module_log
                or len(groups) > number):
            raise ValueError("P29 missed ungated cancellation window")
        if (f"P29_ENTER {number}\n" in module_log and len(groups) == number
                and groups[-1][0] == "SPEAK" and groups[-1][1]):
            return
        time.sleep(0.002)
    raise ValueError("P29 decoded PCM not observed before cancellation")


def p29_wait_for_audible_end(probe, number, message, stage="P29"):
    """Only the correlated playback END may take the full PCM duration.

    The existing diagnostic allowance covers terminal delivery beyond the
    engine's maximum audio duration. This is a failure bound, never a delay
    before success or cancellation. Restore the short protocol timeout even
    on failure.
    """
    deadline = time.monotonic() + P29_AUDIBLE_END_BUDGET

    def remaining():
        seconds = deadline - time.monotonic()
        if seconds <= 0:
            raise socket.timeout()
        probe.client.settimeout(seconds)

    try:
        if probe.event(*read_frame(probe.stream, before_line=remaining)) != (702, message):
            raise ValueError(f"{stage} request {number} wrong playback END identity")
        if time.monotonic() > deadline:
            raise socket.timeout()
    except socket.timeout:
        raise ValueError(f"{stage} request {number} timed out awaiting playback END "
                         f"(PCM-bound budget {P29_AUDIBLE_END_BUDGET:g} seconds)") from None
    finally:
        probe.client.settimeout(P19_TIMEOUT)


def p29_query(endpoint, root, *, proc=None, env=None, route=None, trace=None, manual=None, prompts=None):
    audible = proc is not None
    cases = p29_cases(manual)
    if manual is not None and (not audible or prompts is None):
        raise ValueError("P29 manual scenario requires audible mode and independent instructions")
    if prompts is not None and manual is None:
        raise ValueError("P29 independent instructions require manual scenario")
    if (audible and (env is None or route is None)
            or not audible and any(x is not None for x in (env, route, trace))):
        raise ValueError("P29 inconsistent audio observation context")
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as client:
        client.settimeout(P19_TIMEOUT)
        client.connect(str(endpoint))
        with client.makefile("rb") as stream:
            probe = InterruptionProbe(client, stream)
            probe.setup()

            def setting(command, code, data=()):
                probe.send(command)
                if read_frame(stream) != (code, list(data)):
                    raise ValueError("P29 SSIP setting or readback refused")

            for name, value, code in (("LANGUAGE", "en-GB", 201), ("VOICE_TYPE", "FEMALE1", 209),
                                      ("PUNCTUATION", "NONE", 205), ("SSML_MODE", "OFF", 219),
                                      ("PITCH", "0", 204), ("SPELLING", "OFF", 207),
                                      ("CAP_LET_RECOGN", "NONE", 206)):
                setting(f"SET SELF {name} {value}", code)
            setting("GET LANGUAGE", 251, ("en-gb",))
            setting("GET PUNCTUATION", 251, ("none",))
            requests = []
            for number, (text, rate, volume, cancel) in enumerate(cases, 1):
                if manual is not None:
                    p29_wait_for_enter(manual, number, prompts)
                    if AUDIO_ROUTE.route_snapshot(env, route["sink_name"]) != route:
                        raise ValueError("P29 audio route changed while waiting for operator")
                setting(f"SET SELF RATE {rate}", 203)
                setting(f"SET SELF VOLUME {volume}", 218)
                setting("GET RATE", 251, (str(rate),))
                setting("GET VOLUME", 251, (str(volume),))
                message, early = p29_submit(probe, text, manual=manual)
                item = {"message_id": message, "rate": rate, "volume": volume,
                        "outcome": "cancelled" if cancel else "completed"}
                probe.lifecycle(message, early, (701,) if cancel or audible else (701, 702))
                if audible:
                    index = wait_for_p21_stream(proc, root, env, route, number, trace=trace)
                    item["pulse_stream_index"] = index
                    if cancel:
                        observer = trace.observe("before_cancel", number) if trace else None
                        if AUDIO_ROUTE.require_stream(env, route, proc.pid, observe=observer) != index:
                            raise ValueError("P29 playback stream changed before cancellation")
                    else:
                        p29_wait_for_audible_end(probe, number, message)
                elif cancel:
                    wait_for_p29_pcm(root, number)
                if cancel:
                    item["stage"] = "routed_playback" if audible else "after_decoded_pcm"
                    item.update(probe.cancel(message))
                requests.append(item)
                if audible and manual is None and number < len(cases):
                    time.sleep(P21_LISTEN_SECONDS)
            setting("GET RATE", 251, ("0",))
            setting("GET VOLUME", 251, ("100",))
            setting("GET LANGUAGE", 251, ("en-gb",))
            setting("GET PUNCTUATION", 251, ("none",))
            client.settimeout(P19_QUIET_SECONDS)
            try:
                stream.peek(1)
            except socket.timeout:
                pass
            else:
                raise ValueError("P29 unexpected SSIP data or close after recovery")
            return {"client_id": probe.client_id, "requests": requests,
                    "post_recovery_quiet_seconds": P19_QUIET_SECONDS,
                    **({"playback_end_budget_seconds": P29_AUDIBLE_END_BUDGET,
                        **({"listening_gap_seconds": P21_LISTEN_SECONDS} if manual is None
                           else {"manual_scenario": manual, "operator_enter_confirmations": len(requests),
                                 "automatic_listening_gap": False})} if audible else {})}


def p30_query(endpoint, root=None, *, proc=None, env=None, route=None, trace=None,
              manual=None, prompts=None):
    """One private connection; full silent or separate local listening group."""
    selected = PUNCTUATION.cases(manual)
    audible = manual is not None
    context = (root, proc, env, route, trace, prompts)
    if (audible and any(item is None for item in context)
            or not audible and any(item is not None for item in context)):
        raise ValueError("P30 inconsistent local manual audio observation context")
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as client:
        client.settimeout(P19_TIMEOUT)
        client.connect(str(endpoint))
        with client.makefile("rb") as stream:
            probe = InterruptionProbe(client, stream)
            probe.setup()

            def setting(command, code, data=()):
                probe.send(command)
                if read_frame(stream) != (code, list(data)):
                    raise ValueError("P30 SSIP setting or readback refused")

            for name, value, code in (("LANGUAGE", "en-GB", 201), ("VOICE_TYPE", "FEMALE1", 209),
                                      ("PUNCTUATION", "NONE", 205), ("SSML_MODE", "OFF", 219),
                                      ("PITCH", "0", 204), ("SPELLING", "OFF", 207),
                                      ("CAP_LET_RECOGN", "NONE", 206), ("RATE", "0", 203),
                                      ("VOLUME", "100", 218)):
                setting(f"SET SELF {name} {value}", code)
            setting("GET LANGUAGE", 251, ("en-gb",))
            setting("GET RATE", 251, ("0",))
            setting("GET VOLUME", 251, ("100",))
            requests = []
            for number, (level, command, text, expected) in enumerate(selected, 1):
                if audible:
                    wait_for_manual_enter(PUNCTUATION.manual_instruction(manual, number),
                                          f"punctuation-{manual}-{number}", prompts, stage="P30")
                    if AUDIO_ROUTE.route_snapshot(env, route["sink_name"]) != route:
                        raise ValueError("P30 audio route changed while waiting for operator")
                setting(f"SET SELF PUNCTUATION {level.upper()}", 205)
                setting("GET PUNCTUATION", 251, (level,))
                if command == "SPEAK":
                    probe.send("SPEAK")
                    if read_frame(stream) != (230, []):
                        raise ValueError("P30 SSIP SPEAK refused")
                    wire = "\r\n".join("." + line if line.startswith(".") else line for line in text.split("\n"))
                    client.sendall(wire.encode("ascii") + b"\r\n.\r\n")
                    message, early = probe.queued_reply()
                else:
                    message, early = probe.submit_echo("CHAR", ".")
                probe.lifecycle(message, early, (701,) if audible else (701, 702))
                item = {"message_id": message, "punctuation": level,
                        "client_command": command, "expected_words_and_punctuation": expected,
                        "outcome": "completed"}
                if audible:
                    item["pulse_stream_index"] = wait_for_p21_stream(
                        proc, root, env, route, number, trace=trace)
                    p29_wait_for_audible_end(probe, number, message, stage="P30")
                requests.append(item)
                # The server must not reset the client's requested setting when
                # it resets only the forwarded per-message module setting.
                setting("GET PUNCTUATION", 251, (level,))
            if manual == "character":
                # Restore NONE without adding an unannounced speech sample.
                setting("SET SELF PUNCTUATION NONE", 205)
                setting("GET PUNCTUATION", 251, ("none",))
            setting("GET LANGUAGE", 251, ("en-gb",))
            setting("GET RATE", 251, ("0",))
            setting("GET VOLUME", 251, ("100",))
            client.settimeout(P19_QUIET_SECONDS)
            try:
                stream.peek(1)
            except socket.timeout:
                pass
            else:
                raise ValueError("P30 unexpected SSIP data or close after reset")
            result = {"client_id": probe.client_id, "requests": requests,
                      "post_reset_quiet_seconds": P19_QUIET_SECONDS}
            if audible:
                result.update(manual_scenario=manual, operator_enter_confirmations=len(requests),
                              automatic_listening_gap=False, punctuation_reset_verified=True,
                              playback_end_budget_seconds=P29_AUDIBLE_END_BUDGET)
            return result


def p30_evidence(root, audible=False, manual=None):
    # Independently verify the dispatcher transformation against the reviewed
    # semantic fixture, then exact (not whitespace-normalized) identity at the
    # unchanged P29 adapter, which accepts only a forwarded NONE setting.
    if audible != (manual is not None):
        raise ValueError("P30 manual evidence requires explicit audible mode")
    logs = read_p19_logs(root)
    if audible:
        require_pulse_backend(root, *logs)
    cases = PUNCTUATION.forwarded_cases(logs[1], manual=manual)
    evidence = p29_pcm_evidence(cases, *logs, audible=audible, duration_order=False, mute=False)
    for item, (level, command, _, expected), (literal, *_settings) in zip(
            evidence["requests"], PUNCTUATION.cases(manual), cases):
        item.update(punctuation=level, client_command=command, module_command="SPEAK",
                    module_punctuation="none", expected_words_and_punctuation=expected,
                    forwarded_text=literal,
                    forwarded_text_sha256=hashlib.sha256(literal.encode("utf-8")).hexdigest())
    return evidence


def p29_evidence(root, audible=False, manual=None):
    cases = p29_cases(manual)
    if manual is not None and not audible:
        raise ValueError("P29 manual evidence requires audible mode")
    module_log, daemon_log = read_p19_logs(root)
    if audible:
        require_pulse_backend(root, module_log, daemon_log)
    return p29_pcm_evidence(cases, module_log, daemon_log, audible=audible,
                            duration_order=manual is None, mute=manual != "pronunciation")


def p29_pcm_evidence(cases, module_log, daemon_log, *, audible, duration_order, mute):
    """Common strict P29 PCM/digest parser; scenarios declare their own metrics."""
    lines = [line for line in module_log.splitlines() if line.startswith("P29_")]
    parts = re.split(r"Command sent to output module: \|(SPEAK|CHAR|KEY|SOUND_ICON)\n\|", daemon_log)
    event_pattern = r"Got audio: eventually (\d+) bytes|Discarding audio still coming from the synth"
    if (not lines or lines.pop(0) != "P29_MODEL_LOADED" or parts[1::2] != ["SPEAK"] * len(cases)
            or re.search(event_pattern, parts[0]) or "Opening audio failed:" in daemon_log
            or "P29_ERROR" in module_log):
        raise ValueError("P29 unexpected model, command or audio failure")
    requests = []
    base_scale = None
    for number, ((text, rate, volume, cancel), part) in enumerate(zip(cases, parts[2::2]), 1):
        normalized = unicodedata.normalize("NFKC", text).encode("utf-8")
        expected = [f"P29_START {number} {rate} {volume} {len(normalized)} {hashlib.sha256(normalized).hexdigest()}",
                    f"P29_ENTER {number}"]
        if lines[:2] != expected:
            raise ValueError("P29 text, settings or start evidence mismatch")
        del lines[:2]
        frames = []
        peak = energy = 0
        while lines and (frame := re.fullmatch(rf"P29_FRAME {number} (\d+) (\d+) (\d+)", lines[0])):
            size, p, e = map(int, frame.groups())
            if not valid_amplitude(size, p, e):
                raise ValueError("P29 invalid PCM amplitude evidence")
            frames.append(size)
            peak, energy = max(p, peak), energy + e
            lines.pop(0)
        stopped = lines[:1] == [f"P29_STOP {number}"]
        if stopped:
            lines.pop(0)
        if (stopped and not cancel) or (cancel and not audible and not stopped):
            raise ValueError("P29 missing or unexpected module STOP")
        outcome = "cancelled" if stopped else "completed"
        terminal = re.fullmatch(
            rf"P29_RESULT {number} {outcome} (\d+) (\d+) (\d+) (\d+|-) ([0-9.eE+-]+) ([0-9.eE+-]+)",
            lines.pop(0) if lines else "")
        if (terminal is None or int(terminal[1]) != sum(frames) or int(terminal[2]) != len(frames)
                or not sum(frames) <= int(terminal[3]) <= P29_PCM_LIMIT_BYTES):
            raise ValueError("P29 terminal or PCM coverage mismatch")
        scale, gain = float(terminal[5]), float(terminal[6])
        if not math.isfinite(scale) or scale <= 0 or gain != (volume + 100) / 200:
            raise ValueError("P29 invalid effective rate or gain")
        if base_scale is None:
            base_scale = scale
        if not math.isclose(scale, base_scale * 2 ** (-rate / 100), rel_tol=1e-9):
            raise ValueError("P29 effective rate mismatch")
        events = [int(m[1]) if m[1] else None for m in re.finditer(event_pattern, part)]
        discarded = events.count(None)
        decoded = [n for n in events if n is not None]
        if events != decoded + [None] * discarded or len(events) != len(frames) or decoded != frames[:len(decoded)]:
            raise ValueError("P29 emitted/decoded PCM coverage mismatch")
        clear = "Clearing playback queue." in part
        if cancel:
            if not clear or not decoded:
                raise ValueError("P29 cancellation stage or queue clear missing")
            if stopped:
                if terminal[4] == "-" or int(terminal[4]) > P19_TIMEOUT * 1e9:
                    raise ValueError("P29 STOP terminal evidence missing")
            elif (terminal[4] != "-" or int(terminal[3]) != sum(frames)
                  or not any(marker in part for marker in (
                      "module is already done, stop speak_queue directly",
                      "we sent STOP too late, now tell the speak queue"))):
                raise ValueError("P29 daemon-side cancellation evidence missing")
        elif (clear or discarded or not decoded or terminal[4] != "-" or int(terminal[3]) != sum(frames)):
            raise ValueError("P29 unexpected discard, queue clear or incomplete speech")
        validate_peak(peak, energy, gain, partial=stopped)
        requests.append({"outcome": outcome, "rate": rate, "volume": volume, "effective_length_scale": scale,
                         "volume_gain": gain, "module_pcm_bytes": sum(frames), "engine_chunk_bytes": int(terminal[3]),
                         "module_frames": len(frames), "module_pcm_peak": peak, "module_pcm_sum_squares": energy,
                         "dispatcher_pcm_bytes": sum(decoded), "dispatcher_frames": len(decoded),
                         "dispatcher_discarded_frames": discarded, "queue_clear_logged": clear,
                         "stop_to_module_terminal_seconds": int(terminal[4]) / 1e9 if stopped else None})
    if lines:
        raise ValueError("P29 unexpected trailing module evidence")
    if duration_order and not requests[1]["module_pcm_bytes"] > requests[0]["module_pcm_bytes"] > requests[2]["module_pcm_bytes"]:
        raise ValueError("P29 rate duration order not demonstrated")
    return {"model_loads": 1, "module_requests": len(requests), "requests": requests,
            "text_identity_verified": True, "duration_order_verified": duration_order,
            "mute_pcm_zero_verified": mute}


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


def audible_cleanup(env, route, pid, trace, termination_error=None):
    """Read back both safety properties independently, including failed runs."""
    evidence = {"private_daemon_terminated": termination_error is None,
                "private_playback_stream_removed": False,
                "audio_route_unchanged_at_readback": False}
    errors = {}
    if termination_error is not None:
        errors["termination"] = str(termination_error)[:160] or type(termination_error).__name__
    try:
        AUDIO_ROUTE.require_stream_gone(env, pid, observe=trace.observe("after_cleanup"))
        evidence["private_playback_stream_removed"] = True
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError, KeyboardInterrupt) as exc:
        errors["stream"] = str(exc)[:160] or type(exc).__name__
    try:
        observed = AUDIO_ROUTE.route_snapshot(env, route["sink_name"])
        evidence["audio_route_unchanged_at_readback"] = observed == route
        if observed != route:
            errors["route"] = "Audio route or sink volume changed during qualification"
            evidence["observed_route"] = observed
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError, KeyboardInterrupt) as exc:
        errors["route"] = str(exc)[:160] or type(exc).__name__
    evidence["errors"] = errors
    return evidence


def qualify(candidate, pcm_test=False, interruption_test=False, async_interruption_test=False,
            audio_sink=None, expected_audio_route=None, rate_test=False,
            rate_interruption_test=False, rate_audio_sink=None, volume_test=False, volume_audio_sink=None,
            combined_test=False, combined_audio_sink=None, echo_test=False, echo_audio_sink=None,
            echo_compare_test=False, echo_compare_audio_sink=None,
            standalone_compare_test=False, standalone_compare_audio_sink=None,
            echo_interrupt_test=False, echo_interrupt_audio_sink=None,
            plain_text_test=False, plain_text_audio_sink=None, plain_text_manual=None,
            punctuation_test=False, punctuation_audio_sink=None, punctuation_manual=None):
    if plain_text_manual is not None:
        p29_cases(plain_text_manual)
        INFERENCE.require(plain_text_audio_sink is not None and not plain_text_test,
                          "P29 manual scenario requires explicit audible mode")
        p29_require_local_terminal()
        MANUAL_PROMPTS.require_prerequisites()
    INFERENCE.require((punctuation_audio_sink is None) == (punctuation_manual is None),
                      "P30 manual scenario requires explicit audible mode")
    if punctuation_manual is not None:
        PUNCTUATION.cases(punctuation_manual)
    punctuation_mode = punctuation_test or punctuation_audio_sink is not None
    text_mode = plain_text_test or plain_text_audio_sink is not None or punctuation_mode
    audible_test = any(sink is not None for sink in
                       (audio_sink, rate_audio_sink, volume_audio_sink, combined_audio_sink,
                        echo_audio_sink, echo_compare_audio_sink, standalone_compare_audio_sink,
                        echo_interrupt_audio_sink, plain_text_audio_sink, punctuation_audio_sink))
    rate_async = rate_interruption_test or rate_audio_sink is not None
    volume_mode = volume_test or volume_audio_sink is not None
    combined_mode = combined_test or combined_audio_sink is not None
    echo_comparison = echo_compare_test or echo_compare_audio_sink is not None
    standalone_comparison = standalone_compare_test or standalone_compare_audio_sink is not None
    comparison_mode = echo_comparison or standalone_comparison
    comparison_options = ({"standalone_comparison": True} if standalone_comparison else
                          {"comparison": True} if echo_comparison else {})
    echo_interruption = echo_interrupt_test or echo_interrupt_audio_sink is not None
    echo_mode = echo_test or echo_audio_sink is not None or comparison_mode or echo_interruption
    INFERENCE.require(sum((pcm_test, interruption_test, async_interruption_test, audio_sink is not None,
                           rate_test, rate_interruption_test, rate_audio_sink is not None,
                           volume_test, volume_audio_sink is not None, combined_test,
                           combined_audio_sink is not None, echo_test, echo_audio_sink is not None,
                           echo_compare_test, echo_compare_audio_sink is not None,
                           standalone_compare_test, standalone_compare_audio_sink is not None,
                           echo_interrupt_test, echo_interrupt_audio_sink is not None,
                           plain_text_test, plain_text_audio_sink is not None, punctuation_test,
                           punctuation_audio_sink is not None)) <= 1,
                      "Select one qualification mode")
    INFERENCE.require(expected_audio_route is None or audible_test, "Expected route requires audible mode")
    INFERENCE.require(os.getuid() == os.geteuid() and os.geteuid() != 0, "Run as ordinary user")
    if punctuation_manual is not None:
        p29_require_local_terminal(stage="P30")
        MANUAL_PROMPTS.require_prerequisites()
    dictionary = PUNCTUATION.dictionary_identity(DISPATCHER.DISPATCHER) if punctuation_mode else None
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
            shutil.copyfile(ROOT / ("roles/fedora_accessibility_speech/files/piper_dispatcher_text.py"
                                    if text_mode else "tests/fixtures/speechd_piper_handshake.py"), module)
            module.chmod(0o700)
            config = root / "config/modules/qualification-piper.json"
            settings = {"verified_model": str(root / "model" / (INFERENCE.VOICE + ".onnx"))}
            if pcm_test or interruption_test or async_interruption_test or audible_test or rate_test or rate_async or volume_mode or combined_mode or echo_mode or text_mode:
                engine = root / "piper_engine.py"
                shutil.copyfile(ROOT / "roles/fedora_accessibility_speech/files/piper_engine.py", engine)
                settings["engine"] = str(engine)
            if interruption_test:
                settings["interruption_test"] = True
            if text_mode:
                settings["qualification_evidence"] = True
            elif echo_interruption:
                settings["echo_interrupt_test"] = True
            elif standalone_comparison:
                settings["standalone_compare_test"] = True
            elif echo_comparison:
                settings["echo_compare_test"] = True
            elif echo_mode:
                settings["echo_test"] = True
            elif combined_mode:
                settings["combined_test"] = True
            elif volume_mode:
                settings["volume_test"] = True
            elif rate_async:
                settings["async_rate_test"] = True
            elif async_interruption_test or audible_test:
                settings["async_interruption_test"] = True
            if rate_test:
                settings["rate_test"] = True
            config.write_text(json.dumps(settings))
            audio_config = 'AudioOutputMethod "alsa"\nAudioALSADevice "qualification_null"\n'
            prompts = None
            if audible_test:
                pulse_env = AUDIO_ROUTE.private_pulse_environment(root, AUDIO_ROUTE.session_socket())
                route = AUDIO_ROUTE.route_snapshot(pulse_env,
                                                   punctuation_audio_sink if punctuation_mode else
                                                   plain_text_audio_sink if text_mode else
                                                   echo_interrupt_audio_sink if echo_interruption else
                                                   standalone_compare_audio_sink if standalone_comparison else
                                                   echo_compare_audio_sink if echo_comparison else
                                                   echo_audio_sink if echo_mode else
                                                   combined_audio_sink if combined_mode else
                                                   volume_audio_sink if volume_mode else
                                                   rate_audio_sink if rate_async else audio_sink)
                INFERENCE.require(expected_audio_route is None or route == expected_audio_route,
                                  "Audio route changed between audible qualification runs")
                trace = StreamTrace()
                if plain_text_manual is not None or punctuation_manual is not None:
                    prompts = MANUAL_PROMPTS.ManualPrompts(root, pulse_env, route, AUDIO_ROUTE)
                audio_config = 'AudioOutputMethod "pulse"\n' + f'AudioPulseDevice "{route["sink_name"]}"\n'
            # P27 isolates exact echo; P29 preserves plain punctuation at NONE.
            # Neither qualification loads symbol dictionaries.
            echo_config = (PUNCTUATION.CONFIG if punctuation_mode else
                           'SymbolsPreproc "none"\n' if echo_mode or text_mode else "")
            (root / "config/speechd.conf").write_text(
                ('LogLevel 5\n' if pcm_test or interruption_test or async_interruption_test or audible_test or rate_test or rate_async or volume_mode or combined_mode or echo_mode or text_mode else 'LogLevel 4\n') +
                audio_config + echo_config +
                'AddModule "qualification-piper" "qualification_piper" "qualification-piper.json"\n'
                'DefaultModule qualification-piper\n', encoding="ascii")
            alsa = DISPATCHER.write_null_audio_config(root)
            env = {"PATH": "/usr/bin:/usr/sbin", "LANG": "C.UTF-8", "HOME": str(root / "home"),
                   "XDG_CONFIG_HOME": str(root / "config"), "XDG_CACHE_HOME": str(root / "cache"),
                   "XDG_DATA_HOME": str(root / "data"), "XDG_RUNTIME_DIR": str(root / "runtime"),
                   "ALSA_CONFIG_PATH": str(alsa)}
            if audible_test:
                env.update(pulse_env)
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
                diagnostics = {}
                termination_error = None
                try:
                    modules = DISPATCHER.query(proc, endpoint)
                    INFERENCE.require(modules == [MODULE], "Unexpected effective module set")
                    voices = voice_query(endpoint)
                    INFERENCE.require(voices == [INFERENCE.VOICE + "\ten-GB\tnone"], "Unexpected voice list")
                    if punctuation_mode:
                        dispatcher_version = require_p19_dispatcher(root)
                        if audible_test:
                            speech = p30_query(endpoint, root, proc=proc, env=pulse_env, route=route,
                                               trace=trace, manual=punctuation_manual, prompts=prompts)
                            evidence = p30_evidence(root, audible=True, manual=punctuation_manual)
                        else:
                            speech = p30_query(endpoint)
                            evidence = p30_evidence(root)
                        if PUNCTUATION.dictionary_identity(DISPATCHER.DISPATCHER) != dictionary:
                            raise ValueError("P30 dictionary identity changed during qualification")
                    elif text_mode:
                        dispatcher_version = require_p19_dispatcher(root)
                        manual_options = {"manual": plain_text_manual} if plain_text_manual is not None else {}
                        speech = p29_query(endpoint, root, **manual_options, **({"prompts": prompts} if prompts is not None else {}),
                                           **({"proc": proc, "env": pulse_env,
                                           "route": route, "trace": trace} if audible_test else {}))
                        evidence = p29_evidence(root, audible=audible_test, **manual_options)
                    elif audible_test:
                        dispatcher_version = require_p19_dispatcher(root)
                        if echo_interruption:
                            speech = echo_interruption_query(endpoint, root, proc=proc, env=pulse_env,
                                                             route=route, trace=trace)
                            evidence = echo_interruption_evidence(root, audible=True)
                        elif comparison_mode:
                            speech = echo_query(endpoint, root, proc=proc, env=pulse_env, route=route,
                                                trace=trace, **comparison_options)
                            evidence = echo_evidence(root, audible=True, **comparison_options)
                        elif echo_mode:
                            speech = echo_query(endpoint, root, proc=proc, env=pulse_env, route=route, trace=trace)
                            evidence = echo_evidence(root, audible=True)
                        elif combined_mode:
                            speech = rate_interruption_query(endpoint, root, proc=proc, env=pulse_env,
                                                             route=route, trace=trace, combined=True)
                            evidence = audible_evidence(root, combined=True)
                        elif volume_mode:
                            speech = volume_query(endpoint, root, proc=proc,
                                                  env=pulse_env, route=route, trace=trace)
                            evidence = volume_evidence(root, audible=True)
                        elif rate_async:
                            speech = rate_interruption_query(endpoint, root, proc=proc,
                                                             env=pulse_env, route=route, trace=trace)
                            evidence = audible_evidence(root, rate_async=True)
                        else:
                            speech = audible_query(proc, endpoint, root, pulse_env, route, trace=trace)
                            evidence = audible_evidence(root)
                    elif echo_interruption:
                        dispatcher_version = require_p19_dispatcher(root)
                        speech = echo_interruption_query(endpoint, root)
                        evidence = echo_interruption_evidence(root)
                    elif comparison_mode:
                        dispatcher_version = require_p19_dispatcher(root)
                        speech = echo_query(endpoint, root, **comparison_options)
                        evidence = echo_evidence(root, **comparison_options)
                    elif echo_mode:
                        dispatcher_version = require_p19_dispatcher(root)
                        speech = echo_query(endpoint, root)
                        evidence = echo_evidence(root)
                    elif combined_mode:
                        dispatcher_version = require_p19_dispatcher(root)
                        speech = rate_interruption_query(endpoint, root, combined=True)
                        evidence = async_interruption_evidence(root, combined=True)
                    elif volume_mode:
                        dispatcher_version = require_p19_dispatcher(root)
                        speech = volume_query(endpoint)
                        evidence = volume_evidence(root)
                    elif rate_async:
                        dispatcher_version = require_p19_dispatcher(root)
                        speech = rate_interruption_query(endpoint, root)
                        evidence = async_interruption_evidence(root, rate_async=True)
                    elif async_interruption_test:
                        dispatcher_version = require_p19_dispatcher(root)
                        speech = async_interruption_query(endpoint, root)
                        evidence = async_interruption_evidence(root)
                    elif interruption_test:
                        dispatcher_version = require_p19_dispatcher(root)
                        speech = interruption_query(endpoint, root)
                        evidence = interruption_evidence(root)
                    elif rate_test:
                        dispatcher_version = require_p19_dispatcher(root)
                        speech = rate_query(endpoint)
                        evidence = rate_evidence(root)
                    else:
                        speech = speak_query(endpoint) if pcm_test else None
                        evidence = pcm_evidence(root) if pcm_test else None
                except (OSError, ValueError, RuntimeError, subprocess.SubprocessError,
                        INFERENCE.InferenceError, KeyboardInterrupt) as exc:
                    failure, code = exc, proc.poll()
                    diagnostics = failure_diagnostics(root)
                    if punctuation_mode:
                        try:
                            diagnostics["p30_symbol_evidence"] = PUNCTUATION.failure_evidence(
                                read_p19_log(root, "logs/speech-dispatcher.log"))
                        except (OSError, ValueError) as diagnostic_error:
                            diagnostics["p30_symbol_evidence"] = {"unavailable": str(diagnostic_error)}
                finally:
                    try:
                        DISPATCHER.terminate(proc)
                    except (OSError, RuntimeError, subprocess.SubprocessError, KeyboardInterrupt) as exc:
                        termination_error = exc
                        if failure is None:
                            failure, code = exc, proc.poll()
                            diagnostics = failure_diagnostics(root)
                    if audible_test:
                        cleanup = audible_cleanup(pulse_env, route, proc.pid, trace, termination_error)
                        if cleanup["errors"] and failure is None:
                            failure = ValueError("Audible qualification cleanup/readback failed")
                            code = proc.poll()
                            diagnostics = failure_diagnostics(root)
                        if failure is not None:
                            diagnostics["expected_audio_route"] = route
                            diagnostics["private_audio_stream_trace"] = trace.evidence()
                            diagnostics["audio_cleanup"] = cleanup
                if prompts is not None:
                    # Announce results only after Cori/daemon cleanup. No further
                    # prompt on operator abort or a failed/unverified prompt route.
                    try:
                        if failure is None:
                            prompts.speak("Machine checks passed. Listening assessment still required.", "machine-pass")
                        elif (not isinstance(failure, KeyboardInterrupt) and not prompts.failed
                              and prompts.total and not cleanup["errors"]
                              and str(failure) not in ("P29 manual input closed before sample",
                                                       "P30 manual input closed before sample")):
                            prompts.speak("Machine checks failed. Test stopped.", "machine-fail")
                    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError, KeyboardInterrupt) as exc:
                        if failure is None:
                            failure, code = exc, proc.poll()
                            diagnostics = failure_diagnostics(root)
                            diagnostics["audio_cleanup"] = cleanup
                        else:
                            diagnostics["independent_instruction_announcement_failed"] = True
                    if failure is not None:
                        diagnostics["independent_instructions"] = prompts.evidence()
                if failure is not None:
                    raise DISPATCHER.QualificationError(str(failure) or type(failure).__name__, code, diagnostics)
            if punctuation_mode:
                result = {"passed": True, "modules": modules, "voices": voices, "model_verified": True,
                          "scope": "private_alsa_null_english_symbol_preprocessing",
                          "speech_requested": True, "audio_target": "private_alsa_null",
                          "dispatcher_version": dispatcher_version, "dictionary": dictionary,
                          "speech": speech, "pcm": evidence,
                          "punctuation_level_control_tested": punctuation_manual != "character",
                          "explicit_dot_character_tested": punctuation_manual != "text",
                          "full_p30_sequence_tested": punctuation_manual is None,
                          "dictionary_load_verified": True, "module_punctuation_expansion": False,
                          "actual_orca_tested": False, "audible_playback_tested": False,
                          "audible_interruption_tested": False, "activation_authorized": False}
                if audible_test:
                    result.update(scope=f"private_explicit_pulse_english_symbol_manual_{punctuation_manual}",
                                  audio_target="explicit_user_pulse_sink",
                                  manual_scenario=punctuation_manual, operator_enter_required=True,
                                  independent_instructions=prompts.evidence(),
                                  audio_route=route, private_playback_stream_verified=True,
                                  audio_route_unchanged_at_readback=True, private_playback_stream_removed=True,
                                  private_audio_stream_trace=trace.evidence(), audio_cleanup=cleanup,
                                  operator_audibility_confirmation_required=True)
                return result
            if text_mode:
                result = {"passed": True, "modules": modules, "voices": voices, "model_verified": True,
                          "scope": ("private_explicit_pulse_plain_text" if audible_test else "private_alsa_null_plain_text"),
                          "speech_requested": True, "dispatcher_version": dispatcher_version,
                          "audio_target": "explicit_user_pulse_sink" if audible_test else "private_alsa_null",
                          "speech": speech, "pcm": evidence, "plain_text_adapter_tested": True,
                          "punctuation_level_control_tested": False, "general_ssml_tested": False,
                          "actual_orca_tested": False, "controlled_gate": False,
                          "protocol_interruption_tested": True, "speech_rate_protocol_tested": True,
                          "speech_volume_protocol_tested": True, "native_inference_preemption_tested": False,
                          "audible_playback_tested": False, "audible_interruption_tested": False,
                          "activation_authorized": False}
                if plain_text_manual is not None:
                    result.update(scope=f"private_explicit_pulse_plain_text_manual_{plain_text_manual}",
                                  manual_scenario=plain_text_manual, operator_enter_required=True,
                                  protocol_interruption_tested=plain_text_manual == "recovery",
                                  speech_rate_protocol_tested=False,
                                  speech_volume_protocol_tested=plain_text_manual == "recovery",
                                  full_p29_sequence_tested=False,
                                  independent_instructions=prompts.evidence())
                if audible_test:
                    result.update(audio_route=route, private_playback_stream_verified=True,
                                  audio_route_unchanged_at_readback=True, private_playback_stream_removed=True,
                                  private_audio_stream_trace=trace.evidence(), audio_cleanup=cleanup,
                                  operator_audibility_confirmation_required=True)
                return result
            if echo_mode:
                result = {"passed": True, "modules": modules, "voices": voices,
                          "model_verified": True,
                          "scope": ("private_explicit_pulse_character_key_echo" if audible_test
                                    else "private_alsa_null_character_key_echo"),
                          "speech_requested": True,
                          "audio_target": "explicit_user_pulse_sink" if audible_test else "private_alsa_null",
                          "dispatcher_version": dispatcher_version, "speech": speech, "pcm": evidence,
                          "character_protocol_tested": True, "key_protocol_tested": True,
                          "fixed_english_echo_vocabulary_only": True, "echo_interruption_tested": False,
                          "actual_orca_keyboard_echo_tested": False,
                          "audible_playback_tested": False, "audible_interruption_tested": False,
                          "activation_authorized": False}
                if echo_interruption:
                    audio_scope = "private_explicit_pulse" if audible_test else "private_alsa_null"
                    result.update(scope=f"{audio_scope}_controlled_echo_interruption",
                                  echo_interruption_tested=True, controlled_gate=True,
                                  protocol_interruption_tested=True, native_inference_preemption_tested=False,
                                  ungated_echo_interruption_tested=False, automatic_priority_replacement_tested=False)
                elif comparison_mode:
                    audio_scope = "private_explicit_pulse" if audible_test else "private_alsa_null"
                    subject = "letter_a" if standalone_comparison else "shift"
                    result.update(scope=f"{audio_scope}_{subject}_pronunciation_comparison",
                                  pronunciation_comparison_only=True,
                                  comparison_changes_mapping=False, operator_choice_required=True)
                if audible_test:
                    result.update(audio_route=route, private_playback_stream_verified=True,
                                  audio_route_unchanged_at_readback=True, private_playback_stream_removed=True,
                                  private_audio_stream_trace=trace.evidence(), audio_cleanup=cleanup,
                                  operator_audibility_confirmation_required=True)
                return result
            if combined_mode:
                result = {"passed": True, "modules": modules, "voices": voices,
                          "model_verified": True,
                          "scope": ("private_explicit_pulse_combined_interruption" if audible_test
                                    else "private_alsa_null_combined_interruption"),
                          "speech_requested": True,
                          "audio_target": "explicit_user_pulse_sink" if audible_test else "private_alsa_null",
                          "dispatcher_version": dispatcher_version, "speech": speech, "pcm": evidence,
                          "controlled_gate": False, "protocol_interruption_tested": True,
                          "speech_rate_protocol_tested": True, "speech_volume_protocol_tested": True,
                          "rate_specific_interruption_tested": True,
                          "volume_specific_interruption_tested": True,
                          "combined_rate_volume_interruption_tested": True,
                          "rate_mapping": "2**(-rate/100)", "volume_mapping": "(volume+100)/200",
                          "native_inference_preemption_tested": False,
                          "audible_playback_tested": False, "audible_interruption_tested": False,
                          "activation_authorized": False}
                if audible_test:
                    result.update(audio_route=route, private_playback_stream_verified=True,
                                  audio_route_unchanged_at_readback=True, private_playback_stream_removed=True,
                                  private_audio_stream_trace=trace.evidence(), audio_cleanup=cleanup,
                                  operator_audibility_confirmation_required=True)
                return result
            if volume_mode:
                result = {"passed": True, "modules": modules, "voices": voices,
                          "model_verified": True,
                          "scope": ("private_explicit_pulse_speech_volume" if audible_test
                                    else "private_alsa_null_speech_volume"),
                          "speech_requested": True,
                          "audio_target": "explicit_user_pulse_sink" if audible_test else "private_alsa_null",
                          "dispatcher_version": dispatcher_version, "speech": speech, "pcm": evidence,
                          "speech_volume_protocol_tested": True,
                          "volume_mapping": "(volume+100)/200",
                          "audible_playback_tested": False, "audible_interruption_tested": False,
                          "volume_specific_interruption_tested": False, "activation_authorized": False}
                if audible_test:
                    result.update(audio_route=route, private_playback_stream_verified=True,
                                  audio_route_unchanged_at_readback=True, private_playback_stream_removed=True,
                                  private_audio_stream_trace=trace.evidence(), audio_cleanup=cleanup,
                                  operator_audibility_confirmation_required=True)
                return result
            if audible_test:
                return {"passed": True, "modules": modules, "voices": voices,
                        "model_verified": True, "scope": ("private_explicit_pulse_rate_interruption"
                                                          if rate_async else "private_explicit_pulse_playback_protocol"),
                        "speech_requested": True, "audio_target": "explicit_user_pulse_sink",
                        "audio_route": route, "dispatcher_version": dispatcher_version,
                        "speech": speech, "pcm": evidence, "controlled_gate": False,
                        "protocol_interruption_tested": True, "private_playback_stream_verified": True,
                        "audio_route_unchanged_at_readback": True,
                        "private_playback_stream_removed": True,
                        "private_audio_stream_trace": trace.evidence(), "audio_cleanup": cleanup,
                        "operator_audibility_confirmation_required": True,
                        "native_inference_preemption_tested": False, "audible_playback_tested": False,
                        "audible_interruption_tested": False, "activation_authorized": False,
                        **({"speech_rate_protocol_tested": True, "rate_specific_interruption_tested": True,
                            "rate_mapping": "2**(-rate/100)"} if rate_async else {})}
            if rate_async:
                return {"passed": True, "modules": modules, "voices": voices,
                        "model_verified": True, "scope": "private_alsa_null_rate_interruption",
                        "speech_requested": True, "audio_target": "private_alsa_null",
                        "dispatcher_version": dispatcher_version, "speech": speech, "pcm": evidence,
                        "controlled_gate": False, "protocol_interruption_tested": True,
                        "speech_rate_protocol_tested": True, "rate_specific_interruption_tested": True,
                        "rate_mapping": "2**(-rate/100)", "native_inference_preemption_tested": False,
                        "audible_playback_tested": False, "audible_interruption_tested": False,
                        "activation_authorized": False}
            if rate_test:
                return {"passed": True, "modules": modules, "voices": voices,
                        "model_verified": True, "scope": "private_alsa_null_speech_rate",
                        "speech_requested": True, "audio_target": "private_alsa_null",
                        "dispatcher_version": dispatcher_version, "speech": speech, "pcm": evidence,
                        "speech_rate_protocol_tested": True, "rate_mapping": "2**(-rate/100)",
                        "audible_playback_tested": False, "audible_interruption_tested": False,
                        "rate_specific_interruption_tested": False,
                        "activation_authorized": False}
            if async_interruption_test:
                return {"passed": True, "modules": modules, "voices": voices,
                        "model_verified": True, "scope": "private_ungated_cooperative_cancellation",
                        "speech_requested": True, "audio_target": "private_alsa_null",
                        "dispatcher_version": dispatcher_version, "speech": speech, "pcm": evidence,
                        "controlled_gate": False, "protocol_interruption_tested": True,
                        "native_inference_preemption_tested": False, "audible_playback_tested": False,
                        "audible_interruption_tested": False, "activation_authorized": False}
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


def audible_repeat(candidate, sink):
    """Explicit three independent private daemon/model lifetimes; never retry."""
    runs = []
    expected_route = None
    batch_error = None
    for number in range(1, P22_RUNS + 1):
        if number != 1:
            try:
                time.sleep(P22_BETWEEN_RUN_SECONDS)
            except (KeyboardInterrupt, OSError) as exc:
                batch_error = str(exc) or type(exc).__name__
                break
        try:
            result = qualify(candidate, audio_sink=sink, expected_audio_route=expected_route)
            if (result.get("passed") is not True
                    or result.get("scope") != "private_explicit_pulse_playback_protocol"
                    or result.get("model_verified") is not True
                    or result.get("private_playback_stream_verified") is not True
                    or result.get("private_playback_stream_removed") is not True
                    or result.get("audio_route_unchanged_at_readback") is not True
                    or result.get("protocol_interruption_tested") is not True
                    or result.get("controlled_gate") is not False
                    or result.get("activation_authorized") is not False
                    or not isinstance(result.get("audio_route"), dict)
                    or result.get("pcm", {}).get("model_loads") != 1
                    or result.get("pcm", {}).get("module_requests") != 3
                    or [r.get("outcome") for r in result.get("speech", {}).get("requests", [])]
                    != ["completed", "cancelled", "completed"]):
                raise ValueError("Incomplete audible qualification result")
            if expected_route is not None and result["audio_route"] != expected_route:
                raise ValueError("Audio route changed between completed audible qualification runs")
            expected_route = result["audio_route"]
            runs.append({"run": number, **result})
        except DISPATCHER.QualificationError as exc:
            runs.append({"run": number, "passed": False, "error": str(exc),
                         "dispatcher_exit_code": exc.exit_code, "diagnostics": exc.diagnostics})
            break
        except (OSError, ValueError, RuntimeError, subprocess.SubprocessError,
                INFERENCE.InferenceError, KeyboardInterrupt) as exc:
            runs.append({"run": number, "passed": False, "error": str(exc) or type(exc).__name__})
            break
    successful = sum(run["passed"] is True for run in runs)
    output = {"passed": successful == P22_RUNS and batch_error is None,
              "scope": "private_explicit_pulse_repeatability", "planned_runs": P22_RUNS,
              "attempted_runs": len(runs), "successful_runs": successful, "runs": runs,
              "between_run_quiet_seconds": P22_BETWEEN_RUN_SECONDS, "stop_on_first_failure": True,
              "operator_audibility_confirmation_required": True, "audible_playback_tested": False,
              "audible_interruption_tested": False, "native_inference_preemption_tested": False,
              "activation_authorized": False}
    if batch_error is not None:
        output["error"] = batch_error
    return output


if __name__ == "__main__":
    import signal
    signal.signal(signal.SIGTERM, DISPATCHER.on_term)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("candidate", type=Path)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--punctuation-test", action="store_true",
                      help="P30: four English punctuation levels and explicit dot via ALSA null")
    mode.add_argument("--punctuation-manual-text", metavar="VERIFIED_SINK",
                      help="P30: local Enter-controlled punctuation text levels and reset")
    mode.add_argument("--punctuation-manual-character", metavar="VERIFIED_SINK",
                      help="P30: local Enter-controlled explicit dot at all four levels")
    mode.add_argument("--plain-text-test", action="store_true",
                      help="P29: private bounded plaintext adapter via ALSA null")
    mode.add_argument("--plain-text-audible-test", metavar="VERIFIED_SINK",
                      help="P29: local audible plaintext adapter on exact default sink")
    mode.add_argument("--plain-text-manual-pronunciation", metavar="VERIFIED_SINK",
                      help="P29: local Enter-controlled pronunciation comparison")
    mode.add_argument("--plain-text-manual-recovery", metavar="VERIFIED_SINK",
                      help="P29: local Enter-controlled cancellation, mute and recovery")
    mode.add_argument("--pcm-test", action="store_true")
    mode.add_argument("--interruption-test", action="store_true")
    mode.add_argument("--async-interruption-test", action="store_true")
    mode.add_argument("--rate-test", action="store_true",
                      help="P23: isolated fixed speech rate and reset via ALSA null")
    mode.add_argument("--rate-interruption-test", action="store_true",
                      help="P24: isolated rate changes, cancellation and recovery via ALSA null")
    mode.add_argument("--rate-audible-test", metavar="VERIFIED_SINK",
                      help="P24: explicit audible rate changes and cancellation on exact default sink")
    mode.add_argument("--volume-test", action="store_true",
                      help="P25: isolated native speech gain, mute and reset via ALSA null")
    mode.add_argument("--volume-audible-test", metavar="VERIFIED_SINK",
                      help="P25: explicit audible volume comparison on exact default sink")
    mode.add_argument("--combined-interruption-test", action="store_true",
                      help="P26: combined rate/gain, interruption, recovery and mute via ALSA null")
    mode.add_argument("--combined-audible-test", metavar="VERIFIED_SINK",
                      help="P26: explicit audible combined controls on exact default sink")
    mode.add_argument("--echo-interruption-test", action="store_true",
                      help="P28: controlled first-frame CHAR/KEY cancellation via ALSA null")
    mode.add_argument("--echo-interruption-audible-test", metavar="VERIFIED_SINK",
                      help="P28: explicit local controlled echo cancellation on exact default sink")
    mode.add_argument("--echo-test", action="store_true",
                      help="P27: isolated fixed character/key echo via ALSA null")
    mode.add_argument("--echo-audible-test", metavar="VERIFIED_SINK",
                      help="P27: explicit audible fixed character/key echo on exact default sink")
    mode.add_argument("--shift-pronunciation-test", action="store_true",
                      help="P27 comparison: fixed repeated Shift A candidates via ALSA null")
    mode.add_argument("--shift-pronunciation-audible-test", metavar="VERIFIED_SINK",
                      help="P27 comparison: explicit local listening for Shift A candidates")
    mode.add_argument("--letter-a-pronunciation-test", action="store_true",
                      help="P27 comparison: fixed repeated standalone A candidates via ALSA null")
    mode.add_argument("--letter-a-pronunciation-audible-test", metavar="VERIFIED_SINK",
                      help="P27 comparison: explicit local listening for standalone A candidates")
    mode.add_argument("--audible-test", metavar="VERIFIED_SINK",
                      help="explicit audible playback on the previously discovered exact default sink")
    mode.add_argument("--audible-repeat-test", metavar="VERIFIED_SINK",
                      help="P22: three separate audible runs on the exact default sink; stop on first failure")
    args = parser.parse_args()
    try:
        if args.audible_repeat_test is not None:
            result = audible_repeat(args.candidate, args.audible_repeat_test)
            print(json.dumps(result, indent=2))
            if not result["passed"]:
                sys.exit(1)
        else:
            print(json.dumps(qualify(args.candidate, args.pcm_test, args.interruption_test,
                                     args.async_interruption_test, args.audible_test,
                                     rate_test=args.rate_test, rate_interruption_test=args.rate_interruption_test,
                                     rate_audio_sink=args.rate_audible_test, volume_test=args.volume_test,
                                     volume_audio_sink=args.volume_audible_test,
                                     combined_test=args.combined_interruption_test,
                                     combined_audio_sink=args.combined_audible_test, echo_test=args.echo_test,
                                     echo_audio_sink=args.echo_audible_test,
                                     echo_compare_test=args.shift_pronunciation_test,
                                     echo_compare_audio_sink=args.shift_pronunciation_audible_test,
                                     standalone_compare_test=args.letter_a_pronunciation_test,
                                     standalone_compare_audio_sink=args.letter_a_pronunciation_audible_test,
                                     echo_interrupt_test=args.echo_interruption_test,
                                     echo_interrupt_audio_sink=args.echo_interruption_audible_test,
                                     punctuation_test=args.punctuation_test,
                                     punctuation_audio_sink=next((sink for sink in (
                                         args.punctuation_manual_text, args.punctuation_manual_character)
                                         if sink is not None), None),
                                     punctuation_manual=("text" if args.punctuation_manual_text is not None
                                                         else "character" if args.punctuation_manual_character is not None
                                                         else None),
                                     plain_text_test=args.plain_text_test,
                                     plain_text_audio_sink=next((sink for sink in (
                                         args.plain_text_audible_test, args.plain_text_manual_pronunciation,
                                         args.plain_text_manual_recovery) if sink is not None), None),
                                     plain_text_manual=("pronunciation" if args.plain_text_manual_pronunciation is not None
                                                        else "recovery" if args.plain_text_manual_recovery is not None
                                                        else None)), indent=2))
    except DISPATCHER.QualificationError as exc:
        print(json.dumps({"passed": False, "error": str(exc), "dispatcher_exit_code": exc.exit_code,
                          "diagnostics": exc.diagnostics, "activation_authorized": False}))
        sys.exit(1)
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError,
            INFERENCE.InferenceError, KeyboardInterrupt) as exc:
        print(json.dumps({"passed": False, "error": str(exc) or type(exc).__name__,
                          "activation_authorized": False}))
        sys.exit(1)
