"""P24 rate-aware independent STOP worker, protocol, route and evidence tests."""
import contextlib
import io
import json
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
from test_piper_dispatcher_async import module_result, CLEAR, DISCARD
from test_piper_dispatcher_rate import RateVoice, fake_piper, INIT, SPEAK, set_rate
from test_piper_engine import MODULE as ENGINE
import test_piper_dispatcher_reliability as reliability

RATES = (0, -100, 100, -100, 100, 0)


class RateWorkerTests(unittest.TestCase):
    def test_real_command_pipe_stop_during_nondefault_pcm_and_recovery(self):
        self.assertEqual(MODULE.P24_RATES, RATES)
        voice = RateVoice()
        loads, emitted, errors = [], [], []
        frame_claimed, release = threading.Event(), threading.Event()
        out, log = io.StringIO(), io.StringIO()

        def load():
            loads.append(True)
            return voice

        def emit(pcm):
            emitted.append((len(voice.calls), len(pcm)))
            if len(voice.calls) == 4:
                frame_claimed.set()
                if not release.wait(3):
                    raise RuntimeError("test writer release timed out")

        def wait_for(predicate):
            deadline = time.monotonic() + 3
            while time.monotonic() < deadline:
                if predicate():
                    return
                if errors:
                    self.fail(str(errors))
                time.sleep(0.002)
            self.fail("missing expected worker event")

        read, write = os.pipe()
        with os.fdopen(read, "r") as stream, os.fdopen(write, "w", buffering=1) as commands, \
                fake_piper(), contextlib.redirect_stdout(out), contextlib.redirect_stderr(log):
            def run():
                try:
                    MODULE.serve(stream, load, ENGINE.PersistentPiperEngine, emit, async_rate_test=True)
                except Exception as exc:
                    errors.append(exc)
            worker = threading.Thread(target=run, daemon=True)
            worker.start()
            try:
                commands.write(INIT)
                complete = 0
                for number, rate in enumerate(RATES, 1):
                    text = MODULE.P20_LONG_TEXT if number == 4 else MODULE.PCM_TEST_TEXT
                    commands.write(set_rate(rate) + "SPEAK\n" + text + "\n.\n")
                    if number == 4:
                        self.assertTrue(frame_claimed.wait(3))
                        commands.write("STOP\n")
                        wait_for(lambda: "P20_STOP 4\n" in log.getvalue())
                        # STOP was read while the writer was blocked.
                        release.set()
                        wait_for(lambda: "703 STOP" in out.getvalue())
                    else:
                        complete += 1
                        wait_for(lambda: out.getvalue().count("702 END") == complete)
                commands.write("QUIT\n")
                worker.join(3)
                self.assertFalse(worker.is_alive())
            finally:
                release.set()
            self.assertFalse(errors)
        self.assertEqual(len(loads), 1)
        self.assertEqual([len([p for n, p in emitted if n == i]) for i in range(1, 7)], [2, 4, 1, 1, 1, 2])
        self.assertEqual([kw.get("syn_config").length_scale if kw else voice.config.length_scale
                          for _, kw in voice.calls], [1.25, 2.5, 0.625, 2.5, 0.625, 1.25])
        self.assertEqual(voice.calls[3][0], MODULE.P20_LONG_TEXT)
        self.assertEqual(voice.calls[-1][1], {})
        self.assertEqual(voice.config.length_scale, 1.25)
        self.assertIn("P20_RESULT 4 cancelled 10000 1", log.getvalue())
        self.assertIn("P24_SCALE 4 2.5", log.getvalue())
        self.assertEqual(out.getvalue().count("703 STOP"), 1)
        self.assertEqual(out.getvalue().count("702 END"), 5)

    def test_fresh_rate_and_exact_mode_required(self):
        for commands in (SPEAK, set_rate(-100) + SPEAK, set_rate(0) + set_rate(0),
                         set_rate(101), set_rate("0.0")):
            with self.subTest(commands=commands), fake_piper(), \
                    contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()), \
                    self.assertRaises(ValueError):
                MODULE.serve(io.StringIO(INIT + commands), RateVoice,
                             ENGINE.PersistentPiperEngine, lambda _: None, async_rate_test=True)
        with contextlib.redirect_stdout(io.StringIO()), self.assertRaises(ValueError):
            MODULE.serve(io.StringIO("INIT\n"), RateVoice, ENGINE.PersistentPiperEngine,
                         rate_test=True, async_rate_test=True)

    def test_worker_rejects_rate_outside_p24_or_wrong_expected_value(self):
        with contextlib.redirect_stderr(io.StringIO()):
            old = MODULE.AsyncQualification(ENGINE.PersistentPiperEngine(RateVoice()), lambda _: None)
            new = MODULE.AsyncQualification(ENGINE.PersistentPiperEngine(RateVoice()), lambda _: None, rate_mode=True)
        with self.assertRaisesRegex(ValueError, "outside P24"):
            old.start(MODULE.PCM_TEST_TEXT, rate=0)
        for rate in (None, True, 100, -100):
            with self.subTest(rate=rate), self.assertRaisesRegex(ValueError, "per-request rate"):
                new.start(MODULE.PCM_TEST_TEXT, rate=rate)


