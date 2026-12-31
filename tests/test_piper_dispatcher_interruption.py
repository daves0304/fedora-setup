import contextlib
import io
import os
from pathlib import Path
import socket
import tempfile
from threading import Thread
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from test_piper_dispatcher_handshake import MODULE, PROBE
from test_piper_engine import MODULE as ENGINE


def fake_voice():
    chunk = SimpleNamespace(sample_rate=22050, sample_width=2, sample_channels=1,
                            audio_int16_bytes=b"\x01\x00" * 12500)
    def synthesize(text):
        if text != MODULE.PCM_TEST_TEXT:
            raise AssertionError("unexpected synthesis input")
        return iter([chunk])
    return SimpleNamespace(config=SimpleNamespace(sample_rate=22050),
                           synthesize=synthesize)


class InterruptionModuleTests(unittest.TestCase):
    def test_one_model_partial_cancel_and_recovery(self):
        commands = ("INIT\nAUDIO\naudio_output_method=server\n.\n"
                    "SPEAK\nCori qualification\n.\n"
                    "SPEAK\n<speak>Cori qualification</speak>\n.\nSTOP\n"
                    "SPEAK\nCori qualification\n.\nSTOP\nQUIT\n")
        calls, frames = [], []
        out, log = io.StringIO(), io.StringIO()

        def load():
            calls.append(True)
            return fake_voice()

        def wait_stop(stream):
            self.assertEqual(MODULE.read_line(stream), "STOP")

        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(log):
            MODULE.serve(io.StringIO(commands), load, ENGINE.PersistentPiperEngine,
                         frames.append, interruption_test=True, wait_stop=wait_stop)
        self.assertEqual(len(calls), 1)
        self.assertEqual([len(x) for x in frames], [10000, 10000, 5000, 10000, 10000, 10000, 5000])
        events = [line for line in out.getvalue().splitlines() if line.startswith("70")]
        self.assertEqual(events, ["701 BEGIN", "702 END", "701 BEGIN", "703 STOP",
                                  "701 BEGIN", "702 END"])
        self.assertEqual(log.getvalue().count("P19_MODEL_LOADED"), 1)
        self.assertIn("P19_RESULT 2 cancelled 10000 1", log.getvalue())

    def test_stop_gate_uses_actual_readable_pipe(self):
        read, write = os.pipe()
        try:
            with os.fdopen(read, "r") as stream:
                os.write(write, b"STOP\n")
                MODULE.wait_for_stop(stream)
                os.write(write, b"QUIT\n")
                with self.assertRaisesRegex(ValueError, "expected STOP"):
                    MODULE.wait_for_stop(stream)
                with patch.object(MODULE.select, "select", return_value=([], [], [])):
                    with self.assertRaisesRegex(ValueError, "timed out"):
                        MODULE.wait_for_stop(stream)
        finally:
            os.close(write)

    def test_no_stop_event_when_gate_fails_and_no_extra_pcm(self):
        frames, out = [], io.StringIO()
        engine = ENGINE.PersistentPiperEngine(fake_voice())

        def fail(_):
            raise ValueError("STOP absent")

        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
            with self.assertRaisesRegex(ValueError, "STOP absent"):
                MODULE.p19_speak(engine, frames.append, io.StringIO(), 2, fail)
        self.assertEqual([len(p) for p in frames], [10000])
        self.assertNotIn("703 STOP", out.getvalue())
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            with self.assertRaisesRegex(ValueError, "extra P19"):
                MODULE.p19_speak(engine, frames.append, io.StringIO(), 4, fail)

    def test_p19_rejects_unapproved_text_and_requires_engine(self):
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            with self.assertRaisesRegex(ValueError, "requires the persistent engine"):
                MODULE.serve(io.StringIO("INIT\n"), fake_voice, interruption_test=True)
        frames = []
        out = io.StringIO()
        commands = "INIT\nAUDIO\naudio_output_method=server\n.\nSPEAK\nother text\n.\n"
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
            MODULE.serve(io.StringIO(commands), fake_voice, ENGINE.PersistentPiperEngine,
                         frames.append, interruption_test=True)
        self.assertFalse(frames)
        self.assertIn("301 ERROR CANT SPEAK", out.getvalue())
        self.assertNotIn("701 BEGIN", out.getvalue())


