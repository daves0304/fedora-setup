import importlib.util
from pathlib import Path
from threading import Event
from types import SimpleNamespace
import unittest

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location(
    "piper_engine", ROOT / "roles/fedora_accessibility_speech/files/piper_engine.py")
MODULE = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(MODULE)


def chunk(rate=22050):
    return SimpleNamespace(sample_rate=rate, sample_width=2, sample_channels=1,
                           audio_int16_bytes=b"\x01\x00")


class FakeVoice:
    def __init__(self):
        self.calls = 0
        self.closed = 0

    def synthesize(self, text):
        self.calls += 1
        try:
            yield chunk()
            yield chunk()
        finally:
            self.closed += 1


class EngineTests(unittest.TestCase):
    def test_cancel_and_reuse_same_model(self):
        voice = FakeVoice()
        engine = MODULE.PersistentPiperEngine(voice)
        event = Event()
        seen = []
        def sink(pcm):
            seen.append(pcm)
            event.set()
        result = engine.synthesize("hello", sink, event.is_set)
        self.assertEqual((result["outcome"], result["chunks"]), ("cancelled", 1))
        self.assertEqual(voice.closed, 1)
        self.assertEqual(engine.synthesize("H", seen.append, event.is_set)["chunks"], 0)
        self.assertEqual(voice.calls, 1)
        event.clear()
        self.assertEqual(engine.synthesize("H", seen.append, event.is_set)["chunks"], 2)
        self.assertEqual((voice.calls, voice.closed), (2, 2))

    def test_cancel_during_native_chunk(self):
        event = Event()
        def stream(_):
            event.set()
            yield chunk()
        engine = MODULE.PersistentPiperEngine(SimpleNamespace(synthesize=stream))
        result = engine.synthesize("H", lambda _: self.fail("cancelled chunk delivered"), event.is_set)
        self.assertEqual((result["outcome"], result["chunks"]), ("cancelled", 0))

    def test_bad_format_and_lock_release(self):
        engine = MODULE.PersistentPiperEngine(SimpleNamespace(synthesize=lambda _: iter([chunk(44100)])))
        for _ in range(2):
            with self.assertRaisesRegex(MODULE.EngineError, "format"):
                engine.synthesize("H", lambda _: None, lambda: False)

    def test_consumer_failure_releases_lock(self):
        voice = FakeVoice()
        engine = MODULE.PersistentPiperEngine(voice)
        def fail(_):
            raise ValueError("sink failed")
        with self.assertRaises(ValueError):
            engine.synthesize("H", fail, lambda: False)
        self.assertEqual(voice.closed, 1)
        self.assertEqual(engine.synthesize("H", lambda _: None, lambda: False)["chunks"], 2)

    def test_invalid_text(self):
        engine = MODULE.PersistentPiperEngine(FakeVoice())
        for value in ("", " ", "\x00", "x" * 4097, None):
            with self.assertRaises(MODULE.EngineError):
                engine.synthesize(value, lambda _: None, lambda: False)

    def test_parallel_reentry_rejected(self):
        engine = MODULE.PersistentPiperEngine(FakeVoice())
        def sink(_):
            with self.assertRaisesRegex(MODULE.EngineError, "busy"):
                engine.synthesize("H", lambda _: None, lambda: False)
        self.assertEqual(engine.synthesize("H", sink, lambda: False)["chunks"], 2)
