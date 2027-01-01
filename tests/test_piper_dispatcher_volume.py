"""P25 native volume contract, gain evidence, private SSIP and mode safety."""
import contextlib
import io
import json
from pathlib import Path
import socket
import struct
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from test_piper_dispatcher_handshake import MODULE, PROBE
from test_piper_dispatcher_interruption import frame, daemon_group
from test_piper_dispatcher_rate import INIT, SPEAK
from test_piper_engine import MODULE as ENGINE
import test_piper_dispatcher_reliability as reliability

VOLUMES = (100, 0, -50, -100, 100)
GAINS = (1.0, 0.5, 0.25, 0.0, 1.0)


class FakeSynthesisConfig:
    def __init__(self, *, volume=1.0, length_scale=None):
        self.volume = volume
        self.length_scale = length_scale


class VolumeVoice:
    def __init__(self):
        self.config = SimpleNamespace(sample_rate=22050, length_scale=1.25)
        self.calls = []

    def synthesize(self, text, **kwargs):
        self.calls.append((text, kwargs))
        config = kwargs.get("syn_config")
        gain = 1.0 if config is None else config.volume
        peak = int(32767 * gain)
        # Vary duration and waveform shape, with a normalized native peak.
        samples = [peak, -peak // 2, 0, peak // 4] * (1500 + len(self.calls))
        yield SimpleNamespace(sample_rate=22050, sample_width=2, sample_channels=1,
                              audio_int16_bytes=struct.pack(f"<{len(samples)}h", *samples))


@contextlib.contextmanager
def fake_piper():
    with patch.dict(sys.modules, {"piper": SimpleNamespace(),
                                  "piper.config": SimpleNamespace(SynthesisConfig=FakeSynthesisConfig)}):
        yield


def set_volume(volume, rate=0):
    return f"SET\npitch=0\nrate={rate}\nvolume={volume}\nlanguage=en-GB\n.\n"


class VolumeEngineTests(unittest.TestCase):
    def test_independent_native_gain_and_reset(self):
        voice = VolumeVoice()
        engine = ENGINE.PersistentPiperEngine(voice)
        with fake_piper():
            for gain in GAINS:
                seen = []
                result = engine.synthesize("Cori qualification", seen.append, lambda: False,
                                           volume_gain=gain)
                samples = [abs(x) for (x,) in struct.iter_unpack("<h", b"".join(seen))]
                self.assertEqual(max(samples), int(32767 * gain))
                self.assertEqual(result["volume_gain"], gain)
                self.assertGreater(result["pcm_bytes"], 0)
        self.assertEqual([kw.get("syn_config").volume if kw else 1.0 for _, kw in voice.calls],
                         list(GAINS))
        self.assertEqual(voice.calls[0][1], {})
        self.assertEqual(voice.calls[-1][1], {})
        self.assertTrue(all(kw["syn_config"].length_scale is None for _, kw in voice.calls if kw))
        self.assertEqual(voice.config.length_scale, 1.25)

    def test_gain_and_rate_can_be_passed_independently_without_mutation(self):
        voice = VolumeVoice()
        engine = ENGINE.PersistentPiperEngine(voice)
        with fake_piper():
            engine.synthesize("H", lambda _: None, lambda: False, volume_gain=0.5,
                              length_scale_multiplier=2)
            engine.synthesize("H", lambda _: None, lambda: False, volume_gain=1,
                              length_scale_multiplier=1)
        config = voice.calls[0][1]["syn_config"]
        self.assertEqual((config.volume, config.length_scale), (0.5, 2.5))
        self.assertEqual(voice.calls[1][1], {})
        self.assertEqual(voice.config.length_scale, 1.25)

    def test_invalid_gain_refused_before_native_call(self):
        voice = VolumeVoice()
        engine = ENGINE.PersistentPiperEngine(voice)
        for invalid in (False, True, "0", -0.001, 1.001, float("nan"), float("inf"), -float("inf")):
            with self.subTest(invalid=invalid), self.assertRaisesRegex(ENGINE.EngineError, "volume gain"):
                engine.synthesize("H", lambda _: self.fail("unexpected PCM"), lambda: False,
                                  volume_gain=invalid)
        self.assertEqual(voice.calls, [])

    def test_gain_keeps_cooperative_cancel_and_release(self):
        voice = VolumeVoice()
        engine = ENGINE.PersistentPiperEngine(voice)
        cancelled = False
        def consume(_):
            nonlocal cancelled
            cancelled = True
        with fake_piper():
            result = engine.synthesize("H", consume, lambda: cancelled, volume_gain=0.25)
            self.assertEqual(result["outcome"], "cancelled")
            self.assertEqual(result["volume_gain"], 0.25)
            self.assertEqual(engine.synthesize("H", lambda _: self.fail("cancelled PCM"),
                                               lambda: True, volume_gain=0)["pcm_bytes"], 0)
            self.assertEqual(engine.synthesize("H", lambda _: None, lambda: False,
                                               volume_gain=1)["outcome"], "completed")
        self.assertEqual(len(voice.calls), 2)


class VolumeModuleTests(unittest.TestCase):
    def test_full_fixed_sequence_actual_pcm_measurement_and_coverage(self):
        self.assertEqual(MODULE.P25_VOLUMES, PROBE.P25_VOLUMES)
        commands = INIT + "".join(set_volume(v) + SPEAK for v in VOLUMES) + "QUIT\n"
        voice, out, log = VolumeVoice(), io.StringIO(), io.StringIO()
        loads, pieces = [], []
        def load():
            loads.append(True)
            return voice
        with fake_piper(), contextlib.redirect_stdout(out), contextlib.redirect_stderr(log):
            MODULE.serve(io.StringIO(commands), load, ENGINE.PersistentPiperEngine,
                         lambda pcm: pieces.append((len(voice.calls), pcm)), volume_test=True)
        self.assertEqual(len(loads), 1)
        self.assertEqual(out.getvalue().count("701 BEGIN"), 5)
        self.assertEqual(out.getvalue().count("702 END"), 5)
        self.assertEqual([kwargs.get("syn_config").volume if kwargs else 1
                          for _, kwargs in voice.calls], list(GAINS))
        groups = [[len(pcm) for n, pcm in pieces if n == number] for number in range(1, 6)]
        with patch.object(PROBE, "read_p19_logs",
                          return_value=[log.getvalue(), "".join(map(daemon_group, groups))]):
            result = PROBE.volume_evidence(Path("unused"))
        self.assertTrue(result["mute_pcm_zero_verified"])
        self.assertTrue(result["peak_order_verified"])
        self.assertEqual(result["module_requests"], 5)
        for number, item in enumerate(result["requests"], 1):
            samples = [v for (v,) in struct.iter_unpack(
                "<h", b"".join(pcm for n, pcm in pieces if n == number))]
            self.assertEqual(item["module_pcm_peak"], max(map(abs, samples)))
            self.assertEqual(item["module_pcm_sum_squares"], sum(v*v for v in samples))
            self.assertAlmostEqual(item["module_pcm_rms"],
                                   (sum(v*v for v in samples) / len(samples)) ** 0.5, places=5)
        self.assertEqual([item["module_pcm_peak"] for item in result["requests"]],
                         [32767, 16383, 8191, 0, 32767])

    def test_malformed_volume_or_nondefault_rate_refused(self):
        for settings in ({}, {"volume": "100"}, {"volume": "100", "rate": "1"},
                         {"volume": "101", "rate": "0"}, {"volume": "-101", "rate": "0"},
                         {"volume": "-0", "rate": "0"}, {"volume": "+0", "rate": "0"},
                         {"volume": "00", "rate": "0"}, {"volume": "0.0", "rate": "0"},
                         {"volume": False, "rate": "0"},
                         {"volume": "0", "rate": "0", "unknown": "value"}):
            with self.subTest(settings=settings), self.assertRaises(ValueError):
                MODULE.p25_volume(settings)
        for volume in (-100, -50, 0, 50, 100):
            self.assertEqual(MODULE.p25_volume({"volume": str(volume), "rate": "0"}), volume)

    def test_fresh_exact_setting_required(self):
        good = "".join(set_volume(v) + SPEAK for v in VOLUMES)
        for commands in (SPEAK, set_volume(0) + SPEAK, set_volume(100) * 2,
                         set_volume(100, 1), set_volume(100) + SPEAK + SPEAK,
                         good + set_volume(100)):
            with self.subTest(commands=commands), fake_piper(), \
                    contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()), \
                    self.assertRaisesRegex(ValueError, "P25"):
                MODULE.serve(io.StringIO(INIT + commands), VolumeVoice,
                             ENGINE.PersistentPiperEngine, lambda _: None, volume_test=True)

    def test_fixed_text_and_mode_boundary(self):
        voice, out = VolumeVoice(), io.StringIO()
        with fake_piper(), contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
            MODULE.serve(io.StringIO(INIT + set_volume(100) + "SPEAK\nOther text\n.\n"),
                         lambda: voice, ENGINE.PersistentPiperEngine, lambda _: None, volume_test=True)
        self.assertEqual(voice.calls, [])
        self.assertIn("301 ERROR CANT SPEAK", out.getvalue())
        for options in ({"rate_test": True}, {"async_rate_test": True},
                        {"interruption_test": True}, {"async_interruption_test": True}):
            with self.subTest(options=options), self.assertRaises(ValueError):
                MODULE.serve(io.StringIO("INIT\n"), VolumeVoice, ENGINE.PersistentPiperEngine,
                             volume_test=True, **options)
        with self.assertRaises(ValueError):
            MODULE.serve(io.StringIO("INIT\n"), VolumeVoice, volume_test=True)


