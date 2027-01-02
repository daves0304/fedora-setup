#!/usr/bin/python3 -I
"""Qualification-only module: handshake, fixed PCM and interruption."""
import json
import importlib.util
import os
from pathlib import Path
import re
import select
import struct
import sys
import threading
import time

VOICE = "en_GB-cori-medium"
PCM_TEST_TEXT = "Cori qualification"
P20_LONG_TEXT = ("Cori is reading a longer qualification passage. "
                 "The first sentence checks ordinary speech generation. "
                 "The next sentence continues without waiting for a command. "
                 "The remaining sentences allow interruption during streaming. "
                 "A new request should succeed after cancellation. "
                 "The final sentence ends the test")
MAX_FRAME_BYTES = 10000
P23_RATES = (0, -100, 100, 0)
P24_RATES = (0, -100, 100, -100, 100, 0)
P25_VOLUMES = (100, 0, -50, -100, 100)
P26_SETTINGS = ((0, 100), (-100, 0), (100, -50), (-100, 0),
                (100, 100), (0, -100), (0, 100))
# Fixed qualification vocabulary, not a general character/key-name lexicon.
# Cori qualification-only mapping; not a universal pronunciation profile.
P27_EVENTS = (("CHAR", "a", "A"), ("CHAR", "b", "bee"), ("CHAR", "7", "seven"),
              ("CHAR", "space", "space"), ("CHAR", ".", "full stop"),
              ("CHAR", "é", "ee acute"), ("KEY", "enter", "enter"),
              ("KEY", "backspace", "backspace"), ("KEY", "left", "left arrow"),
              ("KEY", "shift_a", "shift A"), ("SPEAK", PCM_TEST_TEXT, PCM_TEST_TEXT))
# Preserve historical comparison candidates independently of the corrected P27 mapping.
P27_COMPARE_GROUPS = (("reference", "CHAR", "a", "ay"),
                      ("original", "KEY", "shift_a", "shift ay"),
                      ("literal", "KEY", "shift_a", "shift A"),
                      ("explicit_letter", "KEY", "shift_a", "shift, letter A"),
                      ("alpha_context", "KEY", "shift_a", "shift A as in alpha"))
P27_COMPARE_REPEATS = 3
P27_COMPARE_EVENTS = tuple(group[1:] for group in P27_COMPARE_GROUPS
                           for _ in range(P27_COMPARE_REPEATS)) + (P27_EVENTS[-1],)
P27_LETTER_GROUPS = (("literal", "CHAR", "a", "A"),
                     ("explicit_letter", "CHAR", "a", "letter A"),
                     ("alpha_context", "CHAR", "a", "A as in alpha"))
P27_LETTER_EVENTS = tuple(group[1:] for group in P27_LETTER_GROUPS
                         for _ in range(P27_COMPARE_REPEATS)) + (P27_EVENTS[-1],)
# Active KEY left and CHAR dot are deliberately held after a real first frame;
# queued CHAR b / KEY enter must never reach this module.
P28_EVENTS = tuple(P27_EVENTS[i] for i in (0, 8, 2, 4, 9, 10))
P28_GATED = (2, 4)
P28_GATE_FAILURE_SECONDS = 10.0
P23_SET_KEYS = {"rate", "pitch", "pitch_range", "volume", "punctuation_mode",
                "spelling_mode", "cap_let_recogn", "voice", "language", "synthesis_voice"}


def reply(*lines):
    print(*lines, sep="\n", flush=True)


def read_line(stream):
    line = stream.readline(4096)
    if not line:
        raise EOFError
    if not line.endswith("\n"):
        raise ValueError("incomplete or oversized module command")
    return line.rstrip("\n")


def parameters(stream):
    values = {}
    for _ in range(32):
        line = read_line(stream)
        if line == ".":
            return values
        key, sep, value = line.partition("=")
        if not sep or not key or not value or key in values:
            raise ValueError("invalid module parameters")
        values[key] = value
    raise ValueError("too many parameters")


