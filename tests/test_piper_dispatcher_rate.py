"""P23 offline rate settings, actual engine interface, SSIP and evidence tests."""
import contextlib
import io
import json
from pathlib import Path
import socket
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from test_piper_dispatcher_handshake import MODULE, PROBE
from test_piper_dispatcher_interruption import frame, daemon_group
from test_piper_engine import MODULE as ENGINE
import test_piper_dispatcher_reliability as reliability

RATES = (0, -100, 100, 0)
INIT = "INIT\nAUDIO\naudio_output_method=server\n.\n"
SPEAK = "SPEAK\n<speak>Cori qualification</speak>\n.\n"


class FakeSynthesisConfig:
    def __init__(self, *, length_scale):
        self.length_scale = length_scale


class RateVoice:
    def __init__(self):
        self.config = SimpleNamespace(sample_rate=22050, length_scale=1.25)
        self.calls = []

    def synthesize(self, text, **kwargs):
        self.calls.append((text, kwargs))
        config = kwargs.get("syn_config")
        scale = self.config.length_scale if config is None else config.length_scale
        # Deterministic stand-in for native phoneme duration, not real Piper.
        yield SimpleNamespace(sample_rate=22050, sample_width=2, sample_channels=1,
                              audio_int16_bytes=b"\x01\x00" * int(8000 * scale))


@contextlib.contextmanager
def fake_piper():
    with patch.dict(sys.modules, {"piper": SimpleNamespace(),
                                  "piper.config": SimpleNamespace(SynthesisConfig=FakeSynthesisConfig)}):
        yield


class EngineRateTests(unittest.TestCase):
    def test_scale_relative_to_verified_default_and_reset_without_model_mutation(self):
        voice = RateVoice()
        engine = ENGINE.PersistentPiperEngine(voice)
        with fake_piper():
            results = [engine.synthesize("Cori qualification", lambda _: None, lambda: False,
                                         length_scale_multiplier=ratio)
                       for ratio in (1.0, 2.0, 0.5, 1.0)]
        self.assertEqual([r["length_scale"] for r in results], [1.25, 2.5, 0.625, 1.25])
        self.assertEqual([r["pcm_bytes"] for r in results], [20000, 40000, 10000, 20000])
        self.assertEqual(voice.calls[0][1], {})
        self.assertEqual(voice.calls[3][1], {})
        self.assertEqual(voice.calls[1][1]["syn_config"].length_scale, 2.5)
        self.assertEqual(voice.calls[2][1]["syn_config"].length_scale, 0.625)
        self.assertEqual(voice.config.length_scale, 1.25)

    def test_invalid_multiplier_refuses_without_native_call(self):
        voice = RateVoice()
        engine = ENGINE.PersistentPiperEngine(voice)
        for bad in (False, True, "1", 0, 0.49, 2.01, float("inf"), float("nan")):
            with self.subTest(bad=bad), self.assertRaisesRegex(ENGINE.EngineError, "multiplier"):
                engine.synthesize("H", lambda _: self.fail("unexpected PCM"), lambda: False,
                                  length_scale_multiplier=bad)
        self.assertEqual(voice.calls, [])
        self.assertEqual(engine.synthesize("H", lambda _: None, lambda: False)["pcm_bytes"], 20000)

    def test_invalid_base_scale_refuses_without_native_call(self):
        voice = RateVoice()
        engine = ENGINE.PersistentPiperEngine(voice)
        for bad in (True, "1", 0, -1, float("nan"), float("inf")):
            voice.config.length_scale = bad
            with self.subTest(bad=bad), self.assertRaisesRegex(ENGINE.EngineError, "voice length scale"):
                engine.synthesize("H", lambda _: self.fail("unexpected PCM"), lambda: False,
                                  length_scale_multiplier=1.0)
        self.assertEqual(voice.calls, [])

    def test_nondefault_rate_keeps_cooperative_cancel_and_reuse(self):
        voice = RateVoice()
        engine = ENGINE.PersistentPiperEngine(voice)
        cancel = False
        def consume(_):
            nonlocal cancel
            cancel = True
        with fake_piper():
            cancelled = engine.synthesize("H", consume, lambda: cancel, length_scale_multiplier=2)
            self.assertEqual(cancelled["outcome"], "cancelled")
            n = len(voice.calls)
            self.assertEqual(engine.synthesize("H", lambda _: self.fail("unexpected PCM"), lambda: True,
                                               length_scale_multiplier=0.5)["pcm_bytes"], 0)
            self.assertEqual(len(voice.calls), n)
            recovered = engine.synthesize("H", lambda _: None, lambda: False, length_scale_multiplier=1)
            self.assertEqual(recovered["pcm_bytes"], 20000)
            self.assertEqual(voice.calls[-1][1], {})


