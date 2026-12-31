"""P20 ungated worker, protocol and evidence regression tests."""
import contextlib
import io
import os
from pathlib import Path
import socket
import threading
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from test_piper_dispatcher_handshake import MODULE, PROBE
from test_piper_dispatcher_interruption import frame, daemon_group
from test_piper_engine import MODULE as ENGINE


class AsyncModuleTests(unittest.TestCase):
    def test_exact_long_text_and_reviewed_marks(self):
        self.assertEqual(MODULE.P20_LONG_TEXT, PROBE.P20_LONG_TEXT)
        sentences = MODULE.P20_LONG_TEXT.split(". ")
        marked = "".join(f'{s}.<mark name="__spd_{i}"/> '
                         for i, s in enumerate(sentences[:-1])) + sentences[-1]
        for good in (MODULE.P20_LONG_TEXT, "<speak>" + marked + "</speak>",
                     "<speak>" + MODULE.P20_LONG_TEXT + "</speak>"):
            self.assertTrue(MODULE.read_fixed_message(io.StringIO(good + "\n.\n"), MODULE.P20_LONG_TEXT))
        for bad in (marked, "<speak>" + marked.replace("__spd_0", "__spd_9") + "</speak>",
                    "<speak>" + marked.replace('name=', 'id=') + "</speak>",
                    "<speak>" + marked.replace("sentence", "text", 1) + "</speak>",
                    "<speak>" + marked + "<mark name=\"__spd_5\"/></speak>",
                    MODULE.PCM_TEST_TEXT):
            with contextlib.redirect_stderr(io.StringIO()):
                self.assertFalse(MODULE.read_fixed_message(io.StringIO(bad + "\n.\n"), MODULE.P20_LONG_TEXT))
        self.assertLessEqual(len("<speak>" + marked + "</speak>"), 512)

    def test_independent_pipe_stop_during_generation_and_frame_write_then_reuse(self):
        # Only the fake generator/writer is paused by the test. The module
        # itself contains no STOP gate and must receive STOP while both are busy.
        entered = threading.Event()
        release_native = threading.Event()
        writing = threading.Event()
        release_write = threading.Event()
        calls, loads, frames, errors = [], [], [], []
        chunk = SimpleNamespace(sample_rate=22050, sample_width=2, sample_channels=1,
                                audio_int16_bytes=b"\x01\x00" * 12500)

        def synthesize(text):
            calls.append(text)
            if len(calls) == 2:
                entered.set()
                if not release_native.wait(3):
                    raise RuntimeError("test generator release timed out")
            yield chunk
            if len(calls) == 4:
                yield chunk

        def load():
            loads.append(True)
            return SimpleNamespace(config=SimpleNamespace(sample_rate=22050), synthesize=synthesize)

        def emit(pcm):
            frames.append((len(calls), len(pcm)))
            if len(calls) == 4:
                writing.set()
                if not release_write.wait(3):
                    raise RuntimeError("test writer release timed out")

        def wait_for(output, value):
            deadline = time.monotonic() + 2
            while time.monotonic() < deadline:
                if value in output.getvalue():
                    return
                time.sleep(0.002)
            self.fail(f"missing {value}; output: {output.getvalue()}")

        read, write = os.pipe()
        out, log = io.StringIO(), io.StringIO()
        with os.fdopen(read, "r") as stream, os.fdopen(write, "w", buffering=1) as commands:
            def module():
                try:
                    MODULE.serve(stream, load, ENGINE.PersistentPiperEngine, emit,
                                 async_interruption_test=True)
                except Exception as exc:
                    errors.append(exc)

            def speak(text):
                commands.write("SPEAK\n" + text + "\n.\n")

            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(log):
                worker = threading.Thread(target=module, daemon=True)
                worker.start()
                try:
                    commands.write("INIT\nAUDIO\naudio_output_method=server\n.\n")
                    wait_for(out, "203 OK AUDIO INITIALIZED")
                    speak(MODULE.PCM_TEST_TEXT)
                    wait_for(log, "P20_RESULT 1 completed 25000 3 25000 -")
                    speak(MODULE.P20_LONG_TEXT)
                    self.assertTrue(entered.wait(2))
                    commands.write("STOP\n")
                    wait_for(log, "P20_STOP 2\n")
                    self.assertNotIn("P20_RESULT 2", log.getvalue())
                    release_native.set()
                    wait_for(log, "P20_RESULT 2 cancelled 0 0 0 ")
                    speak(MODULE.PCM_TEST_TEXT)
                    wait_for(log, "P20_RESULT 3 completed 25000 3 25000 -")
                    speak(MODULE.P20_LONG_TEXT)
                    self.assertTrue(writing.wait(2))
                    commands.write("STOP\n")
                    wait_for(log, "P20_STOP 4\n")
                    self.assertNotIn("P20_RESULT 4", log.getvalue())
                    release_write.set()
                    wait_for(log, "P20_RESULT 4 cancelled 10000 1 25000 ")
                    speak(MODULE.PCM_TEST_TEXT)
                    wait_for(log, "P20_RESULT 5 completed 25000 3 25000 -")
                    commands.write("QUIT\n")
                finally:
                    release_native.set()
                    release_write.set()
                    commands.close()
                    worker.join(4)
        self.assertFalse(worker.is_alive())
        self.assertFalse(errors, errors)
        self.assertEqual(loads, [True])
        self.assertEqual(calls, [MODULE.PCM_TEST_TEXT, MODULE.P20_LONG_TEXT,
                                MODULE.PCM_TEST_TEXT, MODULE.P20_LONG_TEXT, MODULE.PCM_TEST_TEXT])
        self.assertEqual(frames, [(1, 10000), (1, 10000), (1, 5000),
                                  (3, 10000), (3, 10000), (3, 5000), (4, 10000),
                                  (5, 10000), (5, 10000), (5, 5000)])
        self.assertEqual([line for line in out.getvalue().splitlines() if line.startswith("70")],
                         ["701 BEGIN", "702 END", "701 BEGIN", "703 STOP",
                          "701 BEGIN", "702 END", "701 BEGIN", "703 STOP",
                          "701 BEGIN", "702 END"])
        self.assertIn("210 OK QUIT", out.getvalue())

    def test_no_worker_gate_during_normal_long_synthesis(self):
        # In the absence of STOP, even the longer cancellation specimen must
        # finish normally; the client must refuse to qualify a missed window.
        calls = []
        chunk = SimpleNamespace(sample_rate=22050, sample_width=2, sample_channels=1,
                                audio_int16_bytes=b"\x01\x00" * 6000)
        voice = SimpleNamespace(synthesize=lambda _: iter([chunk, chunk]))
        out, log = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(log):
            state = MODULE.AsyncQualification(ENGINE.PersistentPiperEngine(voice), calls.append)
            state.number = 1
            state.start(MODULE.P20_LONG_TEXT)
            state.worker.join(2)
            self.assertFalse(state.worker.is_alive())
            self.assertTrue(state.idle())
        self.assertEqual([len(x) for x in calls], [10000, 2000, 10000, 2000])
        self.assertIn("P20_RESULT 2 completed 24000 4 24000 -", log.getvalue())
        self.assertIn("702 END", out.getvalue())

    def test_worker_failure_is_fatal_not_a_false_terminal_event(self):
        def fail(*_):
            raise RuntimeError("synthetic failure")
        fatal = []
        out, log = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(log):
            state = MODULE.AsyncQualification(SimpleNamespace(synthesize=fail), fail, fatal.append)
            state.start(MODULE.PCM_TEST_TEXT)
            state.worker.join(2)
            self.assertFalse(state.worker.is_alive())
            self.assertFalse(state.idle())
        self.assertEqual(fatal, [1])
        self.assertIn("P20_ERROR RuntimeError: synthetic failure", log.getvalue())
        self.assertNotIn("P20_RESULT", log.getvalue())
        self.assertNotIn("702 END", out.getvalue())
        self.assertNotIn("703 STOP", out.getvalue())