class VolumeEvidenceTests(unittest.TestCase):
    @staticmethod
    def specimen():
        lines = ["P25_MODEL_LOADED"]
        groups = []
        for n, (volume, gain) in enumerate(zip(VOLUMES, GAINS), 1):
            peak = int(32767 * gain)
            lines.extend([f"P25_SET {n} {volume}", f"P25_START {n} {volume} {gain}",
                          f"P25_FRAME {n} 10000 {peak} {peak**2 * 100}",
                          f"P25_FRAME {n} 2000 {peak} {peak**2 * 10}",
                          f"P25_RESULT {n} 12000 2 {gain}"])
            groups.append(daemon_group([10000, 2000]))
        return "\n".join(lines), "".join(groups)

    def evidence(self, module, daemon, audible=False):
        with patch.object(PROBE, "read_p19_logs", return_value=[module, daemon]), \
                patch.object(PROBE, "read_p19_log", return_value=""):
            return PROBE.volume_evidence(Path("unused"), audible=audible)

    def test_valid_exact_pcm_evidence_and_muted_frame_count(self):
        result = self.evidence(*self.specimen())
        self.assertTrue(result["peak_order_verified"])
        self.assertTrue(result["mute_pcm_zero_verified"])
        self.assertEqual([r["volume_gain"] for r in result["requests"]], list(GAINS))
        self.assertEqual([r["module_pcm_peak"] for r in result["requests"]], [32767, 16383, 8191, 0, 32767])
        self.assertEqual(result["requests"][3]["dispatcher_pcm_bytes"], 12000)

    def test_refuse_wrong_gain_unapplied_volume_or_nonzero_mute(self):
        module, daemon = self.specimen()
        for bad in (module.replace("P25_SET 2 0", "P25_SET 2 100"),
                    module.replace("P25_RESULT 2 12000 2 0.5", "P25_RESULT 2 12000 2 1.0"),
                    module.replace("P25_FRAME 2 10000 16383", "P25_FRAME 2 10000 32767"),
                    module.replace("P25_FRAME 4 10000 0 0", "P25_FRAME 4 10000 1 1"),
                    module.replace("P25_FRAME 5 10000 32767", "P25_FRAME 5 10000 16383")
                          .replace("P25_FRAME 5 2000 32767", "P25_FRAME 5 2000 16383")):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                self.evidence(bad, daemon)

    def test_refuse_bad_frame_bounds_energy_extra_activity_and_mismatch(self):
        module, daemon = self.specimen()
        for bad in (module.replace("P25_FRAME 1 10000", "P25_FRAME 1 10001"),
                    module.replace("P25_FRAME 1 10000 32767 107367628900",
                                   "P25_FRAME 1 10000 32767 1"),
                    module + "\nP25_SET 6 100",
                    module.replace("P25_MODEL_LOADED", "P25_MODEL_LOADED\nP25_MODEL_LOADED"),
                    module + "\nQUALIFICATION_ERROR"):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                self.evidence(bad, daemon)
        for bad in (daemon.replace("Got audio: eventually 10000 bytes", "Got audio: eventually 9998 bytes", 1),
                    daemon + daemon_group([10000]), daemon + "Opening audio failed:",
                    daemon + "Discarding audio still coming from the synth"):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                self.evidence(module, bad)

    def test_audible_evidence_requires_pulse_backend(self):
        module, daemon = self.specimen()
        self.assertTrue(self.evidence(module, daemon + "Using pulse audio output method", True)["peak_order_verified"])
        for bad in (daemon, daemon + "Using pulse audio output method\nPulse ERROR:"):
            with self.assertRaises(ValueError):
                self.evidence(module, bad, True)