def set_rate(rate):
    return f"SET\npitch=0\nrate={rate}\nvolume=0\nlanguage=en-GB\nsynthesis_voice=NULL\n.\n"


class RateModuleTests(unittest.TestCase):
    def test_full_fixed_rate_sequence_one_model_exact_per_request_settings(self):
        self.assertEqual(MODULE.P23_RATES, PROBE.P23_RATES)
        commands = INIT + "".join(set_rate(rate) + SPEAK for rate in RATES) + "QUIT\n"
        voice, out, log = RateVoice(), io.StringIO(), io.StringIO()
        loads, emitted = [], []
        def load():
            loads.append(True)
            return voice
        with fake_piper(), contextlib.redirect_stdout(out), contextlib.redirect_stderr(log):
            MODULE.serve(io.StringIO(commands), load, ENGINE.PersistentPiperEngine,
                         emitted.append, rate_test=True)
        self.assertEqual(len(loads), 1)
        self.assertEqual(len(voice.calls), 4)
        self.assertEqual(out.getvalue().count("701 BEGIN"), 4)
        self.assertEqual(out.getvalue().count("702 END"), 4)
        self.assertEqual(log.getvalue().count("P23_MODEL_LOADED"), 1)
        for n, rate in enumerate(RATES, 1):
            self.assertIn(f"P23_SET {n} {rate}", log.getvalue())
        self.assertEqual([len(item) for item in emitted], [10000] * 9)
        groups = [[10000]*n for n in (2, 4, 1, 2)]
        with patch.object(PROBE, "read_p19_logs",
                          return_value=[log.getvalue(), "".join(map(daemon_group, groups))]):
            actual = PROBE.rate_evidence(Path("unused"))
        self.assertTrue(actual["duration_order_verified"])
        self.assertEqual([x["module_pcm_bytes"] for x in actual["requests"]],
                         [20000, 40000, 10000, 20000])

    def test_missing_malformed_and_out_of_range_rate(self):
        for values in ({}, {"rate": "101"}, {"rate": "-101"}, {"rate": " 0"},
                       {"rate": "0.0"}, {"rate": "+0"}, {"rate": "00"},
                       {"rate": "-0"}, {"rate": True}, {"rate": "0", "unknown": "x"}):
            with self.subTest(values=values), self.assertRaises(ValueError):
                MODULE.p23_rate(values)
        for rate in (-100, -50, 0, 50, 100):
            self.assertEqual(MODULE.p23_rate({"rate": str(rate), "pitch": "0"}), rate)

    def test_wrong_rate_missing_fresh_set_duplicate_and_extra_refused(self):
        good = "".join(set_rate(rate) + SPEAK for rate in RATES)
        for commands in (SPEAK, set_rate(-100) + SPEAK, set_rate(0) + set_rate(0),
                         set_rate(0) + SPEAK + SPEAK, good + set_rate(0) + SPEAK):
            with self.subTest(commands=commands), fake_piper(), \
                    contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()), \
                    self.assertRaisesRegex(ValueError, "P23"):
                MODULE.serve(io.StringIO(INIT + commands), RateVoice,
                             ENGINE.PersistentPiperEngine, lambda _: None, rate_test=True)

    def test_fixed_text_and_mode_boundaries(self):
        voice = RateVoice()
        out = io.StringIO()
        with fake_piper(), contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
            MODULE.serve(io.StringIO(INIT + set_rate(0) + "SPEAK\nOther text\n.\n"),
                         lambda: voice, ENGINE.PersistentPiperEngine, lambda _: None, rate_test=True)
        self.assertIn("301 ERROR CANT SPEAK", out.getvalue())
        self.assertEqual(voice.calls, [])
        with contextlib.redirect_stdout(io.StringIO()), self.assertRaises(ValueError):
            MODULE.serve(io.StringIO("INIT\n"), RateVoice, ENGINE.PersistentPiperEngine,
                         interruption_test=True, rate_test=True)
        with contextlib.redirect_stdout(io.StringIO()), self.assertRaises(ValueError):
            MODULE.serve(io.StringIO("INIT\n"), RateVoice, rate_test=True)


