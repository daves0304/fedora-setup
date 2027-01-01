"""P26 combined rate/volume in the independent STOP worker and private modes."""
import contextlib
import io
import json
import os
from pathlib import Path
import struct
import threading
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from test_piper_dispatcher_handshake import MODULE, PROBE
from test_piper_dispatcher_interruption import frame, daemon_group
from test_piper_dispatcher_async import CLEAR, DISCARD
from test_piper_dispatcher_rate import INIT, SPEAK
from test_piper_dispatcher_volume import fake_piper
from test_piper_engine import MODULE as ENGINE
import test_piper_dispatcher_rate_interruption as rate_helpers
import test_piper_dispatcher_reliability as reliability

SETTINGS = ((0, 100), (-100, 0), (100, -50), (-100, 0),
            (100, 100), (0, -100), (0, 100))


class CombinedVoice:
    def __init__(self):
        self.config = SimpleNamespace(sample_rate=22050, length_scale=1.25)
        self.calls = []

    def synthesize(self, text, **kwargs):
        self.calls.append((text, kwargs))
        config = kwargs.get("syn_config")
        gain = config.volume if config else 1.0
        scale = config.length_scale if config and config.length_scale is not None else self.config.length_scale
        peak = int(32767 * gain)
        samples = [peak, -peak, 0, peak // 4] * int(2000 * scale)
        yield SimpleNamespace(sample_rate=22050, sample_width=2, sample_channels=1,
                              audio_int16_bytes=struct.pack(f"<{len(samples)}h", *samples))


def set_pair(rate, volume):
    return f"SET\npitch=0\nrate={rate}\nvolume={volume}\nlanguage=en-GB\n.\n"


class CombinedWorkerTests(unittest.TestCase):
    def test_real_pipe_stop_during_combined_pcm_and_exact_recovery_mute_reset(self):
        self.assertEqual(MODULE.P26_SETTINGS, SETTINGS)
        self.assertEqual(PROBE.P26_SETTINGS, SETTINGS)
        voice = CombinedVoice()
        loads, emitted, errors = [], [], []
        frame_claimed, release = threading.Event(), threading.Event()
        out, log = io.StringIO(), io.StringIO()

        def load():
            loads.append(True)
            return voice

        def emit(pcm):
            emitted.append((len(voice.calls), pcm))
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
                    MODULE.serve(stream, load, ENGINE.PersistentPiperEngine, emit, combined_test=True)
                except Exception as exc:
                    errors.append(exc)
            worker = threading.Thread(target=run, daemon=True)
            worker.start()
            try:
                commands.write(INIT)
                complete = 0
                for number, (rate, volume) in enumerate(SETTINGS, 1):
                    text = MODULE.P20_LONG_TEXT if number == 4 else MODULE.PCM_TEST_TEXT
                    commands.write(set_pair(rate, volume) + "SPEAK\n" + text + "\n.\n")
                    if number == 4:
                        self.assertTrue(frame_claimed.wait(3))
                        commands.write("STOP\n")
                        wait_for(lambda: "P20_STOP 4\n" in log.getvalue())
                        # STOP has been read while fake PCM I/O is blocked.
                        self.assertIn("P26_FRAME 4 10000", log.getvalue())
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
        self.assertEqual([kw.get("syn_config").volume if kw else 1 for _, kw in voice.calls],
                         [1, 0.5, 0.25, 0.5, 1, 0, 1])
        self.assertEqual([kw["syn_config"].length_scale if kw and kw["syn_config"].length_scale is not None
                          else voice.config.length_scale for _, kw in voice.calls],
                         [1.25, 2.5, 0.625, 2.5, 0.625, 1.25, 1.25])
        self.assertEqual(voice.calls[3][0], MODULE.P20_LONG_TEXT)
        self.assertEqual(voice.calls[-1][1], {})
        self.assertEqual(voice.config.length_scale, 1.25)
        self.assertEqual(len([p for n, p in emitted if n == 4]), 1)
        self.assertEqual(out.getvalue().count("703 STOP"), 1)
        self.assertEqual(out.getvalue().count("702 END"), 6)
        groups = [[len(p) for n, p in emitted if n == k] for k in range(1, 8)]
        daemon = "".join(daemon_group(g) + (CLEAR if n == 4 else "")
                         for n, g in enumerate(groups, 1))
        with patch.object(PROBE, "read_p19_logs", return_value=[log.getvalue(), daemon]):
            result = PROBE.async_interruption_evidence(Path("unused"), combined=True)
        for flag in ("duration_order_verified", "peak_order_verified", "mute_pcm_zero_verified",
                     "cancelled_gain_bound_verified"):
            self.assertTrue(result[flag])
        for n, item in enumerate(result["requests"], 1):
            samples = [i for (i,) in struct.iter_unpack("<h", b"".join(p for k, p in emitted if k == n))]
            self.assertEqual(item["module_pcm_peak"], max(map(abs, samples)))
            self.assertEqual(item["module_pcm_sum_squares"], sum(i*i for i in samples))
        self.assertEqual(result["requests"][3]["outcome"], "cancelled")
        self.assertTrue(result["requests"][3]["module_amplitude_is_cancelled_prefix"])

    def test_fresh_pair_and_exact_fixed_setting_required(self):
        for commands in (SPEAK, set_pair(0, 0) + SPEAK, set_pair(0, 100) * 2,
                         set_pair(-101, 100), set_pair(0, 101), set_pair("0.0", 100),
                         set_pair(0, "100.0"), "SET\nrate=0\n.\n", "SET\nvolume=100\n.\n"):
            with self.subTest(commands=commands), fake_piper(), \
                    contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()), \
                    self.assertRaises(ValueError):
                MODULE.serve(io.StringIO(INIT + commands), CombinedVoice,
                             ENGINE.PersistentPiperEngine, lambda _: None, combined_test=True)

    def test_combined_requires_both_valid_canonical_values(self):
        for bad in ({"rate": "0", "volume": "-0"}, {"rate": "00", "volume": "100"},
                    {"rate": "0", "volume": 100}, {"rate": "0", "volume": "100", "other": "x"},
                    {"rate": "-100"}, {"volume": "0"}):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                MODULE.p26_settings(bad)
        for pair in SETTINGS:
            self.assertEqual(MODULE.p26_settings({"rate": str(pair[0]), "volume": str(pair[1])}), pair)

    def test_worker_rejects_combined_state_in_other_modes_and_wrong_pair(self):
        engine = ENGINE.PersistentPiperEngine(CombinedVoice())
        with contextlib.redirect_stderr(io.StringIO()):
            normal = MODULE.AsyncQualification(engine, lambda _: None)
            rate = MODULE.AsyncQualification(engine, lambda _: None, rate_mode=True)
            combined = MODULE.AsyncQualification(engine, lambda _: None, combined_mode=True)
        for worker, r, v in ((normal, None, 100), (rate, 0, 100), (combined, 0, None),
                             (combined, 0, True), (combined, 0, 0), (combined, -100, 100)):
            with self.subTest(r=r, v=v), self.assertRaises(ValueError):
                worker.start(MODULE.PCM_TEST_TEXT, rate=r, volume=v)

    def test_fixed_text_and_mode_boundaries(self):
        voice, out = CombinedVoice(), io.StringIO()
        with fake_piper(), contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
            MODULE.serve(io.StringIO(INIT + set_pair(0, 100) + "SPEAK\nOther text\n.\n"),
                         lambda: voice, ENGINE.PersistentPiperEngine, lambda _: None,
                         combined_test=True)
        self.assertFalse(voice.calls)
        self.assertIn("301 ERROR CANT SPEAK", out.getvalue())
        for options in ({"rate_test": True}, {"async_rate_test": True}, {"volume_test": True},
                        {"interruption_test": True}, {"async_interruption_test": True}):
            with self.subTest(options=options), self.assertRaises(ValueError):
                MODULE.serve(io.StringIO("INIT\n"), CombinedVoice, ENGINE.PersistentPiperEngine,
                             combined_test=True, **options)
        with self.assertRaises(ValueError):
            MODULE.serve(io.StringIO("INIT\n"), CombinedVoice, combined_test=True)