class VolumeClientTests(unittest.TestCase):
    @staticmethod
    def data():
        data = frame(216) + frame(202) + frame(220) * 3 + frame(203) + frame(251, 0)
        for n, volume in enumerate(VOLUMES, 1):
            data += frame(218) + frame(251, volume)
            if n == 1:
                data += frame(414) + frame(251, volume) + frame(413) + frame(251, volume)
            data += frame(230) + frame(225, n) + frame(701, n, 7) + frame(702, n, 7)
        return data + frame(251, 0)

    def query(self, data, **kwargs):
        class Stream(io.BytesIO):
            def peek(self, _):
                if self.read(1):
                    return b"extra"
                raise socket.timeout()
        class Client:
            def __init__(self):
                self.sent, self.stream = [], Stream(data)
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
        client = Client()
        with patch.object(PROBE.socket, "socket", return_value=client):
            result = PROBE.volume_query(Path("unused"), **kwargs)
        return result, client.sent

    def test_exact_volume_and_rate_readback_and_out_of_range_refusals(self):
        result, sent = self.query(self.data())
        self.assertEqual([r["message_id"] for r in result["requests"]], list(range(1, 6)))
        self.assertEqual([r["volume"] for r in result["requests"]], list(VOLUMES))
        self.assertEqual([x for x in sent if x.startswith(b"SET SELF VOLUME")],
                         [f"SET SELF VOLUME {v}\r\n".encode() for v in (100, -101, 101, 0, -50, -100, 100)])
        self.assertEqual(sent.count(b"GET VOLUME\r\n"), 7)
        self.assertEqual(sent.count(b"GET RATE\r\n"), 2)
        self.assertEqual(sent.count(b"Cori qualification\r\n.\r\n"), 5)
        self.assertEqual(result["out_of_range_volumes_refused"], [-101, 101])

    def test_refuse_wrong_ack_readback_rate_identity_or_extra(self):
        data = self.data()
        for bad in (data.replace(frame(218), frame(203), 1),
                    data.replace(frame(251, -50), frame(251, 0), 1),
                    data.replace(frame(414), frame(218), 1),
                    data.replace(frame(413), frame(218), 1),
                    data.replace(frame(251, 0), frame(251, 1), 1),
                    data[:-len(frame(251, 0))] + frame(251, 1),
                    data.replace(frame(702, 5, 7), frame(702, 4, 7), 1),
                    data + frame(702, 5, 7)):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                self.query(bad)

    def test_audible_checks_all_five_routes_including_mute_and_refuses_missing(self):
        ctx = {"root": Path("unused"), "proc": SimpleNamespace(pid=123),
               "env": {}, "route": {}, "trace": object()}
        with patch.object(PROBE, "wait_for_p21_stream", return_value=10) as check, \
                patch.object(PROBE.time, "sleep") as sleep:
            result, _ = self.query(self.data(), **ctx)
        self.assertEqual([r["pulse_stream_index"] for r in result["requests"]], [10]*5)
        self.assertEqual([c.args[4] for c in check.call_args_list], list(range(1, 6)))
        self.assertEqual(sleep.call_count, 4)
        with patch.object(PROBE, "wait_for_p21_stream", side_effect=[10, 10, 10, ValueError("route missing")]):
            with self.assertRaisesRegex(ValueError, "route missing"):
                self.query(self.data(), **ctx)


