#!/usr/bin/python3 -I
"""Private Speech Dispatcher 0.12.1 plain-text adapter candidate.

Caller supplies an already verified model and engine. No installation, daemon
configuration, acquisition, arbitrary SSML, or default selection. Only the
explicit synthetic qualification configuration emits text digests/PCM metrics.
"""
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import re
import struct
import sys
import threading
import time
import unicodedata

VOICE = "en_GB-cori-medium"
MAX_TEXT = 4096
MAX_WIRE_BYTES = 65536
MAX_WIRE_LINES = 512
MAX_FRAME_BYTES = 10000
TOKENS = re.compile(r'&(?:amp|lt|gt);|<mark name="__spd_(0|[1-9][0-9]*)"/>|[^<>&]+')
ENTITIES = {"&amp;": "&", "&lt;": "<", "&gt;": ">"}
FIXED_SETTINGS = {"language": "en-gb", "punctuation_mode": "none", "spelling_mode": "off",
                  "cap_let_recogn": "none", "pitch": "0", "pitch_range": "0",
                  "voice": "female1", "synthesis_voice": "NULL"}


class ProtocolError(ValueError):
    """Framing cannot safely be resumed; terminate the private module."""


class TextRefused(ValueError):
    """Complete bounded block received; refuse without emitting speech."""


def read_line(stream, limit=4096):
    raw = stream.readline(limit + 1)
    if not raw:
        raise EOFError
    if len(raw) > limit or not raw.endswith(b"\n"):
        raise ProtocolError("incomplete or oversized line")
    try:
        return raw.removesuffix(b"\n").removesuffix(b"\r").decode("utf-8", errors="strict")
    except UnicodeDecodeError:
        raise ProtocolError("invalid UTF-8") from None


def parameters(stream):
    values = {}
    for _ in range(32):
        try:
            line = read_line(stream)
        except EOFError:
            raise ProtocolError("incomplete settings block") from None
        if line == ".":
            return values
        key, sep, value = line.partition("=")
        if not sep or not key or not value or key in values:
            raise ProtocolError("invalid settings framing")
        values[key] = value
    raise ProtocolError("settings limit")


def read_message(stream):
    """Bound framing independently of decoded synthesis length."""
    lines = []
    size = 0
    for _ in range(MAX_WIRE_LINES + 1):
        try:
            line = read_line(stream, MAX_WIRE_BYTES)
        except EOFError:
            raise ProtocolError("incomplete message block") from None
        if line == ".":
            if len(lines) > MAX_WIRE_LINES:
                raise ProtocolError("message line limit")
            return "\n".join(lines)
        if line.startswith(".."):
            line = line[1:]
        elif line.startswith("."):
            raise ProtocolError("unstuffed leading dot")
        size += len(line.encode("utf-8")) + 1
        if size > MAX_WIRE_BYTES:
            raise ProtocolError("message wire limit")
        lines.append(line)
    raise ProtocolError("message line limit")


def text_from_envelope(payload):
    """Only the exact text-mode envelope and generated sentence marks.

    Do not use a generic XML/SSML interpreter. Decode the three escapes used
    by 0.12.1 exactly once. Preserve literal punctuation and LF/tab whitespace.
    Sentence marks are transport metadata; PAUSE/resume is not qualified.
    """
    if not payload.startswith("<speak>") or not payload.endswith("</speak>"):
        raise TextRefused("missing text-mode envelope")
    inner = payload[7:-8]
    offset = mark = length = 0
    pieces = []
    while offset < len(inner):
        match = TOKENS.match(inner, offset)
        if not match:
            raise TextRefused("unsupported text-mode syntax")
        token = match[0]
        offset = match.end()
        if match[1] is not None:
            # The server inserts an ordered mark after a sentence delimiter
            # followed by whitespace, escaped '<', or escaped '&'.
            if (match[1] != str(mark) or not pieces or pieces[-1][-1] not in ".?!"
                    or offset == len(inner)
                    or not (inner[offset].isspace() or inner.startswith(("&lt;", "&amp;"), offset))):
                raise TextRefused("unexpected sentence mark")
            mark += 1
            continue
        piece = ENTITIES.get(token, token)
        length += len(piece)
        if length > MAX_TEXT or any(unicodedata.category(c) in ("Cc", "Cs")
                                   and c not in "\n\t" for c in piece):
            raise TextRefused("decoded text limit or control character")
        pieces.append(piece)
    text = "".join(pieces)
    if not text.strip():
        raise TextRefused("empty text")
    return text