class RateInterruptionEvidenceTests(unittest.TestCase):
    def specimen(self, completed_audio=False, counts=(2, 4, 1, 2, 1, 2)):
        module, daemon = "P20_MODEL_LOADED\n", "Using pulse audio output method\n"
        for number, (rate, count) in enumerate(zip(RATES, counts), 1):
            multiplier = 2.0 ** (-rate / 100.0)
            module += (f"P24_SET {number} {rate}\nP24_START {number} {rate} {multiplier}\n"
                       f"P24_SCALE {number} {multiplier}\n")
            frames = [10000] * count
            if number == 4:
                if completed_audio:
                    module += module_result(number, frames)
                    daemon += daemon_group(frames) + "module is already done, stop speak_queue directly\n" + CLEAR
                else:
                    module += module_result(number, frames, True, 40000)
                    daemon += daemon_group(frames[:-1]) + DISCARD + CLEAR
            else:
                module += module_result(number, frames)
                daemon += daemon_group(frames)
        return module, daemon

    def evidence(self, module, daemon, audible=False):
        with patch.object(PROBE, "read_p19_logs", return_value=[module, daemon]), \
                patch.object(PROBE, "read_p19_log", return_value=""):
            if audible:
                return PROBE.audible_evidence(Path("unused"), rate_async=True)
            return PROBE.async_interruption_evidence(Path("unused"), rate_async=True)

    def test_native_cancel_rate_frame_accounting_and_fast_reset_recovery(self):
        result = self.evidence(*self.specimen())
        self.assertEqual(result["module_requests"], 6)
        self.assertTrue(result["duration_order_verified"])
        self.assertEqual([r["rate"] for r in result["requests"]], list(RATES))
        stop = result["requests"][3]
        self.assertEqual((stop["outcome"], stop["dispatcher_decoded_bytes"], stop["dispatcher_discarded_frames"]),
                         ("cancelled", 10000, 1))
        self.assertTrue(stop["queue_clear_logged"])
        self.assertAlmostEqual(stop["dispatcher_decoded_duration_seconds"], 10000 / 44100, places=5)
        self.assertEqual([r["effective_length_scale"] for r in result["requests"]], [1, 2, 0.5, 2, 0.5, 1])

    def test_audible_daemon_side_cancel_when_synthesis_already_finished(self):
        module, daemon = self.specimen(completed_audio=True)
        result = self.evidence(module, daemon, audible=True)
        self.assertEqual(result["requests"][3]["outcome"], "completed")
        self.assertTrue(result["requests"][3]["queue_clear_logged"])
        with self.assertRaises(ValueError):
            self.evidence(module, daemon)  # Silent run must show module STOP, not just queue stop.
        with self.assertRaises(ValueError):
            self.evidence(module, daemon.replace("module is already done, stop speak_queue directly", ""), audible=True)
        with self.assertRaises(ValueError):
            self.evidence(module, daemon.replace("Using pulse audio output method", ""), audible=True)

    def test_reject_wrong_rates_missing_scale_and_stale_pcm(self):
        module, daemon = self.specimen()
        for bad in (module.replace("P24_SET 4 -100", "P24_SET 4 0"),
                    module.replace("P24_SCALE 4 2.0", "P24_SCALE 4 1.0"),
                    module.replace("P24_START 5 100 0.5\n", ""),
                    module + "P24_SET 7 0\n",
                    module.replace("P20_STOP 4\n", "P20_STOP 4\nP20_FRAME 4 2\n")):
            with self.subTest(bad=bad[-100:]), self.assertRaises(ValueError):
                self.evidence(bad, daemon)
        for bad in (daemon.replace(CLEAR, ""), daemon.replace(DISCARD, ""),
                    daemon.replace(daemon_group([10000]) + DISCARD, daemon_group([]) + DISCARD * 2),
                    daemon + "Got audio: eventually 10000 bytes\n"):
            with self.assertRaises(ValueError):
                self.evidence(module, bad)

    def test_refuse_wrong_duration_after_cancel_and_reset(self):
        for counts in ((2, 4, 1, 2, 2, 2), (2, 4, 1, 2, 1, 4), (2, 2, 1, 2, 1, 2)):
            with self.subTest(counts=counts), self.assertRaisesRegex(ValueError, "duration"):
                self.evidence(*self.specimen(counts=counts))