def read_fixed_message(stream, expected=PCM_TEST_TEXT):
    """Consume the whole bounded dot-terminated block before deciding."""
    lines = []
    length = 0
    for _ in range(8):
        line = read_line(stream)
        if line == ".":
            text = "\n".join(lines)
            # Speech Dispatcher 0.12.1 adds a bare <speak> envelope even in text mode.
            # Recognize only that exact envelope; never parse or synthesize arbitrary SSML.
            candidate = text
            if text.startswith("<speak>") and text.endswith("</speak>"):
                candidate = text[len("<speak>"):-len("</speak>")]
            # For the one longer P20 literal, also recognize exactly the
            # sequential sentence-boundary marks inserted by speechd 0.12.1.
            allowed = {expected}
            if expected == P20_LONG_TEXT and candidate != text:
                sentences = expected.split(". ")
                marked = "".join(f'{sentence}.<mark name="__spd_{i}"/> '
                                 for i, sentence in enumerate(sentences[:-1])) + sentences[-1]
                allowed.add(marked)
            if " ".join(candidate.split()) not in allowed:
                print(f"FIXED_TEXT_REFUSED length={len(text)} received={text[:160]!r}",
                      file=sys.stderr, flush=True)
                return False
            return True
        if line.startswith(".."):
            line = line[1:]
        length += len(line)
        if length > 512:
            raise ValueError("qualification message too large")
        lines.append(line)
    raise ValueError("unterminated qualification message")


def audio_frames(pcm):
    """Speech Dispatcher 0.12.1 server audio framing, little-endian mono."""
    if not isinstance(pcm, bytes) or not pcm or len(pcm) % 2:
        raise ValueError("invalid PCM frame")
    for offset in range(0, len(pcm), MAX_FRAME_BYTES):
        piece = pcm[offset:offset + MAX_FRAME_BYTES]
        escaped = piece.replace(b"\x7d", b"\x7d\x5d").replace(b"\n", b"\x7d\x2a")
        header = ("705-bits=16\n705-num_channels=1\n705-sample_rate=22050\n"
                  f"705-num_samples={len(piece) // 2}\n705-big_endian=0\n705-AUDIO").encode("ascii")
        yield header + b"\x00" + escaped + b"\n705 AUDIO\n"


def emit_pcm(pcm):
    for frame in audio_frames(pcm):
        sys.stdout.buffer.write(frame)
        sys.stdout.buffer.flush()


def wait_for_stop(stream):
    # The client issues CANCEL SELF only after the first frame is observed.
    # STOP is asynchronous in 0.12.1; the terminal 703 event is the reply.
    if not select.select([stream], [], [], 10)[0]:
        raise ValueError("P19 controlled STOP gate timed out")
    if read_line(stream) != "STOP":
        raise ValueError("P19 expected STOP at controlled gate")


def p19_speak(engine, emit, stream, number, wait_stop):
    """Stop the second fixed request after exactly one real PCM frame."""
    if number not in (1, 2, 3):
        raise ValueError("unexpected extra P19 synthesis request")
    stopped = False
    total = frames = 0
    print(f"P19_START {number}", file=sys.stderr, flush=True)

    def consume(pcm):
        nonlocal stopped, total, frames
        if stopped:
            raise ValueError("PCM delivered after STOP")
        if number == 2 and len(pcm) <= MAX_FRAME_BYTES:
            raise ValueError("P19 requires withheld PCM beyond first frame")
        for offset in range(0, len(pcm), MAX_FRAME_BYTES):
            piece = pcm[offset:offset + MAX_FRAME_BYTES]
            emit(piece)
            total += len(piece)
            frames += 1
            if number == 2:
                print("P19_READY 2", file=sys.stderr, flush=True)
                wait_stop(stream)
                stopped = True
                print("P19_STOP 2", file=sys.stderr, flush=True)
                return

    result = engine.synthesize(PCM_TEST_TEXT, consume, lambda: stopped)
    expected = "cancelled" if number == 2 else "completed"
    if (result["outcome"] != expected or total <= 0 or frames <= 0
            or (number == 2 and (not stopped or frames != 1 or result["pcm_bytes"] <= total))
            or (number != 2 and (stopped or result["pcm_bytes"] != total))):
        raise ValueError("P19 unexpected synthesis outcome or byte coverage")
    print(f"P19_RESULT {number} {expected} {total} {frames}", file=sys.stderr, flush=True)
    reply("703 STOP" if stopped else "702 END")


def p23_rate(settings):
    # Only the rate field is interpreted; the remaining known 0.12.1
    # module fields are not qualified or applied by this experiment.
    raw = settings.get("rate")
    if (set(settings) - P23_SET_KEYS or not isinstance(raw, str)
            or not re.fullmatch(r"-?[0-9]{1,3}", raw)):
        raise ValueError("P23 missing or malformed rate setting")
    rate = int(raw)
    if str(rate) != raw or not -100 <= rate <= 100:
        raise ValueError("P23 invalid rate setting")
    return rate