class CombinedEvidenceTests(unittest.TestCase):
    @staticmethod
    def specimen(completed_audio=False, counts=(2, 4, 1, 2, 1, 2, 2), cancel_peak=8000):
        lines = ["P20_MODEL_LOADED"]
        daemon = "Using pulse audio output method\n"
        for n, ((rate, volume), count) in enumerate(zip(SETTINGS, counts), 1):
            mult, gain = 2.0 ** (-rate / 100), (volume + 100) / 200
            peak = int(32767 * gain) if n != 4 or completed_audio else cancel_peak
            lines.extend([f"P26_SET {n} {rate} {volume}", f"P20_START {n}",
                          f"P26_START {n} {rate} {volume} {mult} {gain}", f"P20_ENTER {n}"])
            for _ in range(count):
                lines.extend([f"P20_FRAME {n} 10000", f"P26_FRAME {n} 10000 {peak} {peak**2 * 100}"])
            if n == 4 and not completed_audio:
                lines.append("P20_STOP 4")
            lines.append(f"P26_PARAMS {n} {1.25 * mult} {gain}")
            if n == 4 and not completed_audio:
                lines.append(f"P20_RESULT 4 cancelled {count * 10000} {count} 50000 2000000")
                daemon += daemon_group([10000] * (count-1)) + DISCARD + CLEAR
            else:
                lines.append(f"P20_RESULT {n} completed {count * 10000} {count} {count * 10000} -")
                daemon += daemon_group([10000] * count)
                if n == 4:
                    daemon += "module is already done, stop speak_queue directly\n" + CLEAR
        return "\n".join(lines) + "\n", daemon

    @staticmethod
    def evidence(module, daemon, audible=False):
        with patch.object(PROBE, "read_p19_logs", return_value=[module, daemon]), \
                patch.object(PROBE, "read_p19_log", return_value=""):
            if audible:
                return PROBE.audible_evidence(Path("unused"), combined=True)
            return PROBE.async_interruption_evidence(Path("unused"), combined=True)

    def test_partial_peak_below_normalization_with_exact_discard_and_recovery(self):
        result = self.evidence(*self.specimen())
        self.assertTrue(result["duration_order_verified"])
        self.assertTrue(result["peak_order_verified"])
        self.assertTrue(result["mute_pcm_zero_verified"])
        self.assertTrue(result["cancelled_gain_bound_verified"])
        self.assertEqual([(r["rate"], r["volume"]) for r in result["requests"]], list(SETTINGS))
        self.assertEqual([r["module_pcm_peak"] for r in result["requests"]],
                         [32767, 16383, 8191, 8000, 32767, 0, 32767])
        stop = result["requests"][3]
        self.assertEqual((stop["outcome"], stop["dispatcher_decoded_frames"],
                          stop["dispatcher_discarded_frames"]), ("cancelled", 1, 1))
        self.assertTrue(stop["module_amplitude_is_cancelled_prefix"])
        self.assertTrue(stop["queue_clear_logged"])

    def test_completed_native_synthesis_still_requires_explicit_audible_queue_stop(self):
        module, daemon = self.specimen(completed_audio=True)
        result = self.evidence(module, daemon, audible=True)
        stop = result["requests"][3]
        self.assertEqual(stop["outcome"], "completed")
        self.assertFalse(stop["module_amplitude_is_cancelled_prefix"])
        self.assertEqual(stop["module_pcm_peak"], 16383)
        with self.assertRaises(ValueError):
            self.evidence(module, daemon)
        for bad in (daemon.replace("module is already done, stop speak_queue directly", ""),
                    daemon.replace("Using pulse audio output method", ""), daemon.replace(CLEAR, "")):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                self.evidence(module, bad, audible=True)

    def test_cancelled_amplitude_must_be_nonzero_and_bounded(self):
        for peak in (0, 16385, 32767):
            with self.subTest(peak=peak), self.assertRaisesRegex(ValueError, "cancelled prefix"):
                self.evidence(*self.specimen(cancel_peak=peak))
        self.assertTrue(self.evidence(*self.specimen(cancel_peak=16384))["cancelled_gain_bound_verified"])

    def test_refuse_wrong_pairs_effective_scale_gain_mute_and_reset(self):
        module, daemon = self.specimen()
        for bad in (module.replace("P26_SET 4 -100 0", "P26_SET 4 -100 100"),
                    module.replace("P26_START 5 100 100 0.5 1.0", "P26_START 5 100 100 0.5 0.5"),
                    module.replace("P26_PARAMS 4 2.5 0.5", "P26_PARAMS 4 1.25 0.5"),
                    module.replace("P26_PARAMS 5 0.625 1.0", "P26_PARAMS 5 0.625 0.5"),
                    module.replace("P26_FRAME 6 10000 0 0", "P26_FRAME 6 10000 1 1"),
                    module.replace("P26_FRAME 7 10000 32767 107367628900",
                                   "P26_FRAME 7 10000 16383 26840268900"),
                    module.replace("P26_PARAMS 7 1.25 1.0", "P26_PARAMS 7 2.5 1.0")):
            with self.subTest(bad=bad[-130:]), self.assertRaises(ValueError):
                self.evidence(bad, daemon)

    def test_refuse_unpaired_stale_or_missing_amplitude_and_bad_frame_energy(self):
        module, daemon = self.specimen()
        for bad in (module.replace("P26_FRAME 4 10000 8000 6400000000\n", "", 1),
                    module.replace("P26_FRAME 4 10000", "P26_FRAME 4 9998", 1),
                    module.replace("P26_FRAME 4 10000 8000 6400000000",
                                   "P26_FRAME 4 10000 8000 1", 1),
                    module.replace("P20_STOP 4\n", "P20_STOP 4\nP20_FRAME 4 10000\n"
                                   "P26_FRAME 4 10000 8000 6400000000\n"),
                    module + "P26_FRAME 7 10000 32767 107367628900\n",
                    module.replace("P20_MODEL_LOADED", "P20_MODEL_LOADED\nP20_MODEL_LOADED")):
            with self.subTest(bad=bad[-130:]), self.assertRaises(ValueError):
                self.evidence(bad, daemon)

    def test_refuse_missing_decoded_pcm_queue_clear_discard_or_wrong_duration(self):
        module, daemon = self.specimen()
        for bad in (daemon.replace(CLEAR, ""), daemon.replace(DISCARD, ""),
                    daemon.replace(daemon_group([10000]) + DISCARD, daemon_group([]) + DISCARD * 2),
                    daemon.replace("Got audio: eventually 10000 bytes", "Got audio: eventually 9998 bytes", 1),
                    daemon + "Got audio: eventually 10000 bytes\n"):
            with self.subTest(bad=bad[-130:]), self.assertRaises(ValueError):
                self.evidence(module, bad)
        for counts in ((2, 4, 1, 2, 2, 2, 2), (2, 4, 1, 2, 1, 4, 2),
                       (2, 2, 1, 2, 1, 2, 2), (2, 4, 1, 2, 1, 2, 1)):
            with self.subTest(counts=counts), self.assertRaisesRegex(ValueError, "duration"):
                self.evidence(*self.specimen(counts=counts))


