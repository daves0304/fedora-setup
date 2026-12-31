#!/usr/bin/python3 -I
"""Qualification-only module: handshake and explicit fixed-text null PCM test."""
import json
import importlib.util
from pathlib import Path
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


def serve(stream, load_voice, engine_factory=None, emit=emit_pcm):
    if read_line(stream) != "INIT":
        raise ValueError("expected INIT")
    # Retain the loaded model through the entire module lifetime.
    voice = load_voice()
    if voice.config.sample_rate != 22050:
        raise ValueError("unexpected model sample rate")
    engine = engine_factory(voice) if engine_factory else None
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
            result = engine.synthesize(PCM_TEST_TEXT, emit, lambda: False)
            if result["outcome"] != "completed" or result["pcm_bytes"] <= 0:
                raise ValueError("qualification synthesis failed")
            print(f"QUALIFICATION_PCM_BYTES={result['pcm_bytes']}", file=sys.stderr, flush=True)
            reply("702 END")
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
        if set(config) not in ({"verified_model"}, {"verified_model", "engine"}):
            raise ValueError("unexpected qualification configuration")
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
        serve(sys.stdin, lambda: PiperVoice.load(str(model)), engine_factory)
    except EOFError:
        return 0
    except Exception as exc:
        print(f"QUALIFICATION_ERROR {type(exc).__name__}: {str(exc)[:160]}", file=sys.stderr, flush=True)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