def p23_speak(engine, emit, number, rate):
    """Fixed-text, synchronous rate qualification, never a live module."""
    # Local, monotonic mapping: double/halve the default length scale
    # at the slow/fast endpoint, not a promise of exact speech duration.
    multiplier = 2.0 ** (-rate / 100.0)
    total = frames = 0
    print(f"P23_START {number} {rate} {multiplier}", file=sys.stderr, flush=True)

    def consume(pcm):
        nonlocal total, frames
        for offset in range(0, len(pcm), MAX_FRAME_BYTES):
            piece = pcm[offset:offset + MAX_FRAME_BYTES]
            emit(piece)
            total += len(piece)
            frames += 1
            print(f"P23_FRAME {number} {len(piece)}", file=sys.stderr, flush=True)

    result = engine.synthesize(PCM_TEST_TEXT, consume, lambda: False,
                               length_scale_multiplier=multiplier)
    if result["outcome"] != "completed" or not frames or total != result["pcm_bytes"]:
        raise ValueError("P23 incomplete synthesis or PCM coverage")
    print(f"P23_RESULT {number} {total} {frames} {result['length_scale']}",
          file=sys.stderr, flush=True)
    reply("702 END")


def volume_value(settings):
    raw = settings.get("volume")
    if (set(settings) - P23_SET_KEYS
            or not isinstance(raw, str) or not re.fullmatch(r"-?[0-9]{1,3}", raw)):
        raise ValueError("missing or malformed volume setting")
    volume = int(raw)
    if str(volume) != raw or not -100 <= volume <= 100:
        raise ValueError("invalid volume setting")
    return volume


def p25_volume(settings):
    if settings.get("rate") != "0":
        raise ValueError("P25 nondefault or missing rate")
    return volume_value(settings)


def p26_settings(settings):
    return p23_rate(settings), volume_value(settings)


def pcm_stats(piece):
    if not piece or len(piece) % 2:
        raise ValueError("invalid PCM frame")
    peak = energy = 0
    for (sample,) in struct.iter_unpack("<h", piece):
        peak = max(peak, abs(sample))
        energy += sample * sample
    return peak, energy


def p25_speak(engine, emit, number, volume):
    """Measure the actual native, little-endian PCM sent to the daemon."""
    gain = (volume + 100) / 200.0
    total = frames = 0
    print(f"P25_START {number} {volume} {gain}", file=sys.stderr, flush=True)

    def consume(pcm):
        nonlocal total, frames
        for offset in range(0, len(pcm), MAX_FRAME_BYTES):
            piece = pcm[offset:offset + MAX_FRAME_BYTES]
            peak, energy = pcm_stats(piece)
            emit(piece)
            total += len(piece)
            frames += 1
            print(f"P25_FRAME {number} {len(piece)} {peak} {energy}",
                  file=sys.stderr, flush=True)

    result = engine.synthesize(PCM_TEST_TEXT, consume, lambda: False, volume_gain=gain)
    if (result["outcome"] != "completed" or not frames or total != result["pcm_bytes"]
            or result["volume_gain"] != gain):
        raise ValueError("P25 incomplete synthesis, gain or PCM coverage")
    print(f"P25_RESULT {number} {total} {frames} {result['volume_gain']}",
          file=sys.stderr, flush=True)
    reply("702 END")


def p27_defaults(settings):
    # Fix the already-qualified defaults and the reviewed English locale.
    if (p23_rate(settings) != 0 or volume_value(settings) != 100
            or settings.get("language") != "en-gb"):
        raise ValueError("P27 requires default rate/volume and en-GB")


def read_echo_message(stream, expected):
    # Distinct CHAR/KEY module data is exactly one line then the dot
    # terminator. Only a leading dot is stuffed by 0.12.1.
    raw = read_line(stream)
    if raw == ".":
        return False
    if read_line(stream) != ".":
        raise ValueError("P27 unexpected extra echo data")
    if raw.startswith(".."):
        raw = raw[1:]
    return raw == expected


