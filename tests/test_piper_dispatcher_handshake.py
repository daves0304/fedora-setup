import contextlib
import importlib.util
import io
import tempfile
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

    def test_pcm_frames_preserve_binary_escape_and_boundaries(self):
        pcm = b"\x00\x0a\x7d\x01" * 3000
        frames = list(MODULE.audio_frames(pcm))
        self.assertEqual(len(frames), 2)
        decoded = bytearray()
        for frame in frames:
            header, payload = frame.split(b"\x00", 1)
            self.assertIn(b"705-big_endian=0", header)
            self.assertTrue(payload.endswith(b"\n705 AUDIO\n"))
            escaped = payload[:-len(b"\n705 AUDIO\n")]
            self.assertNotIn(b"\n", escaped)
            i = 0
            while i < len(escaped):
                if escaped[i] == 0x7d:
                    i += 1
                    decoded.append(escaped[i] ^ 0x20)
                else:
                    decoded.append(escaped[i])
                i += 1
        self.assertEqual(bytes(decoded), pcm)

    def test_pcm_mode_only_accepts_fixed_text(self):
        voice = SimpleNamespace(config=SimpleNamespace(sample_rate=22050))
        emitted = []
        def factory(_):
            def synthesize(text, consume, cancelled):
                self.assertEqual(text, MODULE.PCM_TEST_TEXT)
                consume(b"\x01\x00")
                return {"outcome": "completed", "pcm_bytes": 2}
            return SimpleNamespace(synthesize=synthesize)
        for text in ("Cori qualification", "<speak>Cori qualification</speak>"):
            with self.subTest(text=text):
                out = io.StringIO()
                with contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
                    MODULE.serve(io.StringIO(
                        "INIT\nAUDIO\naudio_output_method=server\n.\nSET\nrate=0\n.\nSPEAK\n"
                        + text + "\n.\nQUIT\n"), lambda: voice, factory, emitted.append)
                self.assertIn("701 BEGIN", out.getvalue())
                self.assertIn("702 END", out.getvalue())
        self.assertEqual(emitted, [b"\x01\x00", b"\x01\x00"])
        for text in ("not approved", "<speak>Cori qualification altered</speak>",
                     "<speak><mark name='x'/>Cori qualification</speak>"):
            with self.subTest(text=text):
                out = io.StringIO()
                with contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
                    MODULE.serve(io.StringIO(
                        "INIT\nAUDIO\naudio_output_method=server\n.\nSPEAK\n"
                        + text + "\n.\n"), lambda: voice, factory, emitted.append)
                self.assertIn("301 ERROR CANT SPEAK", out.getvalue())
                self.assertNotIn("701 BEGIN", out.getvalue())
        self.assertEqual(len(emitted), 2)


PROBE_SPEC = importlib.util.spec_from_file_location(
    "probe", Path(__file__).resolve().parents[1] / "scripts/qualify_piper_dispatcher.py")
PROBE = importlib.util.module_from_spec(PROBE_SPEC)
PROBE_SPEC.loader.exec_module(PROBE)


class PCMProbeTests(unittest.TestCase):
    def test_notification_frame(self):
        self.assertEqual(PROBE.read_frame(io.BytesIO(b"701-12\r\n701-4\r\n701 BEGIN\r\n")),
                         (701, ["12", "4"]))
        with self.assertRaises(ValueError):
            PROBE.read_frame(io.BytesIO(b"701-12\r\n702 END\r\n"))

    def test_exact_byte_evidence_and_refusal(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "logs").mkdir()
            (root / "logs/qualification-piper.log").write_text("QUALIFICATION_PCM_BYTES=12\n")
            path = root / "logs/speech-dispatcher.log"
            path.write_text("Got audio: eventually 8 bytes\nGot audio: eventually 4 bytes\n")
            self.assertEqual(PROBE.pcm_evidence(root)["dispatcher_pcm_bytes"], 12)
            path.write_text("Got audio: eventually 2 bytes\n")
            with self.assertRaises(ValueError):
                PROBE.pcm_evidence(root)


class FixedMessageTests(unittest.TestCase):
    def test_fixed_text_allows_only_whitespace_changes(self):
        for text in ("Cori qualification\n.\n", "  Cori qualification \n\n.\n",
                     "Cori\nqualification\n.\n"):
            self.assertTrue(MODULE.read_fixed_message(io.StringIO(text)))
        with contextlib.redirect_stderr(io.StringIO()):
            self.assertFalse(MODULE.read_fixed_message(io.StringIO("Cori qualification altered\n.\n")))
        with self.assertRaises(ValueError):
            MODULE.read_fixed_message(io.StringIO("x" * 513 + "\n.\n"))

    def test_fixed_text_accepts_exact_speech_envelope(self):
        for text in ("<speak>Cori qualification</speak>\n.\n",
                     "<speak>  Cori\nqualification </speak>\n.\n"):
            with self.subTest(text=text):
                self.assertTrue(MODULE.read_fixed_message(io.StringIO(text)))

    def test_fixed_text_rejects_unexpected_markup(self):
        for text in ("<speak>Cori qualification altered</speak>",
                     "<speak xml:lang='en-GB'>Cori qualification</speak>",
                     "<speak><speak>Cori qualification</speak></speak>",
                     "<speak><mark name='x'/>Cori qualification</speak>",
                     "<speak>Cori qualification</speak><speak></speak>",
                     "<speak>Cori qualification", "<SPEAK>Cori qualification</SPEAK>",
                     "before<speak>Cori qualification</speak>",
                     "<speak>Cori qualification</speak>after",
                     "<speak>Cori&#32;qualification</speak>"):
            with self.subTest(text=text), contextlib.redirect_stderr(io.StringIO()):
                self.assertFalse(MODULE.read_fixed_message(io.StringIO(text + "\n.\n")))

    def test_failure_log_tails_are_bounded(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "logs").mkdir()
            (root / "logs/speech-dispatcher.log").write_text("x" * 9000 + "cause")
            (root / "logs/qualification-piper.log").write_text("FIXED_TEXT_REFUSED")
            result = PROBE.failure_diagnostics(root)
            self.assertEqual(len(result["logs/speech-dispatcher.log"]), 8192)
            self.assertTrue(result["logs/speech-dispatcher.log"].endswith("cause"))
            self.assertEqual(result["logs/qualification-piper.log"], "FIXED_TEXT_REFUSED")