def settings_pair(values):
    if set(values) != set(FIXED_SETTINGS) | {"rate", "volume"}:
        raise TextRefused("unsupported or missing settings")
    for key, expected in FIXED_SETTINGS.items():
        if values[key] != expected:
            # Explicit selection of the same sole verified voice is allowed.
            if key != "synthesis_voice" or values[key] != VOICE:
                raise TextRefused("unsupported settings")
    result = []
    for key in ("rate", "volume"):
        raw = values[key]
        if not re.fullmatch(r"-?[0-9]{1,3}", raw):
            raise TextRefused("malformed setting")
        n = int(raw)
        if str(n) != raw or not -100 <= n <= 100:
            raise TextRefused("out of range setting")
        result.append(n)
    return tuple(result)


def reply(*lines):
    sys.stdout.write("\n".join(lines) + "\n")
    sys.stdout.flush()


def emit_pcm(piece):
    if not 0 < len(piece) <= MAX_FRAME_BYTES or len(piece) % 2:
        raise ProtocolError("invalid PCM piece")
    escaped = piece.replace(b"\x7d", b"\x7d\x5d").replace(b"\n", b"\x7d\x2a")
    header = ("705-bits=16\n705-num_channels=1\n705-sample_rate=22050\n"
              f"705-num_samples={len(piece)//2}\n705-big_endian=0\n705-AUDIO").encode("ascii")
    sys.stdout.buffer.write(header + b"\x00" + escaped + b"\n705 AUDIO\n")
    sys.stdout.buffer.flush()


def pcm_stats(piece):
    peak = energy = 0
    for (sample,) in struct.iter_unpack("<h", piece):
        peak = max(peak, abs(sample))
        energy += sample * sample
    return peak, energy


class TextWorker:
    """One warm model, independent reader/STOP and PCM writer; no gate."""

    def __init__(self, engine, emit, evidence=False, fatal=os._exit):
        self.engine, self.emit, self.evidence, self.fatal = engine, emit, evidence, fatal
        self.lock = threading.Lock()
        self.active = self.worker = None
        self.number = 0
        self.log("P29_MODEL_LOADED")

    def log(self, message):
        if self.evidence:
            print(message, file=sys.stderr, flush=True)

    def idle(self):
        with self.lock:
            return self.active is None

    def start(self, text, settings):
        with self.lock:
            if self.active is not None:
                raise ProtocolError("worker already active")
            self.number += 1
            self.active = threading.Event()
            self.stop_ns = None
            reply("200 OK SPEAKING", "701 BEGIN")
            self.worker = threading.Thread(target=self.run, args=(self.number, text, settings, self.active),
                                           daemon=True)
            self.worker.start()

    def stop(self):
        with self.lock:
            if self.active is not None and not self.active.is_set():
                self.stop_ns = time.monotonic_ns()
                self.active.set()
                self.log(f"P29_STOP {self.number}")

    def drain(self):
        self.stop()
        if self.worker is not None:
            self.worker.join(5)
            if self.worker.is_alive():
                raise ProtocolError("worker did not drain")

    def run(self, number, text, settings, cancel):
        rate, volume = settings
        multiplier, gain = 2.0 ** (-rate / 100.0), (volume + 100) / 200.0
        total = frames = 0
        entered = False

        def cancelled():
            nonlocal entered
            if not entered:
                entered = True
                self.log(f"P29_ENTER {number}")
            return cancel.is_set()

        def consume(pcm):
            nonlocal total, frames
            for offset in range(0, len(pcm), MAX_FRAME_BYTES):
                piece = pcm[offset:offset + MAX_FRAME_BYTES]
                if self.evidence:
                    peak, energy = pcm_stats(piece)
                with self.lock:
                    if cancel.is_set():
                        return
                    if self.evidence:
                        self.log(f"P29_FRAME {number} {len(piece)} {peak} {energy}")
                # Claim precedes STOP; only one already claimed frame can be in flight.
                self.emit(piece)
                total += len(piece)
                frames += 1

        try:
            if self.evidence:
                data = text.encode("utf-8")
                self.log(f"P29_START {number} {rate} {volume} {len(data)} {hashlib.sha256(data).hexdigest()}")
            result = self.engine.synthesize(text, consume, cancelled,
                                            length_scale_multiplier=multiplier, volume_gain=gain)
            with self.lock:
                stopped = cancel.is_set()
                outcome = "cancelled" if stopped else "completed"
                if (result["outcome"] not in (("completed", "cancelled") if stopped else ("completed",))
                        or result["pcm_bytes"] < total
                        or (not stopped and (total <= 0 or result["pcm_bytes"] != total))):
                    raise ProtocolError("synthesis outcome or coverage mismatch")
                latency = time.monotonic_ns() - self.stop_ns if stopped else "-"
                self.log(f"P29_RESULT {number} {outcome} {total} {frames} "
                         f"{result['pcm_bytes']} {latency} {result['length_scale']} {result['volume_gain']}")
                self.active = None
                reply("703 STOP" if stopped else "702 END")
        except Exception:
            # Never interpolate exception text, request contents or settings.
            print("P29_ERROR synthesis_failed", file=sys.stderr, flush=True)
            self.fatal(1)