def p27_speak(engine, emit, number, event):
    command, token, text = event
    print(f"P27_START {number} {command} {token!r} {text!r}", file=sys.stderr, flush=True)
    total = frames = 0

    def consume(pcm):
        nonlocal total, frames
        for offset in range(0, len(pcm), MAX_FRAME_BYTES):
            piece = pcm[offset:offset + MAX_FRAME_BYTES]
            peak, energy = pcm_stats(piece)
            emit(piece)
            total += len(piece)
            frames += 1
            print(f"P27_FRAME {number} {len(piece)} {peak} {energy}", file=sys.stderr, flush=True)

    result = engine.synthesize(text, consume, lambda: False)
    if result["outcome"] != "completed" or not frames or total != result["pcm_bytes"]:
        raise ValueError("P27 incomplete synthesis or PCM coverage")
    print(f"P27_RESULT {number} {total} {frames} {result['first_chunk_seconds']} "
          f"{result['elapsed_seconds']}", file=sys.stderr, flush=True)
    reply("702 END")


class AsyncQualification:
    """Independent command reader and single PCM writer; P28 alone has an explicit gate."""

    def __init__(self, engine, emit, fatal=os._exit, rate_mode=False, combined_mode=False,
                 echo_interrupt_mode=False):
        self.engine = engine
        self.emit = emit
        self.fatal = fatal
        self.lock = threading.Lock()
        self.active = None
        self.worker = None
        self.number = 0
        if sum((rate_mode, combined_mode, echo_interrupt_mode)) > 1:
            raise ValueError("select one asynchronous qualification mode")
        self.rate_mode = rate_mode
        self.combined_mode = combined_mode
        self.echo_interrupt_mode = echo_interrupt_mode
        self.prefix = "P28" if echo_interrupt_mode else "P20"
        self.log(f"{self.prefix}_MODEL_LOADED")

    @staticmethod
    def log(message):
        print(message, file=sys.stderr, flush=True)

    def expected_event(self):
        if not self.echo_interrupt_mode or self.number >= len(P28_EVENTS):
            raise ValueError("unexpected extra or non-P28 echo request")
        return P28_EVENTS[self.number]

    def expected_text(self):
        if self.echo_interrupt_mode:
            return self.expected_event()[2]
        if self.combined_mode:
            if self.number >= len(P26_SETTINGS):
                raise ValueError("unexpected extra P26 request")
            return P20_LONG_TEXT if self.number == 3 else PCM_TEST_TEXT
        if self.rate_mode:
            if self.number >= len(P24_RATES):
                raise ValueError("unexpected extra P24 request")
            return P20_LONG_TEXT if self.number == 3 else PCM_TEST_TEXT
        if self.number >= 5:
            raise ValueError("unexpected extra P20 request")
        return P20_LONG_TEXT if self.number in (1, 3) else PCM_TEST_TEXT

    def start(self, text, rate=None, volume=None, event=None):
        with self.lock:
            if self.active is not None or text != self.expected_text():
                raise ValueError("unexpected asynchronous synthesis request")
            if (self.echo_interrupt_mode and event != self.expected_event()
                    or not self.echo_interrupt_mode and event is not None):
                raise ValueError("unexpected P28 event identity")
            if self.combined_mode:
                if (type(rate) is not int or type(volume) is not int
                        or (rate, volume) != P26_SETTINGS[self.number]):
                    raise ValueError("P26 missing or unexpected per-request settings")
            elif self.rate_mode:
                if type(rate) is not int or rate != P24_RATES[self.number] or volume is not None:
                    raise ValueError("P24 missing or unexpected per-request rate")
            elif rate is not None or volume is not None:
                raise ValueError("unexpected rate outside P24/P26 or volume outside P26")
            self.number += 1
            number = self.number
            cancel = threading.Event()
            self.active = cancel
            self.stop_ns = None
            reply("200 OK SPEAKING", "701 BEGIN")
            # Capture validated settings in immutable arguments; the command
            # reader never changes settings of an active request.
            self.worker = threading.Thread(target=self.run,
                                           args=(number, text, cancel, rate, volume, event), daemon=True)
            self.worker.start()

    def stop(self):
        # Never acquire a lock held during PCM writes or native synthesis.
        with self.lock:
            if self.active is not None and not self.active.is_set():
                self.stop_ns = time.monotonic_ns()
                self.active.set()
                self.log(f"{self.prefix}_STOP {self.number}")

    def idle(self):
        with self.lock:
            return self.active is None

    def drain(self):
        self.stop()
        if self.worker is not None:
            self.worker.join(5)
            if self.worker.is_alive():
                raise ValueError("P20 worker did not exit")

    def run(self, number, text, cancel, rate=None, volume=None, event=None):
        total = frames = 0
        entered = False
        gated = self.echo_interrupt_mode and number in P28_GATED

        def cancelled():
            nonlocal entered
            if not entered:
                entered = True
                self.log(f"{self.prefix}_ENTER {number}")
            return cancel.is_set()

        def consume(pcm):
            nonlocal total, frames
            if gated and (frames != 0 or len(pcm) <= MAX_FRAME_BYTES):
                raise ValueError("P28 requires withheld real PCM beyond the first frame")
            for offset in range(0, len(pcm), MAX_FRAME_BYTES):
                piece = pcm[offset:offset + MAX_FRAME_BYTES]
                # Calculate optional metrics outside the lock; STOP can still
                # arrive before the frame claim, in which case nothing is sent.
                if self.combined_mode or self.echo_interrupt_mode:
                    peak, energy = pcm_stats(piece)
                # Claim a frame before STOP can be recorded. Release the
                # lock before I/O; at most this one claimed frame is in flight.
                with self.lock:
                    if cancel.is_set():
                        return
                    if self.echo_interrupt_mode:
                        self.log(f"P28_FRAME {number} {len(piece)} {peak} {energy}")
                    else:
                        self.log(f"P20_FRAME {number} {len(piece)}")
                    if self.combined_mode:
                        self.log(f"P26_FRAME {number} {len(piece)} {peak} {energy}")
                self.emit(piece)
                total += len(piece)
                frames += 1
                if gated:
                    # Observe real emitted PCM before the client queues and cancels.
                    # No lock held while waiting; only actual STOP releases the gate.
                    with self.lock:
                        if cancel.is_set():
                            raise ValueError("P28 STOP before first-frame gate")
                        self.log(f"P28_READY {number}")
                    if not cancel.wait(P28_GATE_FAILURE_SECONDS):
                        raise ValueError("P28 first-frame STOP gate expired")
                    return

        try:
            if self.echo_interrupt_mode:
                command, token, mapped = event
                self.log(f"P28_START {number} {command} {token!r} {mapped!r}")
            else:
                self.log(f"P20_START {number}")
            if self.combined_mode:
                multiplier = 2.0 ** (-rate / 100.0)
                gain = (volume + 100) / 200.0
                self.log(f"P26_START {number} {rate} {volume} {multiplier} {gain}")
                result = self.engine.synthesize(text, consume, cancelled,
                                                length_scale_multiplier=multiplier, volume_gain=gain)
            elif self.rate_mode:
                multiplier = 2.0 ** (-rate / 100.0)
                self.log(f"P24_START {number} {rate} {multiplier}")
                result = self.engine.synthesize(text, consume, cancelled,
                                                length_scale_multiplier=multiplier)
            else:
                result = self.engine.synthesize(text, consume, cancelled)
            with self.lock:
                stopped = cancel.is_set()
                outcome = "cancelled" if stopped else "completed"
                if (result["outcome"] != outcome or result["pcm_bytes"] < total
                        or (not stopped and (total <= 0 or result["pcm_bytes"] != total))):
                    raise ValueError("P20 synthesis outcome or coverage mismatch")
                if self.echo_interrupt_mode and (stopped != gated or
                        gated and (frames != 1 or total != MAX_FRAME_BYTES or result["pcm_bytes"] <= total)):
                    raise ValueError("P28 gate or unexpected cancellation outcome")
                latency = str(time.monotonic_ns() - self.stop_ns) if stopped else "-"
                if self.combined_mode:
                    self.log(f"P26_PARAMS {number} {result['length_scale']} {result['volume_gain']}")
                elif self.rate_mode:
                    self.log(f"P24_SCALE {number} {result['length_scale']}")
                self.log(f"{self.prefix}_RESULT {number} {outcome} {total} {frames} "
                         f"{result['pcm_bytes']} {latency}")
                # All synthesis and PCM writes have finished, including iterator
                # cleanup. No new request may acquire state until terminal reply.
                self.active = None
                reply("703 STOP" if stopped else "702 END")
        except Exception as exc:
            self.log(f"{self.prefix}_ERROR {type(exc).__name__}: {str(exc)[:160]}")
            # Private module must fail closed, even with stdin reader blocked.
            self.fatal(1)