class RateInterruptionClientTests(unittest.TestCase):
    def data(self):
        data = frame(216) + frame(202) + frame(220) * 3
        for number, rate in enumerate(RATES, 1):
            data += frame(203) + frame(251, rate) + frame(230) + frame(225, number) + frame(701, number, 7)
            data += (frame(213) + frame(703, number, 7)) if number == 4 else frame(702, number, 7)
        return data

    def client(self, data=None):
        class Stream(io.BytesIO):
            def peek(self, _):
                if self.read(1):
                    return b"extra"
                raise socket.timeout()
        class Client:
            def __init__(self, content):
                self.sent, self.stream = [], Stream(content)
            def __enter__(self):
                return self
            def __exit__(self, *_):
                pass
            def settimeout(self, _):
                pass
            def connect(self, _):
                pass
            def sendall(self, command):
                self.sent.append(command)
            def makefile(self, _):
                return self.stream
        return Client(self.data() if data is None else data)

    def test_silent_sets_each_rate_and_cancels_after_independently_decoded_pcm(self):
        client = self.client()
        with patch.object(PROBE.socket, "socket", return_value=client), \
                patch.object(PROBE, "wait_for_p20_stage") as wait, \
                patch.object(PROBE, "wait_for_p21_stream") as audio:
            result = PROBE.rate_interruption_query(Path("endpoint"), Path("root"))
        wait.assert_called_once_with(Path("root"), 4, after_pcm=True)
        audio.assert_not_called()
        self.assertEqual([r["rate"] for r in result["requests"]], list(RATES))
        self.assertEqual(result["requests"][3]["outcome"], "cancelled")
        self.assertEqual(client.sent.count(b"CANCEL SELF\r\n"), 1)
        self.assertEqual(client.sent.count(b"GET RATE\r\n"), 6)

    def test_audible_verifies_each_stream_and_strict_before_cancel(self):
        client = self.client()
        proc, trace = SimpleNamespace(pid=1234), PROBE.StreamTrace()
        env, route = {}, reliability.EXPECTED_ROUTE
        with patch.object(PROBE.socket, "socket", return_value=client), \
                patch.object(PROBE, "wait_for_p21_stream", return_value=8) as audio, \
                patch.object(PROBE.AUDIO_ROUTE, "require_stream", return_value=8) as strict, \
                patch.object(PROBE, "wait_for_p20_stage") as silent, patch.object(PROBE.time, "sleep") as sleep:
            result = PROBE.rate_interruption_query(Path("endpoint"), Path("root"), proc=proc,
                                                   env=env, route=route, trace=trace)
        self.assertEqual([c.args[-1] for c in audio.call_args_list], list(range(1, 7)))
        self.assertEqual([r["pulse_stream_index"] for r in result["requests"]], [8]*6)
        self.assertEqual(strict.call_args.args, (env, route, proc.pid))
        self.assertEqual(set(strict.call_args.kwargs), {"observe"})
        silent.assert_not_called()
        self.assertEqual(sleep.call_count, 6)
        self.assertEqual(result["requests"][3]["stage"], "audible_playback")

    def test_changed_or_muted_stream_refuses_before_cancellation(self):
        for changed in (9, None, ValueError("Private stream muted")):
            client = self.client()
            with patch.object(PROBE.socket, "socket", return_value=client), \
                    patch.object(PROBE, "wait_for_p21_stream", return_value=8), \
                    patch.object(PROBE.AUDIO_ROUTE, "require_stream",
                                 side_effect=[changed]), patch.object(PROBE.time, "sleep"):
                with self.assertRaises(ValueError):
                    PROBE.rate_interruption_query(Path("endpoint"), Path("root"),
                                                 proc=SimpleNamespace(pid=1234), env={}, route={})
            self.assertNotIn(b"CANCEL SELF\r\n", client.sent)

    def test_rate_readback_and_wrong_cancel_identity_refuse(self):
        for bad in (self.data().replace(frame(251, -100), frame(251, 0), 1),
                    self.data().replace(frame(703, 4, 7), frame(703, 3, 7))):
            with patch.object(PROBE.socket, "socket", return_value=self.client(bad)), \
                    patch.object(PROBE, "wait_for_p20_stage"), self.assertRaises(ValueError):
                PROBE.rate_interruption_query(Path("endpoint"), Path("root"))


