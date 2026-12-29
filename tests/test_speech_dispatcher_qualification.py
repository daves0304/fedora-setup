import importlib.util
import io
from pathlib import Path
import unittest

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