def serve(stream, load_voice, engine_factory=None, emit=emit_pcm,
          interruption_test=False, wait_stop=wait_for_stop, async_interruption_test=False,
          rate_test=False, async_rate_test=False, volume_test=False, combined_test=False, echo_test=False,
          echo_compare_test=False, standalone_compare_test=False, echo_interrupt_test=False):
    if read_line(stream) != "INIT":
        raise ValueError("expected INIT")
    # Retain the loaded model through the entire module lifetime.
    voice = load_voice()
    if voice.config.sample_rate != 22050:
        raise ValueError("unexpected model sample rate")
    engine = engine_factory(voice) if engine_factory else None
    modes = (interruption_test, async_interruption_test, rate_test, async_rate_test,
             volume_test, combined_test, echo_test, echo_compare_test, standalone_compare_test, echo_interrupt_test)
    if any(modes) and engine is None:
        raise ValueError("qualification mode requires the persistent engine")
    if sum(modes) > 1:
        raise ValueError("select one qualification mode")
    async_speech = (AsyncQualification(engine, emit, rate_mode=async_rate_test,
                                       combined_mode=combined_test, echo_interrupt_mode=echo_interrupt_test)
                    if async_interruption_test or async_rate_test or combined_test or echo_interrupt_test else None)
    number = 0
    if interruption_test:
        print("P19_MODEL_LOADED", file=sys.stderr, flush=True)
    if rate_test:
        print("P23_MODEL_LOADED", file=sys.stderr, flush=True)
    if volume_test:
        print("P25_MODEL_LOADED", file=sys.stderr, flush=True)
    pending_volume = None
    pending_rate = None
    pending_combined = None
    pending_echo = False
    echo_mode = echo_test or echo_compare_test or standalone_compare_test
    echo_events = (P27_LETTER_EVENTS if standalone_compare_test else
                   P27_COMPARE_EVENTS if echo_compare_test else P27_EVENTS)
    if echo_mode:
        marker = ("P27_LETTER_MODEL_LOADED" if standalone_compare_test else
                  "P27_COMPARE_MODEL_LOADED" if echo_compare_test else "P27_MODEL_LOADED")
        print(marker, file=sys.stderr, flush=True)
    server_audio = False
    reply("299-Verified qualification model loaded", "299 OK LOADED SUCCESSFULLY")
    while True:
        command = read_line(stream)
        if async_speech and not async_speech.idle() and command not in ("STOP", "QUIT"):
            raise ValueError("unexpected P20 command during active synthesis")
        if command == "AUDIO":
            reply("207 OK RECEIVING AUDIO SETTINGS")
            settings = parameters(stream)
            server_audio = settings == {"audio_output_method": "server"}
            if server_audio:
                reply("203 OK AUDIO INITIALIZED")
            else:
                reply("300 MODULE ERROR")
        elif command == "LOGLEVEL":
            reply("207 OK RECEIVING LOGLEVEL SETTINGS")
            settings = parameters(stream)
            if set(settings) == {"log_level"} and settings["log_level"] in "012345" and len(settings["log_level"]) == 1:
                reply("203 OK LOGLEVEL SET")
            else:
                reply("300 MODULE ERROR")
        elif command in ("LIST VOICES", "LIST VOICES en", "LIST VOICES en-GB"):
            reply(f"200-{VOICE}\ten-GB\tnone", "200 OK VOICE LIST SENT")
        elif command.startswith("LIST VOICES "):
            reply("304 CANT LIST VOICES")
        elif command == "SET" and engine is not None:
            reply("203 OK RECEIVING SETTINGS")
            settings = parameters(stream)
            if echo_interrupt_test:
                p27_defaults(settings)
                async_speech.expected_event()  # Refuse SET beyond the fixed sequence.
                if pending_echo:
                    raise ValueError("P28 duplicate per-request settings")
                pending_echo = True
                print(f"P28_SET {async_speech.number + 1} 0 100 en-gb", file=sys.stderr, flush=True)
            elif echo_mode:
                p27_defaults(settings)
                if number >= len(echo_events) or pending_echo:
                    raise ValueError("P27 unexpected or duplicate per-request settings")
                pending_echo = True
                print(f"P27_SET {number + 1} 0 100 en-gb", file=sys.stderr, flush=True)
            elif combined_test:
                pair = p26_settings(settings)
                n = async_speech.number
                if n >= len(P26_SETTINGS) or pending_combined is not None or pair != P26_SETTINGS[n]:
                    raise ValueError("P26 unexpected or duplicate per-request settings")
                pending_combined = pair
                print(f"P26_SET {n + 1} {pair[0]} {pair[1]}", file=sys.stderr, flush=True)
            elif volume_test:
                volume = p25_volume(settings)
                if (number >= len(P25_VOLUMES) or pending_volume is not None
                        or volume != P25_VOLUMES[number]):
                    raise ValueError("P25 unexpected or duplicate per-request volume")
                pending_volume = volume
                print(f"P25_SET {number + 1} {volume}", file=sys.stderr, flush=True)
            elif rate_test or async_rate_test:
                rate = p23_rate(settings)
                sequence = P24_RATES if async_rate_test else P23_RATES
                n = async_speech.number if async_rate_test else number
                if n >= len(sequence) or pending_rate is not None or rate != sequence[n]:
                    raise ValueError(f"{'P24' if async_rate_test else 'P23'} unexpected or duplicate per-request rate")
                pending_rate = rate
                print(f"{'P24' if async_rate_test else 'P23'}_SET {n + 1} {rate}",
                      file=sys.stderr, flush=True)
            else:
                print("QUALIFICATION_SET_ACCEPTED", file=sys.stderr, flush=True)
            reply("203 OK SETTINGS RECEIVED")
        elif echo_interrupt_test and command in ("CHAR", "KEY", "SPEAK") and engine is not None and server_audio:
            event = async_speech.expected_event()
            if not pending_echo or command != event[0]:
                reply("301 ERROR CANT SPEAK")
                raise ValueError("P28 wrong command or missing per-request settings")
            reply("202 OK RECEIVING MESSAGE")
            valid = read_fixed_message(stream, event[1]) if command == "SPEAK" else read_echo_message(stream, event[1])
            if not valid:
                reply("301 ERROR CANT SPEAK")
                raise ValueError("P28 unexpected echo content")
            pending_echo = False
            async_speech.start(event[2], event=event)
        elif echo_mode and command in ("CHAR", "KEY", "SPEAK") and engine is not None and server_audio:
            if not pending_echo or number >= len(echo_events):
                raise ValueError("P27 echo without fresh settings or extra request")
            event = echo_events[number]
            if command != event[0]:
                reply("301 ERROR CANT SPEAK")
                raise ValueError("P27 unexpected echo command")
            reply("202 OK RECEIVING MESSAGE")
            valid = read_fixed_message(stream, event[1]) if command == "SPEAK" else read_echo_message(stream, event[1])
            if not valid:
                reply("301 ERROR CANT SPEAK")
                raise ValueError("P27 unexpected echo content")
            number += 1
            pending_echo = False
            reply("200 OK SPEAKING", "701 BEGIN")
            p27_speak(engine, emit, number, event)
        elif command == "SPEAK" and engine is not None and server_audio:
            reply("202 OK RECEIVING MESSAGE")
            expected = async_speech.expected_text() if async_speech else PCM_TEST_TEXT
            if not read_fixed_message(stream, expected):
                reply("301 ERROR CANT SPEAK")
                return
            if async_speech:
                if combined_test:
                    if pending_combined is None:
                        raise ValueError("P26 speech without fresh combined setting")
                    (rate, volume), pending_combined = pending_combined, None
                    async_speech.start(expected, rate=rate, volume=volume)
                elif async_rate_test:
                    if pending_rate is None:
                        raise ValueError("P24 speech without fresh rate setting")
                    rate, pending_rate = pending_rate, None
                    async_speech.start(expected, rate=rate)
                else:
                    async_speech.start(expected)
                continue
            if volume_test and pending_volume is None:
                raise ValueError("P25 speech without fresh volume setting")
            if rate_test and pending_rate is None:
                raise ValueError("P23 speech without fresh rate setting")
            reply("200 OK SPEAKING", "701 BEGIN")
            print("QUALIFICATION_TEXT_ACCEPTED", file=sys.stderr, flush=True)
            if interruption_test:
                number += 1
                p19_speak(engine, emit, stream, number, wait_stop)
            elif volume_test:
                number += 1
                volume, pending_volume = pending_volume, None
                p25_speak(engine, emit, number, volume)
            elif rate_test:
                number += 1
                rate, pending_rate = pending_rate, None
                p23_speak(engine, emit, number, rate)
            else:
                result = engine.synthesize(PCM_TEST_TEXT, emit, lambda: False)
                if result["outcome"] != "completed" or result["pcm_bytes"] <= 0:
                    raise ValueError("qualification synthesis failed")
                print(f"QUALIFICATION_PCM_BYTES={result['pcm_bytes']}", file=sys.stderr, flush=True)
                reply("702 END")
        elif command == "STOP" and async_speech:
            async_speech.stop()
        elif command == "STOP" and (interruption_test or echo_mode):
            # Idle STOP, including daemon shutdown, has no asynchronous event.
            pass
        elif command == "QUIT":
            if async_speech:
                async_speech.drain()
            reply("210 OK QUIT")
            return
        elif command in ("SPEAK", "CHAR", "KEY", "SOUND_ICON"):
            print(f"QUALIFICATION_SPEECH_REFUSED command={command} server_audio={server_audio}", file=sys.stderr, flush=True)
            reply("301 ERROR CANT SPEAK")
        else:
            reply("300 ERR UNKNOWN COMMAND")


