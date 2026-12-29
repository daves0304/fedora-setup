#!/usr/bin/env python3
"""Reverify a private candidate, then perform isolated local CPU synthesis."""
import argparse
import hashlib
from importlib.metadata import version
import json
import os
from pathlib import Path
import re
import shutil
import stat
import sys
import tempfile
import time
import wave

ROOT = Path(__file__).resolve().parents[1]
VOICE = "en_GB-cori-medium"
NAMES = {"MODEL_CARD", VOICE + ".onnx.json", VOICE + ".onnx"}
MAX_BYTES = 100 * 1024 * 1024
SAMPLE = "Hello Dave. This is Cori, speaking from your Fedora workstation. This is an independent speech synthesis test."


class InferenceError(Exception):
    pass


def require(condition, message):
    if not condition:
        raise InferenceError(message)


def load_policy():
    data = json.loads((ROOT / "policy/piper_voice_qualification.json").read_text())
    require(data["schema"] == 1 and data["scope"] == "isolated_non_root_synthesis_only"
            and data["voice"] == VOICE and re.fullmatch(r"[0-9a-f]{40}", data["revision"]),
            "Unsupported voice qualification policy")
    artifacts = data["artifacts"]
    require(len(artifacts) == len(NAMES) and {a["name"] for a in artifacts} == NAMES,
            "Unexpected artifact names")
    for item in artifacts:
        require(set(item) == {"name", "bytes", "sha256"} and type(item["bytes"]) is int and
                0 < item["bytes"] <= MAX_BYTES and re.fullmatch(r"[0-9a-f]{64}", item["sha256"]),
                "Invalid artifact policy")
    return data


def private_candidate(directory):
    fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC)
    try:
        info = os.fstat(fd)
        require(info.st_uid == os.geteuid() and stat.S_IMODE(info.st_mode) == 0o700,
                "Candidate directory must be owned by the current user and mode 0700")
        return fd
    except BaseException:
        os.close(fd)
        raise


def verified_copy(source_fd, destination, artifact):
    name = artifact["name"]
    fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC, dir_fd=source_fd)
    with os.fdopen(fd, "rb") as source:
        info = os.fstat(source.fileno())
        require(stat.S_ISREG(info.st_mode) and info.st_nlink == 1 and
                info.st_uid == os.geteuid() and stat.S_IMODE(info.st_mode) == 0o600 and
                info.st_size == artifact["bytes"], "Unsafe candidate file or incorrect size")
        target = os.open(destination / name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
        with os.fdopen(target, "wb") as output:
            digest = hashlib.sha256()
            total = 0
            while True:
                chunk = source.read(min(65536, artifact["bytes"] - total + 1))
                if not chunk:
                    break
                total += len(chunk)
                require(total <= artifact["bytes"], "Candidate grew during verification")
                digest.update(chunk)
                output.write(chunk)
            require(total == artifact["bytes"] and digest.hexdigest() == artifact["sha256"],
                    "Candidate SHA256 or length mismatch")


def wav_result(path, elapsed):
    with wave.open(str(path), "rb") as reader:
        frames = reader.getnframes()
        rate = reader.getframerate()
        require(rate == 22050 and reader.getnchannels() == 1 and reader.getsampwidth() == 2 and
                0 < frames <= rate * 60, "Unexpected PCM audio format or duration")
        audio = reader.readframes(frames)
        require(len(audio) == frames * 2 and any(audio), "WAV silent or incomplete")
        duration = frames / rate
    return {"wav": str(path), "seconds_audio": round(duration, 3),
            "seconds_synthesis": round(elapsed, 3), "real_time_factor": round(elapsed / duration, 3)}


def synthesize(voice, text, path):
    started = time.monotonic()
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "wb") as output, wave.open(output, "wb") as wav:
        voice.synthesize_wav(text, wav)
    return wav_result(path, time.monotonic() - started)


def test_voice(candidate, policy):
    require(os.geteuid() != 0, "Run the qualification as an ordinary user")
    require(version("piper-tts") == policy["runtime_version"], "Unreviewed Piper runtime version")
    fd = private_candidate(candidate)
    output = None
    try:
        with tempfile.TemporaryDirectory(prefix="fedora-piper-verified-") as temporary:
            work = Path(temporary)
            for artifact in policy["artifacts"]:
                verified_copy(fd, work, artifact)
            # Import and load only after all artifacts have verified. No download path is used.
            from piper import PiperVoice
            started = time.monotonic()
            voice = PiperVoice.load(str(work / (VOICE + ".onnx")))
            load_time = time.monotonic() - started
            output = Path(tempfile.mkdtemp(prefix=".fedora-piper-listen-", dir=Path.home()))
            first = synthesize(voice, SAMPLE, output / "sample.wav")
            warm = synthesize(voice, "H", output / "letter.wav")
            return {"voice": VOICE, "model_verified": True, "runtime_version": policy["runtime_version"],
                    "seconds_model_load": round(load_time, 3), "sentence": first, "warm_letter": warm,
                    "scope": policy["scope"], "activation_authorized": False}
    except BaseException:
        if output is not None:
            shutil.rmtree(output)
        raise
    finally:
        os.close(fd)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("candidate", type=Path)
    args = parser.parse_args()
    try:
        print(json.dumps(test_voice(args.candidate, load_policy()), indent=2))
    except (OSError, ValueError, TypeError, KeyError, InferenceError, ImportError, RuntimeError) as exc:
        print("BLOCKED: " + (str(exc) if isinstance(exc, InferenceError) else type(exc).__name__),
              file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
