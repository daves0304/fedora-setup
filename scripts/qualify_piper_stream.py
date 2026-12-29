#!/usr/bin/env python3
"""Qualify repeatable PCM streaming and cooperative cancellation without audio."""
import argparse
import importlib.util
import json
import os
from pathlib import Path
import sys
import tempfile
from threading import Event
import time
from importlib.metadata import version

ROOT = Path(__file__).resolve().parents[1]


def load_local(path, name):
    spec = importlib.util.spec_from_file_location(name, ROOT / path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


INFERENCE = load_local("scripts/qualify_piper_inference.py", "piper_inference")
ENGINE = load_local("roles/fedora_accessibility_speech/files/piper_engine.py", "piper_engine")
TEXT = "This is the first sentence. This is the second sentence. This is the final sentence."


def exercise(voice):
    engine = ENGINE.PersistentPiperEngine(voice)
    event = Event()
    nonzero = False

    def check_pcm(pcm):
        nonlocal nonzero
        nonzero |= any(pcm)

    complete = engine.synthesize(TEXT, check_pcm, event.is_set)
    INFERENCE.require(complete["outcome"] == "completed" and complete["chunks"] >= 2 and nonzero,
                      "Expected multiple non-silent sentence chunks")
    stopped = engine.synthesize(TEXT, lambda pcm: event.set(), event.is_set)
    INFERENCE.require(stopped["outcome"] == "cancelled" and stopped["chunks"] == 1,
                      "Expected cancellation after initial chunk")
    refused = engine.synthesize("H", check_pcm, event.is_set)
    INFERENCE.require(refused["outcome"] == "cancelled" and refused["pcm_bytes"] == 0,
                      "Pre-cancelled request delivered PCM")
    event.clear()
    nonzero = False
    warm = engine.synthesize("H", check_pcm, event.is_set)
    INFERENCE.require(warm["outcome"] == "completed" and nonzero, "Warm post-cancel letter failed")
    return {"complete": complete, "cancel_after_first_chunk": stopped,
            "pre_cancelled": refused, "warm_letter_after_cancel": warm}


def qualify(candidate):
    INFERENCE.require(os.getuid() == os.geteuid() and os.geteuid() != 0,
                      "Run as an ordinary user")
    policy = INFERENCE.load_policy()
    INFERENCE.require(version("piper-tts") == policy["runtime_version"], "Unreviewed Piper runtime")
    fd = INFERENCE.private_candidate(candidate)
    try:
        with tempfile.TemporaryDirectory(prefix="fedora-piper-stream-") as temp:
            work = Path(temp)
            for artifact in policy["artifacts"]:
                INFERENCE.verified_copy(fd, work, artifact)
            from piper import PiperVoice
            started = time.monotonic()
            voice = PiperVoice.load(str(work / (INFERENCE.VOICE + ".onnx")))
            load_seconds = round(time.monotonic() - started, 3)
            result = exercise(voice)
            return {"passed": True, "voice": INFERENCE.VOICE, "model_verified": True,
                    "runtime_version": policy["runtime_version"], "model_load_seconds": load_seconds,
                    "model_loads": 1, "tests": result,
                    "scope": "isolated_cooperative_pcm_streaming_only",
                    "playback_tested": False, "native_inference_preemption_tested": False,
                    "activation_authorized": False}
    finally:
        os.close(fd)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("candidate", type=Path)
    try:
        print(json.dumps(qualify(parser.parse_args().candidate), indent=2))
    except (OSError, ValueError, RuntimeError, INFERENCE.InferenceError, ImportError) as exc:
        print(json.dumps({"passed": False, "error": str(exc) or type(exc).__name__,
                          "activation_authorized": False}))
        sys.exit(1)