def main():
    try:
        config = json.loads(Path(sys.argv[1]).read_text())
        if set(config) not in ({"verified_model"}, {"verified_model", "engine"},
                               {"verified_model", "engine", "interruption_test"},
                               {"verified_model", "engine", "async_interruption_test"},
                               {"verified_model", "engine", "rate_test"},
                               {"verified_model", "engine", "async_rate_test"},
                               {"verified_model", "engine", "volume_test"},
                               {"verified_model", "engine", "combined_test"},
                               {"verified_model", "engine", "echo_test"},
                               {"verified_model", "engine", "echo_compare_test"},
                               {"verified_model", "engine", "standalone_compare_test"},
                               {"verified_model", "engine", "echo_interrupt_test"}):
            raise ValueError("unexpected qualification configuration")
        if "interruption_test" in config and config["interruption_test"] is not True:
            raise ValueError("unexpected interruption qualification selector")
        if "async_interruption_test" in config and config["async_interruption_test"] is not True:
            raise ValueError("unexpected async interruption qualification selector")
        if "rate_test" in config and config["rate_test"] is not True:
            raise ValueError("unexpected rate qualification selector")
        if "async_rate_test" in config and config["async_rate_test"] is not True:
            raise ValueError("unexpected asynchronous rate qualification selector")
        if "volume_test" in config and config["volume_test"] is not True:
            raise ValueError("unexpected volume qualification selector")
        if "combined_test" in config and config["combined_test"] is not True:
            raise ValueError("unexpected combined qualification selector")
        if "echo_test" in config and config["echo_test"] is not True:
            raise ValueError("unexpected echo qualification selector")
        if "echo_compare_test" in config and config["echo_compare_test"] is not True:
            raise ValueError("unexpected echo comparison qualification selector")
        if "standalone_compare_test" in config and config["standalone_compare_test"] is not True:
            raise ValueError("unexpected standalone letter comparison qualification selector")
        if "echo_interrupt_test" in config and config["echo_interrupt_test"] is not True:
            raise ValueError("unexpected echo interruption qualification selector")
        model = Path(config["verified_model"])
        if not model.is_absolute() or model.name != VOICE + ".onnx":
            raise ValueError("unexpected model path")
        from piper import PiperVoice
        engine_factory = None
        if "engine" in config:
            engine_path = Path(config["engine"])
            if not engine_path.is_absolute() or engine_path.name != "piper_engine.py":
                raise ValueError("unexpected engine path")
            spec = importlib.util.spec_from_file_location("piper_engine", engine_path)
            module = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(module)
            engine_factory = module.PersistentPiperEngine
        serve(sys.stdin, lambda: PiperVoice.load(str(model)), engine_factory,
              interruption_test=config.get("interruption_test", False),
              async_interruption_test=config.get("async_interruption_test", False),
              rate_test=config.get("rate_test", False),
              async_rate_test=config.get("async_rate_test", False),
              volume_test=config.get("volume_test", False),
              combined_test=config.get("combined_test", False),
              echo_test=config.get("echo_test", False),
              echo_compare_test=config.get("echo_compare_test", False),
              standalone_compare_test=config.get("standalone_compare_test", False),
              echo_interrupt_test=config.get("echo_interrupt_test", False))
    except EOFError:
        return 0
    except Exception as exc:
        print(f"QUALIFICATION_ERROR {type(exc).__name__}: {str(exc)[:160]}", file=sys.stderr, flush=True)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