def serve(stream, load_voice, engine_factory, emit=emit_pcm, evidence=False, fatal=os._exit):
    if read_line(stream) != "INIT":
        raise ProtocolError("expected INIT")
    voice = load_voice()
    if voice.config.sample_rate != 22050:
        raise ProtocolError("unexpected sample rate")
    worker = TextWorker(engine_factory(voice), emit, evidence=evidence, fatal=fatal)
    reply("299-Verified text candidate model loaded", "299 OK LOADED SUCCESSFULLY")
    server_audio = False
    pending = None
    try:
        while True:
            command = read_line(stream)
            if not worker.idle() and command not in ("STOP", "QUIT"):
                raise ProtocolError("unexpected command while active")
            if command == "AUDIO":
                reply("207 OK RECEIVING AUDIO SETTINGS")
                server_audio = parameters(stream) == {"audio_output_method": "server"}
                reply("203 OK AUDIO INITIALIZED" if server_audio else "300 MODULE ERROR")
            elif command == "LOGLEVEL":
                reply("207 OK RECEIVING LOGLEVEL SETTINGS")
                values = parameters(stream)
                good = set(values) == {"log_level"} and values["log_level"] in tuple("012345")
                reply("203 OK LOGLEVEL SET" if good else "300 MODULE ERROR")
            elif command in ("LIST VOICES", "LIST VOICES en", "LIST VOICES en-GB"):
                reply(f"200-{VOICE}\ten-GB\tnone", "200 OK VOICE LIST SENT")
            elif command.startswith("LIST VOICES "):
                reply("304 CANT LIST VOICES")
            elif command == "SET":
                reply("203 OK RECEIVING SETTINGS")
                candidate = parameters(stream)
                if pending is not None:
                    raise ProtocolError("duplicate per-request settings")
                try:
                    pending = settings_pair(candidate)
                except TextRefused:
                    pending = None
                    reply("300 MODULE ERROR")
                else:
                    reply("203 OK SETTINGS RECEIVED")
            elif command == "SPEAK" and server_audio:
                reply("202 OK RECEIVING MESSAGE")
                block = read_message(stream)
                settings, pending = pending, None
                try:
                    if settings is None:
                        raise TextRefused("missing fresh settings")
                    text = text_from_envelope(block)
                except TextRefused:
                    reply("301 ERROR CANT SPEAK")
                else:
                    worker.start(text, settings)
            elif command == "STOP":
                worker.stop()
            elif command == "QUIT":
                break
            elif command in ("SPEAK", "CHAR", "KEY", "SOUND_ICON"):
                pending = None
                reply("301 ERROR CANT SPEAK")
            else:
                reply("300 ERR UNKNOWN COMMAND")
    finally:
        worker.drain()
    reply("210 OK QUIT")


def main():
    try:
        config = json.loads(Path(sys.argv[1]).read_text())
        if set(config) not in ({"verified_model", "engine"}, {"verified_model", "engine", "qualification_evidence"}):
            raise ProtocolError("invalid config")
        if "qualification_evidence" in config and config["qualification_evidence"] is not True:
            raise ProtocolError("invalid evidence selector")
        model, engine = Path(config["verified_model"]), Path(config["engine"])
        if not model.is_absolute() or model.name != VOICE + ".onnx" or not engine.is_absolute() or engine.name != "piper_engine.py":
            raise ProtocolError("invalid candidate paths")
        from piper import PiperVoice
        spec = importlib.util.spec_from_file_location("piper_engine", engine)
        loaded = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(loaded)
        serve(sys.stdin.buffer, lambda: PiperVoice.load(str(model)), loaded.PersistentPiperEngine,
              evidence=config.get("qualification_evidence", False))
    except EOFError:
        return 0
    except Exception:
        print("P29_ERROR protocol_or_initialization_failed", file=sys.stderr, flush=True)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