class RateInterruptionIntegrationTests(unittest.TestCase):
    def test_silent_and_audible_mode_stage_correct_private_config_and_cleanup(self):
        for audible in (False, True):
            fixture = reliability.QualificationIntegrationTests()
            route = reliability.EXPECTED_ROUTE
            with self.subTest(audible=audible), fixture.isolated([route, route] if audible else []) as (
                    spawn, stop, gone, snapshot), \
                    patch.object(PROBE, "rate_interruption_query", return_value={}) as query, \
                    patch.object(PROBE, "audible_evidence", return_value={}) as audio_check, \
                    patch.object(PROBE, "async_interruption_evidence", return_value={}) as silent_check:
                options = {"rate_audio_sink": reliability.SINK} if audible else {"rate_interruption_test": True}
                output = PROBE.qualify(Path("unused"), **options)
                root = spawn.call_args.kwargs["cwd"]
                config = json.loads((root / "config/modules/qualification-piper.json").read_text())
                self.assertEqual(set(config), {"verified_model", "engine", "async_rate_test"})
                self.assertTrue(config["async_rate_test"])
                daemon = (root / "config/speechd.conf").read_text()
                if audible:
                    self.assertIn('AudioOutputMethod "pulse"', daemon)
                    self.assertIn(reliability.SINK, daemon)
                    audio_check.assert_called_once_with(root, rate_async=True)
                    silent_check.assert_not_called()
                    self.assertTrue(output["audio_route_unchanged_at_readback"])
                    gone.assert_called_once()
                else:
                    self.assertIn('AudioALSADevice "qualification_null"', daemon)
                    silent_check.assert_called_once_with(root, rate_async=True)
                    audio_check.assert_not_called()
                    snapshot.assert_not_called()
                    gone.assert_not_called()
                self.assertTrue(output["rate_specific_interruption_tested"])
                self.assertFalse(output["activation_authorized"])
                self.assertFalse(output["audible_playback_tested"])
                stop.assert_called_once()
                query.assert_called_once()

    def test_p24_modes_mutually_exclusive(self):
        for options in ({"rate_interruption_test": True, "rate_audio_sink": "sink"},
                        {"rate_audio_sink": "sink", "audio_sink": "sink"},
                        {"rate_interruption_test": True, "rate_test": True}):
            with self.assertRaisesRegex(PROBE.INFERENCE.InferenceError, "Select one qualification mode"):
                PROBE.qualify(Path("unused"), **options)
