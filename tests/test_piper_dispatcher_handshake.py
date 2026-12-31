import contextlib
import importlib.util
import io
from pathlib import Path
from types import SimpleNamespace
import unittest

SPEC = importlib.util.spec_from_file_location(
    "handshake", Path(__file__).resolve().parent / "fixtures/speechd_piper_handshake.py")
MODULE = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(MODULE)


class HandshakeTests(unittest.TestCase):
    def test_lifetime_voice_and_audio_negotiation(self):
        commands = "INIT\nAUDIO\naudio_output_method=server\n.\nLOGLEVEL\nlog_level=4\n.\nLIST VOICES\nLIST VOICES en\nLIST VOICES fr\nSPEAK\nQUIT\n"
        out = io.StringIO()
        calls = []
        def load():
            calls.append(True)
            return SimpleNamespace(config=SimpleNamespace(sample_rate=22050))
        with contextlib.redirect_stdout(out):
            MODULE.serve(io.StringIO(commands), load)
        self.assertEqual(len(calls), 1)
        self.assertIn("299 OK LOADED SUCCESSFULLY", out.getvalue())
        self.assertIn("203 OK AUDIO INITIALIZED", out.getvalue())
        self.assertEqual(out.getvalue().count("200-en_GB-cori-medium\ten-GB\tnone"), 2)
        self.assertIn("304 CANT LIST VOICES", out.getvalue())
        self.assertIn("301 ERROR CANT SPEAK", out.getvalue())
        self.assertTrue(out.getvalue().endswith("210 OK QUIT\n"))

    def test_refuse_direct_device(self):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            MODULE.serve(io.StringIO("INIT\nAUDIO\naudio_output_method=pulse\n.\nQUIT\n"),
                         lambda: SimpleNamespace(config=SimpleNamespace(sample_rate=22050)))
        self.assertIn("300 MODULE ERROR", out.getvalue())
        self.assertNotIn("203 OK AUDIO INITIALIZED", out.getvalue())

    def test_fail_closed(self):
        for commands in ("SPEAK\n", "INIT\nAUDIO\naudio_output_method=server\naudio_output_method=pulse\n.\n"):
            with contextlib.redirect_stdout(io.StringIO()), self.assertRaises(ValueError):
                MODULE.serve(io.StringIO(commands), lambda: SimpleNamespace(config=SimpleNamespace(sample_rate=22050)))

    def test_wrong_model_format(self):
        with contextlib.redirect_stdout(io.StringIO()), self.assertRaises(ValueError):
            MODULE.serve(io.StringIO("INIT\n"), lambda: SimpleNamespace(config=SimpleNamespace(sample_rate=44100)))