def module_result(number, frames, cancelled=False, engine=None):
    outcome = "cancelled" if cancelled else "completed"
    latency = "1000000" if cancelled else "-"
    return (f"P20_START {number}\nP20_ENTER {number}\n"
            + "".join(f"P20_FRAME {number} {n}\n" for n in frames)
            + (f"P20_STOP {number}\n" if cancelled else "")
            + f"P20_RESULT {number} {outcome} {sum(frames)} {len(frames)} "
              f"{sum(frames) if engine is None else engine} {latency}\n")


COMPLETE = [10000, 10000, 5000]
MODULE_LOG = ("P20_MODEL_LOADED\n" + module_result(1, COMPLETE)
              + module_result(2, [], True) + module_result(3, COMPLETE)
              + module_result(4, [10000, 10000], True, 25000) + module_result(5, COMPLETE))
DISCARD = "Discarding audio still coming from the synth\n"
CLEAR = "Clearing playback queue.\n"
DAEMON_LOG = (daemon_group(COMPLETE) + daemon_group([]) + CLEAR
              + daemon_group(COMPLETE) + daemon_group([10000]) + DISCARD + CLEAR
              + daemon_group(COMPLETE))


class AsyncEvidenceTests(unittest.TestCase):
    def check(self, module, daemon):
        with patch.object(PROBE, "read_p19_logs", return_value=[module, daemon]):
            return PROBE.async_interruption_evidence(Path("unused"))

    def test_exact_frame_accounting_and_distinct_stages(self):
        result = self.check(MODULE_LOG, DAEMON_LOG)
        self.assertEqual(result["model_loads"], 1)
        self.assertEqual(result["module_requests"], 5)
        early, late = result["requests"][1], result["requests"][3]
        self.assertEqual(early["module_frames"], 0)
        self.assertEqual(early["dispatcher_decoded_bytes"], 0)
        self.assertEqual(late["dispatcher_decoded_bytes"], 10000)
        self.assertEqual(late["module_pcm_bytes"], 20000)
        self.assertEqual(late["engine_chunk_bytes"], 25000)
        self.assertEqual(late["dispatcher_discarded_frames"], 1)
        self.assertEqual(late["stop_to_module_terminal_seconds"], 0.001)
        no_discard = DAEMON_LOG.replace(DISCARD, "Got audio: eventually 10000 bytes\n")
        self.assertEqual(self.check(MODULE_LOG, no_discard)["requests"][3]["dispatcher_discarded_frames"], 0)

    def test_reject_missing_stop_stale_pcm_wrong_stage_or_coverage(self):
        for module, daemon in (
            (MODULE_LOG.replace("P20_STOP 2\n", ""), DAEMON_LOG),
            (MODULE_LOG.replace("P20_STOP 4\n", "P20_STOP 4\nP20_FRAME 4 2\n"), DAEMON_LOG),
            (MODULE_LOG + "P20_START 6\n", DAEMON_LOG),
            (MODULE_LOG.replace("P20_MODEL_LOADED\n", "P20_MODEL_LOADED\nP20_MODEL_LOADED\n"), DAEMON_LOG),
            (MODULE_LOG.replace("P20_RESULT 4 cancelled", "P20_RESULT 4 completed"), DAEMON_LOG),
            (MODULE_LOG.replace("1000000", "6000000000"), DAEMON_LOG),
            (MODULE_LOG, DAEMON_LOG.replace(DISCARD, "")),
            (MODULE_LOG, DAEMON_LOG.replace(DISCARD, DISCARD * 2)),
            (MODULE_LOG, DAEMON_LOG.replace(CLEAR, "", 1)),
            (MODULE_LOG, DAEMON_LOG.replace("5000 bytes", "4000 bytes", 1)),
            (MODULE_LOG, DAEMON_LOG + "Got audio: eventually 10000 bytes\n"),
            (MODULE_LOG, DAEMON_LOG + daemon_group([])),
            (MODULE_LOG, DAEMON_LOG.replace("Got audio: eventually 10000 bytes\n" + DISCARD,
                                           DISCARD + "Got audio: eventually 10000 bytes\n")),
            (MODULE_LOG.replace(module_result(2, [], True), module_result(2, [10000], True)),
             DAEMON_LOG.replace(daemon_group([]), daemon_group([10000]), 1)),
            (MODULE_LOG, DAEMON_LOG.replace("Got audio: eventually 10000 bytes\n" + DISCARD,
                                           DISCARD * 2)),
        ):
            with self.subTest(module=module[-100:], daemon=daemon[-100:]):
                with self.assertRaises(ValueError):
                    self.check(module, daemon)

    def test_stage_wait_observes_progress_without_gate(self):
        root = Path("unused")
        with patch.object(PROBE, "read_p19_logs", return_value=[
                "P20_START 2\nP20_ENTER 2\n", daemon_group(COMPLETE) + daemon_group([])]):
            PROBE.wait_for_p20_stage(root, 2, False)
        with patch.object(PROBE, "read_p19_logs", return_value=[
                "P20_START 2\nP20_ENTER 2\nP20_FRAME 2 10000\n",
                daemon_group(COMPLETE) + daemon_group([10000])]):
            PROBE.wait_for_p20_stage(root, 2, True)
            with self.assertRaisesRegex(ValueError, "missed"):
                PROBE.wait_for_p20_stage(root, 2, False)
        with patch.object(PROBE, "read_p19_logs", return_value=[MODULE_LOG, DAEMON_LOG]):
            with self.assertRaisesRegex(ValueError, "finished"):
                PROBE.wait_for_p20_stage(root, 2, False)


