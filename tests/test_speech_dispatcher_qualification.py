import importlib.util
import io
from pathlib import Path
import unittest
import tempfile

SPEC = importlib.util.spec_from_file_location(
    "qualify_speech_dispatcher",
    Path(__file__).resolve().parents[1] / "scripts" / "qualify_speech_dispatcher.py",
)
PROBE = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(PROBE)


class DispatcherQualificationTests(unittest.TestCase):
    def test_exact_module_list(self):
        modules = PROBE.read_modules(io.BytesIO(
            b"250-qualification-dummy\r\n250 OK\r\n"))
        PROBE.require_modules(modules)

    def test_unexpected_modules(self):
        for modules in ([], ["espeak-ng"], [PROBE.MODULE, "espeak-ng"]):
            with self.subTest(modules=modules), self.assertRaises(ValueError):
                PROBE.require_modules(modules)

    def test_malformed_or_refused(self):
        for data in (b"", b"250 OK\n", b"400 ERROR\r\n",
                     b"250-x\r\n251 OK\r\n", b"250-x\r\n"):
            with self.subTest(data=data), self.assertRaises(ValueError):
                PROBE.read_modules(io.BytesIO(data))

    def test_bounded_response(self):
        with self.assertRaises(ValueError):
            PROBE.read_modules(io.BytesIO(b"250-x\r\n" * 33))

    def test_private_diagnostics_are_bounded(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / "logs").mkdir()
            (root / "launcher.log").write_bytes(b"x" * 4000 + b"end")
            (root / "logs" / "qualification-dummy.log").symlink_to(root / "launcher.log")
            (root / "logs" / "dummy.log").write_text("startup refused")
            result = PROBE.collect_diagnostics(root)
            self.assertEqual(len(result["launcher.log"]), PROBE.LOG_TAIL_BYTES)
            self.assertTrue(result["launcher.log"].endswith("end"))
            self.assertEqual(result["logs/dummy.log"], "startup refused")
            self.assertNotIn("logs/qualification-dummy.log", result)

    def test_audio_configuration_is_null_only(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            config = PROBE.write_null_audio_config(root)
            self.assertEqual(config.parent, root)
            self.assertEqual(config.read_text(), "pcm.qualification_null { type null }\n")
