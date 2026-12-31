#!/usr/bin/python3 -I
"""Qualification-only module: handshake, fixed PCM and controlled interruption."""
import json
import importlib.util
from pathlib import Path
import select
import sys

VOICE = "en_GB-cori-medium"
PCM_TEST_TEXT = "Cori qualification"
MAX_FRAME_BYTES = 10000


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


def read_fixed_message(stream):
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
            if " ".join(candidate.split()) != PCM_TEST_TEXT:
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


def serve(stream, load_voice, engine_factory=None, emit=emit_pcm,
          interruption_test=False, wait_stop=wait_for_stop):
    if read_line(stream) != "INIT":
        raise ValueError("expected INIT")
    # Retain the loaded model through the entire module lifetime.
    voice = load_voice()
    if voice.config.sample_rate != 22050:
        raise ValueError("unexpected model sample rate")
    engine = engine_factory(voice) if engine_factory else None
    if interruption_test and engine is None:
        raise ValueError("P19 requires the persistent engine")
    number = 0
    if interruption_test:
        print("P19_MODEL_LOADED", file=sys.stderr, flush=True)
    server_audio = False
    reply("299-Verified qualification model loaded", "299 OK LOADED SUCCESSFULLY")
    while True:
        command = read_line(stream)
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
            parameters(stream)
            print("QUALIFICATION_SET_ACCEPTED", file=sys.stderr, flush=True)
            reply("203 OK SETTINGS RECEIVED")
        elif command == "SPEAK" and engine is not None and server_audio:
            reply("202 OK RECEIVING MESSAGE")
            if not read_fixed_message(stream):
                reply("301 ERROR CANT SPEAK")
                return
            reply("200 OK SPEAKING", "701 BEGIN")
            print("QUALIFICATION_TEXT_ACCEPTED", file=sys.stderr, flush=True)
            if interruption_test:
                number += 1
                p19_speak(engine, emit, stream, number, wait_stop)
            else:
                result = engine.synthesize(PCM_TEST_TEXT, emit, lambda: False)
                if result["outcome"] != "completed" or result["pcm_bytes"] <= 0:
                    raise ValueError("qualification synthesis failed")
                print(f"QUALIFICATION_PCM_BYTES={result['pcm_bytes']}", file=sys.stderr, flush=True)
                reply("702 END")
        elif command == "STOP" and interruption_test:
            # Idle STOP, including daemon shutdown, has no asynchronous event.
            pass
        elif command == "QUIT":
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
                               {"verified_model", "engine", "interruption_test"}):
            raise ValueError("unexpected qualification configuration")
        if "interruption_test" in config and config["interruption_test"] is not True:
            raise ValueError("unexpected interruption qualification selector")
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
              interruption_test=config.get("interruption_test", False))
    except EOFError:
        return 0
    except Exception as exc:
        print(f"QUALIFICATION_ERROR {type(exc).__name__}: {str(exc)[:160]}", file=sys.stderr, flush=True)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