class CombinedClientTests(unittest.TestCase):
    @staticmethod
    def data():
        data = frame(216) + frame(202) + frame(220) * 3
        for n, (rate, volume) in enumerate(SETTINGS, 1):
            data += frame(203) + frame(218) + frame(251, rate) + frame(251, volume)
            if n == 1:
                for code in (410, 409, 414, 413):
                    data += frame(code) + frame(251, rate) + frame(251, volume)
            data += frame(230) + frame(225, n) + frame(701, n, 7)
            data += frame(213) + frame(703, n, 7) if n == 4 else frame(702, n, 7)
        return data + frame(251, 0) + frame(251, 100)

    def client(self, data=None):
        return rate_helpers.RateInterruptionClientTests().client(self.data() if data is None else data)

    def test_silent_both_setting_readbacks_and_invalid_refusal_then_decoded_cancel(self):
        client = self.client()
        with patch.object(PROBE.socket, "socket", return_value=client), \
                patch.object(PROBE, "wait_for_p20_stage") as wait, \
                patch.object(PROBE, "wait_for_p21_stream") as audio:
            result = PROBE.rate_interruption_query(Path("endpoint"), Path("root"), combined=True)
        wait.assert_called_once_with(Path("root"), 4, after_pcm=True)
        audio.assert_not_called()
        self.assertEqual([(r["rate"], r["volume"]) for r in result["requests"]], list(SETTINGS))
        self.assertEqual(result["requests"][3]["outcome"], "cancelled")
        self.assertEqual(client.sent.count(b"CANCEL SELF\r\n"), 1)
        self.assertEqual(client.sent.count(b"GET RATE\r\n"), 12)
        self.assertEqual(client.sent.count(b"GET VOLUME\r\n"), 12)
        self.assertEqual(result["out_of_range_rates_refused"], [-101, 101])
        self.assertEqual(result["out_of_range_volumes_refused"], [-101, 101])
        self.assertEqual([cmd for cmd in client.sent if cmd.startswith(b"SET SELF VOLUME")],
                         [f"SET SELF VOLUME {v}\r\n".encode()
                          for v in (100, -101, 101, 0, -50, 0, 100, -100, 100)])

    def test_refuse_coupled_readback_bad_ack_rejected_bounds_or_cancel_identity(self):
        data = self.data()
        for bad in (data.replace(frame(218), frame(203), 1),
                    data.replace(frame(251, -50), frame(251, 0), 1),
                    data.replace(frame(410), frame(203), 1),
                    data.replace(frame(409), frame(203), 1),
                    data.replace(frame(414), frame(218), 1),
                    data.replace(frame(413), frame(218), 1),
                    data.replace(frame(703, 4, 7), frame(703, 3, 7)),
                    data[:-len(frame(251, 100))] + frame(251, -100), data + frame(702, 7, 7)):
            with self.subTest(bad=bad[-100:]), \
                    patch.object(PROBE.socket, "socket", return_value=self.client(bad)), \
                    patch.object(PROBE, "wait_for_p20_stage"), self.assertRaises(ValueError):
                PROBE.rate_interruption_query(Path("endpoint"), Path("root"), combined=True)

    def test_audible_observes_every_stream_including_mute_and_checks_before_cancel(self):
        client, trace = self.client(), PROBE.StreamTrace()
        proc, env, route = SimpleNamespace(pid=1234), {}, reliability.EXPECTED_ROUTE
        with patch.object(PROBE.socket, "socket", return_value=client), \
                patch.object(PROBE, "wait_for_p21_stream", return_value=8) as audio, \
                patch.object(PROBE.AUDIO_ROUTE, "require_stream", return_value=8) as strict, \
                patch.object(PROBE, "wait_for_p20_stage") as silent, patch.object(PROBE.time, "sleep") as sleep:
            result = PROBE.rate_interruption_query(Path("endpoint"), Path("root"), proc=proc,
                                                   env=env, route=route, trace=trace, combined=True)
        self.assertEqual([call.args[-1] for call in audio.call_args_list], list(range(1, 8)))
        self.assertEqual([r["pulse_stream_index"] for r in result["requests"]], [8]*7)
        self.assertEqual(strict.call_args.args, (env, route, proc.pid))
        self.assertEqual(set(strict.call_args.kwargs), {"observe"})
        silent.assert_not_called()
        self.assertEqual(sleep.call_count, 7)
        self.assertEqual(result["requests"][3]["stage"], "audible_playback")

    def test_changed_route_refuses_before_cancel_without_substitution(self):
        for changed in (9, None, ValueError("Private stream muted")):
            client = self.client()
            with patch.object(PROBE.socket, "socket", return_value=client), \
                    patch.object(PROBE, "wait_for_p21_stream", return_value=8), \
                    patch.object(PROBE.AUDIO_ROUTE, "require_stream", side_effect=[changed]), \
                    patch.object(PROBE.time, "sleep"), self.assertRaises(ValueError):
                PROBE.rate_interruption_query(Path("endpoint"), Path("root"),
                                             proc=SimpleNamespace(pid=1234), env={}, route={}, combined=True)
            self.assertNotIn(b"CANCEL SELF\r\n", client.sent)