class AsyncClientTests(unittest.TestCase):
    def test_five_message_lifecycle_two_cancellations_and_quiet(self):
        data = frame(216) + frame(202) + frame(220) * 3
        for n in range(1, 6):
            data += frame(230) + frame(225, n) + frame(701, n, 4)
            data += (frame(213) + frame(703, n, 4) if n == 2 else
                     frame(703, n, 4) + frame(213) if n == 4 else frame(702, n, 4))

        class Stream(io.BytesIO):
            def peek(self, _):
                if self.read(1):
                    return b"extra"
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
        with patch.object(PROBE.socket, "socket", return_value=client), patch.object(PROBE, "wait_for_p20_stage") as stage:
            result = PROBE.async_interruption_query(Path("unused"), Path("private"))
        self.assertEqual([r["message_id"] for r in result["requests"]], [1, 2, 3, 4, 5])
        self.assertEqual([r.get("stage") for r in result["requests"]],
                         [None, "before_pcm", None, "after_decoded_pcm", None])
        self.assertEqual(client.sent.count(b"CANCEL SELF\r\n"), 2)
        self.assertEqual(client.sent.count(PROBE.P20_LONG_TEXT.encode() + b"\r\n.\r\n"), 2)
        self.assertEqual([call.kwargs["after_pcm"] for call in stage.call_args_list], [False, True])
        for invalid in (data + frame(703, 4, 4), data.replace(frame(703, 2, 4), frame(702, 2, 4)),
                        data.replace(frame(703, 4, 4), frame(703, 2, 4))):
            with patch.object(PROBE.socket, "socket", return_value=Client(invalid)), patch.object(PROBE, "wait_for_p20_stage"):
                with self.assertRaises(ValueError):
                    PROBE.async_interruption_query(Path("unused"), Path("private"))
