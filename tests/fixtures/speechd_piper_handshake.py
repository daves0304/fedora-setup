#!/usr/bin/python3 -I
"""Qualification-only module: handshake and voice listing, never speech."""
import json
from pathlib import Path
import sys

VOICE = "en_GB-cori-medium"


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


def serve(stream, load_voice):
    if read_line(stream) != "INIT":
        raise ValueError("expected INIT")
    # Retain the loaded model through the entire module lifetime.
    voice = load_voice()
    if voice.config.sample_rate != 22050:
        raise ValueError("unexpected model sample rate")
    reply("299-Verified qualification model loaded", "299 OK LOADED SUCCESSFULLY")
    while True:
        command = read_line(stream)
        if command == "AUDIO":
            reply("207 OK RECEIVING AUDIO SETTINGS")
            settings = parameters(stream)
            if settings == {"audio_output_method": "server"}:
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
        elif command == "QUIT":
            reply("210 OK QUIT")
            return
        elif command in ("SPEAK", "CHAR", "KEY", "SOUND_ICON"):
            reply("301 ERROR CANT SPEAK")
        else:
            reply("300 ERR UNKNOWN COMMAND")


def main():
    try:
        config = json.loads(Path(sys.argv[1]).read_text())
        if set(config) != {"verified_model"}:
            raise ValueError("unexpected qualification configuration")
        model = Path(config["verified_model"])
        if not model.is_absolute() or model.name != VOICE + ".onnx":
            raise ValueError("unexpected model path")
        from piper import PiperVoice
        serve(sys.stdin, lambda: PiperVoice.load(str(model)))
    except EOFError:
        return 0
    except Exception as exc:
        print(type(exc).__name__, file=sys.stderr, flush=True)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