class CombinedIntegrationTests(unittest.TestCase):
    def test_silent_and_audible_stage_correct_private_config_cleanup_and_flags(self):
        for audible in (False, True):
            fixture = reliability.QualificationIntegrationTests()
            route = reliability.EXPECTED_ROUTE
            with self.subTest(audible=audible), fixture.isolated([route, route] if audible else []) as (
                    spawn, stop, gone, snapshot), \
                    patch.object(PROBE, "rate_interruption_query", return_value={}) as query, \
                    patch.object(PROBE, "audible_evidence", return_value={}) as audio_check, \
                    patch.object(PROBE, "async_interruption_evidence", return_value={}) as silent_check:
                options = {"combined_audio_sink": reliability.SINK} if audible else {"combined_test": True}
                result = PROBE.qualify(Path("unused"), **options)
                root = spawn.call_args.kwargs["cwd"]
                config = json.loads((root / "config/modules/qualification-piper.json").read_text())
                self.assertEqual(set(config), {"verified_model", "engine", "combined_test"})
                self.assertIs(config["combined_test"], True)
                conf = (root / "config/speechd.conf").read_text()
                if audible:
                    self.assertIn('AudioOutputMethod "pulse"', conf)
                    self.assertIn(reliability.SINK, conf)
                    audio_check.assert_called_once_with(root, combined=True)
                    silent_check.assert_not_called()
                    self.assertTrue(result["audio_route_unchanged_at_readback"])
                    gone.assert_called_once()
                else:
                    self.assertIn('AudioALSADevice "qualification_null"', conf)
                    self.assertNotIn("PULSE_SERVER", spawn.call_args.kwargs["env"])
                    silent_check.assert_called_once_with(root, combined=True)
                    audio_check.assert_not_called()
                    snapshot.assert_not_called()
                    gone.assert_not_called()
                self.assertTrue(result["combined_rate_volume_interruption_tested"])
                self.assertFalse(result["activation_authorized"])
                self.assertFalse(result["audible_playback_tested"])
                stop.assert_called_once()
                query.assert_called_once()
                self.assertIs(query.call_args.kwargs["combined"], True)

    def test_audible_failure_retains_route_and_cleanup_evidence(self):
        fixture = reliability.QualificationIntegrationTests()
        route = reliability.EXPECTED_ROUTE
        with fixture.isolated([route, route]) as (spawn, stop, gone, snapshot), \
                patch.object(PROBE, "rate_interruption_query", side_effect=ValueError("combined refusal")):
            with self.assertRaises(PROBE.DISPATCHER.QualificationError) as caught:
                PROBE.qualify(Path("unused"), combined_audio_sink=reliability.SINK)
            self.assertEqual(str(caught.exception), "combined refusal")
            cleanup = caught.exception.diagnostics["audio_cleanup"]
            self.assertTrue(cleanup["private_playback_stream_removed"])
            self.assertTrue(cleanup["audio_route_unchanged_at_readback"])
            stop.assert_called_once()
            gone.assert_called_once()

    def test_combined_modes_mutually_exclusive(self):
        for other in ({"combined_audio_sink": "ignored"}, {"volume_test": True},
                      {"volume_audio_sink": "ignored"}, {"rate_test": True},
                      {"rate_interruption_test": True}, {"rate_audio_sink": "ignored"},
                      {"audio_sink": "ignored"}, {"pcm_test": True},
                      {"interruption_test": True}, {"async_interruption_test": True}):
            with self.subTest(other=other), self.assertRaisesRegex(
                    PROBE.INFERENCE.InferenceError, "Select one qualification mode"):
                PROBE.qualify(Path("unused"), combined_test=True, **other)