def frame(code, *data):
    return b"".join(f"{code}-{value}\r\n".encode() for value in data) + f"{code} OK\r\n".encode()


class InterruptionClientTests(unittest.TestCase):
    def probe(self, data):
        client = SimpleNamespace(sent=[])
        client.sendall = client.sent.append
        return PROBE.InterruptionProbe(client, io.BytesIO(data)), client

    def test_lifecycle_cancel_events_either_order_and_model_recovery(self):
        for cancel_frames in ((frame(703, 3, 4), frame(213), frame(703, 2, 4)),
                              (frame(703, 2, 4), frame(703, 3, 4), frame(213))):
            data = (frame(230) + frame(701, 1, 4) + frame(225, 1) + frame(702, 1, 4)
                    + frame(230) + frame(225, 2) + frame(701, 2, 4)
                    + frame(230) + frame(225, 3) + b"".join(cancel_frames)
                    + frame(230) + frame(225, 4) + frame(701, 4, 4) + frame(702, 4, 4))
            probe, client = self.probe(data)
            m, early = probe.submit()
            probe.lifecycle(m, early, (701, 702))
            active, early = probe.submit()
            probe.lifecycle(active, early, (701,))
            queued, early = probe.submit()
            self.assertEqual(early, [])
            timing = probe.cancel(active, queued)
            self.assertEqual(set(timing), {"active_cancel_seconds", "queued_cancel_seconds", "cancel_ack_seconds"})
            m, early = probe.submit()
            probe.lifecycle(m, early, (701, 702))
            self.assertEqual(probe.ids, {1, 2, 3, 4})
            self.assertEqual(probe.client_id, 4)
            self.assertEqual(client.sent.count(b"CANCEL SELF\r\n"), 1)

    def test_wrong_cancel_event_or_duplicate_refused(self):
        for data in (frame(213) + frame(702, 2, 4) + frame(703, 3, 4),
                     frame(213) + frame(703, 2, 4) + frame(703, 2, 4),
                     frame(213) + frame(703, 2, 9) + frame(703, 3, 4),
                     frame(213) + frame(703, 2, 4) + frame(703, 99, 4)):
            probe, _ = self.probe(data)
            probe.client_id = 4
            with self.assertRaises(ValueError):
                probe.cancel(2, 3)

    def test_wrong_identity_or_early_end_refused(self):
        probe, _ = self.probe(frame(701, 1, 4))
        with self.assertRaises(ValueError):
            probe.lifecycle(2, [], (701,))
        with self.assertRaises(ValueError):
            probe.lifecycle(2, [(701, 2), (702, 2)], (701,))
        probe, _ = self.probe(frame(230) + frame(225, 2))
        probe.ids.add(2)
        with self.assertRaises(ValueError):
            probe.submit()

    def test_private_socket_client_with_gated_fake_daemon(self):
        # An actual local Unix socket exercises buffering, interleaved notifications,
        # priority, log polling and post-recovery quiet handling without speechd.
        errors = []
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            endpoint = root / "s.sock"
            (root / "logs").mkdir()
            module_log = root / "logs/qualification-piper.log"
            daemon_log = root / "logs/speech-dispatcher.log"
            module_log.write_text("")
            daemon_log.write_text("")
            try:
                listener = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            except PermissionError:
                self.skipTest("controller does not permit AF_UNIX sockets")
            with listener:
                listener.bind(str(endpoint))
                listener.listen(1)
                listener.settimeout(5)

                def simulate():
                    try:
                        conn, _ = listener.accept()
                        with conn, conn.makefile("rb") as stream:
                            conn.settimeout(5)

                            def expect(line):
                                self.assertEqual(stream.readline(), line + b"\r\n")

                            def speak(message):
                                expect(b"SPEAK")
                                conn.sendall(frame(230))
                                expect(PROBE.PCM_TEST_TEXT.encode("ascii"))
                                expect(b".")
                                conn.sendall(frame(225, message))

                            for command, code in ((b"SET SELF OUTPUT_MODULE qualification-piper", 216),
                                                  (b"SET SELF PRIORITY MESSAGE", 202),
                                                  (b"SET SELF NOTIFICATION BEGIN ON", 220),
                                                  (b"SET SELF NOTIFICATION END ON", 220),
                                                  (b"SET SELF NOTIFICATION CANCEL ON", 220)):
                                expect(command)
                                conn.sendall(frame(code))
                            speak(1)
                            conn.sendall(frame(701, 1, 4) + frame(702, 1, 4))
                            speak(2)
                            conn.sendall(frame(701, 2, 4))
                            module_log.write_text("P19_READY 2\n")
                            daemon_log.write_text(daemon_group([10000, 10000, 5000]) + daemon_group([10000]))
                            speak(3)
                            expect(b"CANCEL SELF")
                            conn.sendall(frame(703, 3, 4) + frame(213) + frame(703, 2, 4))
                            speak(4)
                            conn.sendall(frame(701, 4, 4) + frame(702, 4, 4))
                            self.assertEqual(stream.read(1), b"")
                    except Exception as exc:
                        errors.append(exc)

                thread = Thread(target=simulate, daemon=True)
                thread.start()
                try:
                    result = PROBE.interruption_query(endpoint, root)
                finally:
                    thread.join(6)
                self.assertFalse(thread.is_alive())
                self.assertFalse(errors, errors)
            self.assertEqual(result["active_cancelled_message_id"], 2)
            self.assertEqual(result["queued_cancelled_message_id"], 3)
            self.assertEqual(result["recovery_completed_message_id"], 4)
            self.assertTrue(result["queued_message_not_started"])

    def test_client_orchestration_and_recovery_quiet(self):
        data = (frame(216) + frame(202) + frame(220) * 3
                + frame(230) + frame(225, 1) + frame(701, 1, 4) + frame(702, 1, 4)
                + frame(230) + frame(225, 2) + frame(701, 2, 4)
                + frame(230) + frame(225, 3) + frame(703, 3, 4) + frame(213) + frame(703, 2, 4)
                + frame(230) + frame(225, 4) + frame(701, 4, 4) + frame(702, 4, 4))

        class Stream(io.BytesIO):
            def peek(self, _):
                if self.read(1):
                    return b"unexpected"
                raise socket.timeout()

        class Client:
            def __init__(self, content):
                self.stream = Stream(content)
                self.sent = []

            def __enter__(self):
                return self

            def __exit__(self, *_):
                pass

            def settimeout(self, _):
                pass

            def connect(self, _):
                pass

            def sendall(self, line):
                self.sent.append(line)

            def makefile(self, _):
                return self.stream

        client = Client(data)
        with patch.object(PROBE.socket, "socket", return_value=client), patch.object(PROBE, "wait_for_p19_gate") as gate:
            result = PROBE.interruption_query(Path("unused"), Path("private"))
        gate.assert_called_once_with(Path("private"))
        self.assertIn(b"SET SELF PRIORITY MESSAGE\r\n", client.sent)
        self.assertEqual(client.sent.count(b"SPEAK\r\n"), 4)
        self.assertEqual(result["active_cancelled_message_id"], 2)
        self.assertEqual(result["queued_cancelled_message_id"], 3)
        self.assertEqual(result["recovery_completed_message_id"], 4)
        with patch.object(PROBE.socket, "socket", return_value=Client(data + frame(701, 3, 4))), patch.object(PROBE, "wait_for_p19_gate"):
            with self.assertRaisesRegex(ValueError, "unexpected SSIP data"):
                PROBE.interruption_query(Path("unused"), Path("private"))


