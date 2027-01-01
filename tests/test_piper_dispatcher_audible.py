"""Offline P21 protocol evidence; no audio server or actual playback."""
import io
from pathlib import Path
import socket
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from test_piper_dispatcher_handshake import PROBE
from test_piper_dispatcher_async import module_result, COMPLETE, CLEAR, DISCARD
from test_piper_dispatcher_interruption import frame, daemon_group


class AudibleEvidenceTests(unittest.TestCase):
    def evidence(self, module, daemon, launcher=""):
        with patch.object(PROBE, "read_p19_logs", return_value=[module, daemon]), \
                patch.object(PROBE, "read_p19_log", return_value=launcher):
            return PROBE.audible_evidence(Path("unused"))

    def specimen(self, middle, middle_daemon):
        return ("P20_MODEL_LOADED\n" + module_result(1, COMPLETE) + middle + module_result(3, COMPLETE),
                "Using pulse audio output method\n" + daemon_group(COMPLETE) + middle_daemon + daemon_group(COMPLETE))

    def test_module_stop_and_discard_during_playback(self):
        module, daemon = self.specimen(module_result(2, [10000, 10000], True, 25000),
                                      daemon_group([10000]) + DISCARD + CLEAR)
        result = self.evidence(module, daemon)
        self.assertEqual(result["module_requests"], 3)
        self.assertEqual(result["requests"][1]["outcome"], "cancelled")
        self.assertEqual(result["requests"][1]["dispatcher_discarded_frames"], 1)

    def test_queue_stop_when_native_synthesis_already_completed(self):
        module, daemon = self.specimen(module_result(2, COMPLETE),
                                      daemon_group(COMPLETE) + "module is already done, stop speak_queue directly\n" + CLEAR)
        result = self.evidence(module, daemon)
        self.assertEqual(result["requests"][1]["outcome"], "completed")
        self.assertTrue(result["requests"][1]["queue_clear_logged"])
        self.assertIsNone(result["requests"][1]["stop_to_module_terminal_seconds"])
        # A terminal event already in transit is also allowed by reviewed 0.12.1.
        late = daemon.replace("module is already done, stop speak_queue directly",
                              "we sent STOP too late, now tell the speak queue")
        self.assertEqual(self.evidence(module, late)["module_requests"], 3)

    def test_no_false_pass_with_audio_error_wrong_backend_or_no_queue_clear(self):
        module, daemon = self.specimen(module_result(2, COMPLETE),
                                      daemon_group(COMPLETE) + "module is already done, stop speak_queue directly\n" + CLEAR)
        for bad in (daemon.replace("Using pulse audio output method", "Using alsa audio output method"),
                    daemon.replace(CLEAR, ""),
                    daemon.replace("module is already done, stop speak_queue directly", ""),
                    daemon + "Pulse ERROR: failed\n",
                    daemon + "Got audio: eventually 10000 bytes\n"):
            with self.assertRaises(ValueError):
                self.evidence(module, bad)
        with self.assertRaises(ValueError):
            self.evidence(module, daemon, "pa_simple_new() failed")
        module, daemon = self.specimen(module_result(2, [], True), daemon_group([]) + CLEAR)
        with self.assertRaises(ValueError):
            self.evidence(module, daemon)


class AudibleClientTests(unittest.TestCase):
    def test_stream_observation_requires_daemon_pcm_and_own_pulse_stream(self):
        process = SimpleNamespace(pid=1234, poll=lambda: None)
        root = Path("unused")
        route, env = {"sink_index": 42}, {}
        with patch.object(PROBE, "read_p19_logs", side_effect=[
                ["", daemon_group([])], ["", daemon_group([10000])], ["", daemon_group([10000])]]), \
                patch.object(PROBE.AUDIO_ROUTE, "require_stream", side_effect=[None, 8]) as audio, \
                patch.object(PROBE.time, "sleep"):
            self.assertEqual(PROBE.wait_for_p21_stream(process, root, env, route, 1), 8)
            self.assertEqual(audio.call_count, 2)
            self.assertEqual(audio.call_args.args, (env, route, 1234))
            self.assertIsNone(audio.call_args.kwargs["observe"])
            self.assertTrue(audio.call_args.kwargs["allow_initial_pending"])
            self.assertGreater(audio.call_args.kwargs["timeout"], 0)
            self.assertLessEqual(audio.call_args.kwargs["timeout"], 3)

    def test_three_messages_automatic_cancellation_and_recovery(self):
        data = frame(216) + frame(202) + frame(220) * 3
        for n in range(1, 4):
            data += frame(230) + frame(225, n) + frame(701, n, 4)
            data += frame(213) + frame(703, n, 4) if n == 2 else frame(702, n, 4)

        class Stream(io.BytesIO):
            def peek(self, _):
                if self.read(1):
                    return b"extra"
                raise socket.timeout()

        class Client:
            def __init__(self, content):
                self.stream, self.sent = Stream(content), []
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

        proc = SimpleNamespace(pid=1234)
        client = Client(data)
        with patch.object(PROBE.socket, "socket", return_value=client), \
                patch.object(PROBE, "wait_for_p21_stream", side_effect=[8, 8, 8]) as wait, \
                patch.object(PROBE.AUDIO_ROUTE, "require_stream", return_value=8) as strict, \
                patch.object(PROBE.time, "sleep") as sleep:
            result = PROBE.audible_query(proc, Path("unused"), Path("private"), {}, {})
        self.assertEqual([r["outcome"] for r in result["requests"]], ["completed", "cancelled", "completed"])
        self.assertEqual([r["pulse_stream_index"] for r in result["requests"]], [8, 8, 8])
        self.assertEqual(client.sent.count(b"CANCEL SELF\r\n"), 1)
        self.assertEqual([c.args[-1] for c in wait.call_args_list], [1, 2, 3])
        strict.assert_called_once_with({}, {}, 1234, observe=None)
        self.assertEqual([c.args[0] for c in sleep.call_args_list],
                         [PROBE.P21_LISTEN_SECONDS, PROBE.P21_PLAY_SECONDS, PROBE.P21_LISTEN_SECONDS])
        for bad in (data + frame(703, 2, 4), data.replace(frame(703, 2, 4), frame(702, 2, 4))):
            with patch.object(PROBE.socket, "socket", return_value=Client(bad)), \
                    patch.object(PROBE, "wait_for_p21_stream", return_value=8), \
                    patch.object(PROBE.AUDIO_ROUTE, "require_stream", return_value=8), patch.object(PROBE.time, "sleep"):
                with self.assertRaises(ValueError):
                    PROBE.audible_query(proc, Path("unused"), Path("private"), {}, {})
        with patch.object(PROBE.socket, "socket", return_value=Client(data)), \
                patch.object(PROBE, "wait_for_p21_stream", return_value=8), \
                patch.object(PROBE.AUDIO_ROUTE, "require_stream", return_value=None), patch.object(PROBE.time, "sleep"):
            with self.assertRaisesRegex(ValueError, "stream changed"):
                PROBE.audible_query(proc, Path("unused"), Path("private"), {}, {})