class RateClientTests(unittest.TestCase):
    def data(self):
        data = frame(216) + frame(202) + frame(220) * 3
        for n, rate in enumerate(RATES, 1):
            data += frame(203) + frame(251, rate)
            if n == 1:
                data += frame(410) + frame(251, rate) + frame(409) + frame(251, rate)
            data += frame(230) + frame(225, n) + frame(701, n, 7) + frame(702, n, 7)
        return data

    def query(self, data):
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
            result = PROBE.rate_query(Path("unused"))
        return result, client.sent

    def test_correlated_rate_commands_gets_and_rejected_out_of_range(self):
        result, sent = self.query(self.data())
        self.assertEqual([r["message_id"] for r in result["requests"]], [1, 2, 3, 4])
        self.assertEqual([r["rate"] for r in result["requests"]], list(RATES))
        self.assertEqual(result["out_of_range_rates_refused"], [-101, 101])
        self.assertEqual([x for x in sent if x.startswith(b"SET SELF RATE")],
                         [f"SET SELF RATE {n}\r\n".encode() for n in (0, -101, 101, -100, 100, 0)])
        self.assertEqual(sent.count(b"GET RATE\r\n"), 6)
        self.assertEqual(sent.count(b"Cori qualification\r\n.\r\n"), 4)

    def test_refuse_bad_rate_ack_readback_invalid_acceptance_lifecycle_or_extra(self):
        data = self.data()
        for bad in (data.replace(frame(203), frame(300), 1),
                    data.replace(frame(251, -100), frame(251, 0), 1),
                    data.replace(frame(410), frame(203), 1),
                    data.replace(frame(409), frame(203), 1),
                    data.replace(frame(702, 4, 7), frame(702, 3, 7), 1),
                    data + frame(702, 4, 7)):
            with self.subTest(bad=bad[-80:]), self.assertRaises(ValueError):
                self.query(bad)