class VolumeIntegrationTests(unittest.TestCase):
    def test_silent_mode_private_null_and_no_pulse(self):
        fixture = reliability.QualificationIntegrationTests()
        with fixture.isolated([]) as (spawn, stop, gone, route), \
                patch.object(PROBE, "volume_query", return_value={}) as query, \
                patch.object(PROBE, "volume_evidence", return_value={}) as evidence:
            result = PROBE.qualify(Path("unused"), volume_test=True)
            root = spawn.call_args.kwargs["cwd"]
            settings = json.loads((root / "config/modules/qualification-piper.json").read_text())
            self.assertEqual(set(settings), {"verified_model", "engine", "volume_test"})
            self.assertIs(settings["volume_test"], True)
            config = (root / "config/speechd.conf").read_text()
            self.assertIn('AudioOutputMethod "alsa"\nAudioALSADevice "qualification_null"', config)
            self.assertNotIn("PULSE_SERVER", spawn.call_args.kwargs["env"])
            query.assert_called_once_with(root / "speechd.sock")
            evidence.assert_called_once_with(root)
            route.assert_not_called()
            gone.assert_not_called()
            stop.assert_called_once()
        self.assertEqual(result["scope"], "private_alsa_null_speech_volume")
        self.assertTrue(result["speech_volume_protocol_tested"])
        self.assertFalse(result["activation_authorized"])

    def test_audible_mode_exact_route_and_cleanup_only(self):
        fixture = reliability.QualificationIntegrationTests()
        with fixture.isolated([reliability.EXPECTED_ROUTE]*2) as (spawn, stop, gone, route), \
                patch.object(PROBE, "volume_query", return_value={}) as query, \
                patch.object(PROBE, "volume_evidence", return_value={}) as evidence:
            result = PROBE.qualify(Path("unused"), volume_audio_sink=reliability.SINK)
            root = spawn.call_args.kwargs["cwd"]
            settings = json.loads((root / "config/modules/qualification-piper.json").read_text())
            self.assertEqual(set(settings), {"verified_model", "engine", "volume_test"})
            self.assertIn(f'AudioPulseDevice "{reliability.SINK}"',
                          (root / "config/speechd.conf").read_text())
            self.assertEqual(query.call_args.kwargs["route"], reliability.EXPECTED_ROUTE)
            evidence.assert_called_once_with(root, audible=True)
            stop.assert_called_once()
            gone.assert_called_once()
            self.assertEqual(route.call_count, 2)
        self.assertEqual(result["scope"], "private_explicit_pulse_speech_volume")
        self.assertTrue(result["audio_route_unchanged_at_readback"])
        self.assertTrue(result["private_playback_stream_removed"])
        self.assertFalse(result["audible_playback_tested"])

    def test_explicit_volume_modes_mutually_exclusive(self):
        for other in ({"volume_audio_sink": "ignored"}, {"rate_test": True},
                      {"rate_interruption_test": True}, {"rate_audio_sink": "ignored"},
                      {"audio_sink": "ignored"}, {"pcm_test": True},
                      {"interruption_test": True}, {"async_interruption_test": True}):
            with self.subTest(other=other), self.assertRaisesRegex(
                    PROBE.INFERENCE.InferenceError, "Select one qualification mode"):
                PROBE.qualify(Path("unused"), volume_test=True, **other)