MODULE_LOG = ("P19_MODEL_LOADED\nP19_START 1\nP19_RESULT 1 completed 25000 3\n"
              "P19_START 2\nP19_READY 2\nP19_STOP 2\nP19_RESULT 2 cancelled 10000 1\n"
              "P19_START 3\nP19_RESULT 3 completed 25000 3\n")


def daemon_group(frames):
    return "Command sent to output module: |SPEAK\n| (1)\n" + "".join(
        f"Got audio: eventually {n} bytes\n" for n in frames)


class InterruptionEvidenceTests(unittest.TestCase):
    def test_reviewed_daemon_startup_identity(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            path = root / "launcher.log"
            path.write_text("[test] speechd: Speech Dispatcher 0.12.1 starting\nnext line\n")
            self.assertEqual(PROBE.require_p19_dispatcher(root), "0.12.1")
            for text in ("", "Speech Dispatcher 0.12.2 starting\n",
                         "Speech Dispatcher 0.12.1 starting\nSpeech Dispatcher 0.12.1 starting\n"):
                path.write_text(text)
                with self.assertRaises(ValueError):
                    PROBE.require_p19_dispatcher(root)

    def test_exact_per_request_counts_and_model_reuse(self):
        daemon = daemon_group([10000, 10000, 5000]) + daemon_group([10000]) + daemon_group([10000, 10000, 5000])
        with patch.object(PROBE, "read_p19_logs", return_value=[MODULE_LOG, daemon]):
            result = PROBE.interruption_evidence(Path("unused"))
        self.assertEqual(result["model_loads"], 1)
        self.assertEqual(result["module_requests"], 3)
        self.assertEqual([r["pcm_bytes"] for r in result["requests"]], [25000, 10000, 25000])

    def test_reject_stale_pcm_or_requests_and_inconsistent_logs(self):
        good = daemon_group([10000, 10000, 5000]) + daemon_group([10000]) + daemon_group([10000, 10000, 5000])
        for module, daemon in ((MODULE_LOG, good + daemon_group([10000])),
                               (MODULE_LOG + "P19_MODEL_LOADED\n", good),
                               (MODULE_LOG.replace("P19_STOP 2\n", ""), good),
                               (MODULE_LOG, good.replace("5000", "4000", 1)),
                               (MODULE_LOG, good + "Discarding audio still coming from the synth\n"),
                               (MODULE_LOG, good + "Got audio: eventually 10000 bytes\n")):
            with patch.object(PROBE, "read_p19_logs", return_value=[module, daemon]):
                with self.assertRaises(ValueError):
                    PROBE.interruption_evidence(Path("unused"))

    def test_observe_gate_and_refuse_extra_active_frame(self):
        daemon = daemon_group([10000, 10000, 5000]) + daemon_group([10000])
        module = "P19_MODEL_LOADED\nP19_READY 2\n"
        with patch.object(PROBE, "read_p19_logs", return_value=[module, daemon]):
            PROBE.wait_for_p19_gate(Path("unused"))
        with patch.object(PROBE, "read_p19_logs", return_value=[module, daemon + "Got audio: eventually 10000 bytes\n"]):
            with self.assertRaisesRegex(ValueError, "escaped"):
                PROBE.wait_for_p19_gate(Path("unused"))

    def test_private_log_size_is_bounded(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "logs").mkdir()
            (root / "logs/qualification-piper.log").write_text("wide log")
            (root / "logs/speech-dispatcher.log").write_text("wide log")
            with patch.object(PROBE, "MAX_P19_LOG_BYTES", 4):
                with self.assertRaisesRegex(ValueError, "exceeds"):
                    PROBE.read_p19_logs(root)