class RateEvidenceTests(unittest.TestCase):
    def specimen(self, counts=(2, 4, 1, 2), scales=(1.25, 2.5, 0.625, 1.25)):
        lines = ["P23_MODEL_LOADED"]
        daemon = ""
        for n, (rate, count, scale) in enumerate(zip(RATES, counts, scales), 1):
            lines.extend([f"P23_SET {n} {rate}", f"P23_START {n} {rate} {2.0 ** (-rate / 100)}"])
            lines.extend([f"P23_FRAME {n} 10000"] * count)
            lines.append(f"P23_RESULT {n} {count * 10000} {count} {scale}")
            daemon += daemon_group([10000] * count)
        return "\n".join(lines), daemon

    def evidence(self, module, daemon):
        with patch.object(PROBE, "read_p19_logs", return_value=[module, daemon]):
            return PROBE.rate_evidence(Path("unused"))

    def test_exact_pcm_and_scale_evidence(self):
        result = self.evidence(*self.specimen())
        self.assertEqual(result["model_loads"], 1)
        self.assertEqual(result["module_requests"], 4)
        self.assertEqual([r["effective_length_scale"] for r in result["requests"]],
                         [1.25, 2.5, 0.625, 1.25])
        self.assertAlmostEqual(result["requests"][1]["pcm_duration_seconds"], 40000 / 44100, places=5)
        self.assertTrue(result["duration_order_verified"])

    def test_refuse_equal_duration_wrong_order_and_reset_not_between(self):
        for counts in ((2, 2, 2, 2), (2, 1, 4, 2), (2, 4, 1, 4), (2, 4, 1, 1)):
            with self.subTest(counts=counts), self.assertRaisesRegex(ValueError, "duration"):
                self.evidence(*self.specimen(counts=counts))
        # Natural repeated durations need not be identical.
        self.assertTrue(self.evidence(*self.specimen(counts=(2, 5, 1, 3)))["duration_order_verified"])

    def test_refuse_wrong_effective_scale_or_unapplied_setting(self):
        for scales in ((1.25, 1.25, 1.25, 1.25), (1.25, 2.5, 0.625, 2.5),
                       (1.25, 2.5, float("inf"), 1.25), (0, 0, 0, 0)):
            with self.subTest(scales=scales), self.assertRaises(ValueError):
                self.evidence(*self.specimen(scales=scales))
        module, daemon = self.specimen()
        for bad in (module.replace("P23_SET 2 -100", "P23_SET 2 100"),
                    module.replace("P23_START 3 100 0.5", "P23_START 3 100 1.0"),
                    module.replace("P23_MODEL_LOADED", "P23_MODEL_LOADED\nP23_MODEL_LOADED")):
            with self.assertRaises(ValueError):
                self.evidence(bad, daemon)

    def test_refuse_partial_pcm_extra_speech_discard_and_error(self):
        module, daemon = self.specimen()
        for bad in (daemon.replace("Got audio: eventually 10000 bytes",
                                   "Got audio: eventually 9998 bytes", 1),
                    daemon + daemon_group([10000]), daemon + "Opening audio failed:",
                    daemon + "Discarding audio still coming from the synth"):
            with self.assertRaises(ValueError):
                self.evidence(module, bad)
        for bad in (module.replace("P23_FRAME 1 10000", "P23_FRAME 1 10001", 1),
                    module.replace("P23_RESULT 1 20000 2", "P23_RESULT 1 10000 1"),
                    module + "\nP23_SET 5 0", module + "\nQUALIFICATION_ERROR"):
            with self.assertRaises(ValueError):
                self.evidence(bad, daemon)


class RateQualificationIntegrationTests(unittest.TestCase):
    def test_explicit_rate_mode_stages_only_private_null_audio(self):
        fixture = reliability.QualificationIntegrationTests()
        speech = {"client_id": 7, "requests": []}
        evidence = {"model_loads": 1, "duration_order_verified": True}
        with fixture.isolated([]) as (spawn, stop, gone, route), \
                patch.object(PROBE, "rate_query", return_value=speech) as query, \
                patch.object(PROBE, "rate_evidence", return_value=evidence) as check:
            result = PROBE.qualify(Path("unused"), rate_test=True)
            root = spawn.call_args.kwargs["cwd"]
            settings = json.loads((root / "config/modules/qualification-piper.json").read_text())
            self.assertEqual(set(settings), {"verified_model", "engine", "rate_test"})
            self.assertIs(settings["rate_test"], True)
            config = (root / "config/speechd.conf").read_text()
            self.assertIn('AudioOutputMethod "alsa"\nAudioALSADevice "qualification_null"', config)
            self.assertNotIn("AudioPulseDevice", config)
            self.assertIn("ALSA_CONFIG_PATH", spawn.call_args.kwargs["env"])
            self.assertNotIn("PULSE_SERVER", spawn.call_args.kwargs["env"])
            query.assert_called_once_with(root / "speechd.sock")
            check.assert_called_once_with(root)
            stop.assert_called_once()
            route.assert_not_called()
            gone.assert_not_called()
        self.assertEqual(result["scope"], "private_alsa_null_speech_rate")
        self.assertTrue(result["speech_rate_protocol_tested"])
        self.assertFalse(result["audible_playback_tested"])
        self.assertFalse(result["rate_specific_interruption_tested"])
        self.assertFalse(result["activation_authorized"])

    def test_rate_mode_cannot_be_combined_with_other_modes(self):
        for option in ({"audio_sink": "ignored"}, {"pcm_test": True},
                       {"interruption_test": True}, {"async_interruption_test": True}):
            with self.subTest(option=option), self.assertRaisesRegex(
                    PROBE.INFERENCE.InferenceError, "Select one qualification mode"):
                PROBE.qualify(Path("unused"), rate_test=True, **option)
