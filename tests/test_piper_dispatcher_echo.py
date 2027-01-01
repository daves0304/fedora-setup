"""P27 fixed native CHAR/KEY vocabulary, UTF-8, PCM and private route checks."""
import contextlib
import io
import json
from pathlib import Path
import struct
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from test_piper_dispatcher_handshake import MODULE, PROBE
from test_piper_dispatcher_interruption import frame
from test_piper_dispatcher_rate import INIT
from test_piper_engine import MODULE as ENGINE
import test_piper_dispatcher_rate_interruption as rate_helpers
import test_piper_dispatcher_reliability as reliability

EVENTS = (("CHAR", "a", "A"), ("CHAR", "b", "bee"), ("CHAR", "7", "seven"),
          ("CHAR", "space", "space"), ("CHAR", ".", "full stop"),
          ("CHAR", "é", "ee acute"), ("KEY", "enter", "enter"),
          ("KEY", "backspace", "backspace"), ("KEY", "left", "left arrow"),
          ("KEY", "shift_a", "shift A"), ("SPEAK", "Cori qualification", "Cori qualification"))


class EchoVoice:
    def __init__(self):
        self.config = SimpleNamespace(sample_rate=22050, length_scale=1.0)
        self.calls = []

    def synthesize(self, text):
        self.calls.append(text)
        samples = [32767, -32767, 0, 8191] * (1300 + len(self.calls))
        yield SimpleNamespace(sample_rate=22050, sample_width=2, sample_channels=1,
                              audio_int16_bytes=struct.pack(f"<{len(samples)}h", *samples))


def set_defaults(rate=0, volume=100, language="en-gb"):
    return f"SET\nrate={rate}\nvolume={volume}\nlanguage={language}\npitch=0\n.\n"


def command_block(event):
    cmd, token, _ = event
    data = "<speak>" + token + "</speak>" if cmd == "SPEAK" else "." + token if token.startswith(".") else token
    return cmd + "\n" + data + "\n.\n"


def daemon_group(cmd, sizes):
    return f"Command sent to output module: |{cmd}\n| (1)\n" + "".join(
        f"Got audio: eventually {n} bytes\n" for n in sizes)


class EchoModuleTests(unittest.TestCase):
    def test_exact_fixed_mapping_and_real_pcm_evidence_on_one_model(self):
        self.assertEqual(MODULE.P27_EVENTS, EVENTS)
        self.assertEqual(PROBE.P27_EVENTS, EVENTS)
        voice, out, log = EchoVoice(), io.StringIO(), io.StringIO()
        loads, pieces = [], []

        def load():
            loads.append(True)
            return voice

        commands = INIT + "".join(set_defaults() + command_block(event) for event in EVENTS) + "QUIT\n"
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(log):
            MODULE.serve(io.StringIO(commands), load, ENGINE.PersistentPiperEngine,
                         lambda pcm: pieces.append((len(voice.calls), pcm)), echo_test=True)
        self.assertEqual(len(loads), 1)
        self.assertEqual(voice.calls, [e[2] for e in EVENTS])
        self.assertEqual(out.getvalue().count("701 BEGIN"), len(EVENTS))
        self.assertEqual(out.getvalue().count("702 END"), len(EVENTS))
        daemon = "".join(daemon_group(cmd, [len(pcm) for n, pcm in pieces if n == number])
                         for number, (cmd, _, _) in enumerate(EVENTS, 1))
        with patch.object(PROBE, "read_p19_logs", return_value=[log.getvalue(), daemon]):
            result = PROBE.echo_evidence(Path("unused"))
        self.assertTrue(result["command_sequence_verified"])
        self.assertTrue(result["fixed_mapping_verified"])
        self.assertTrue(result["native_timing_observed"])
        self.assertEqual(result["module_requests"], len(EVENTS))
        for n, item in enumerate(result["requests"], 1):
            samples = [v for (v,) in struct.iter_unpack("<h", b"".join(p for i, p in pieces if i == n))]
            self.assertEqual(item["module_pcm_peak"], max(map(abs, samples)))
            self.assertAlmostEqual(item["module_pcm_rms"],
                                   (sum(v*v for v in samples)/len(samples))**0.5, places=5)
            self.assertEqual(item["expected_spoken_text"], EVENTS[n-1][2])

    def test_exact_dot_stuffing_space_and_utf8_no_unapproved_normalization(self):
        for encoded, token in (("..\n.\n", "."), ("space\n.\n", "space"), ("é\n.\n", "é")):
            self.assertTrue(MODULE.read_echo_message(io.StringIO(encoded), token))
        for encoded, token in ((".\n", "."), (" \n.\n", "space"), ("é\n.\n", "é"),
                               ("A\n.\n", "a"), ("a \n.\n", "a"),
                               ("<speak>a</speak>\n.\n", "a"), ("...\n.\n", ".")):
            with self.subTest(encoded=encoded):
                self.assertFalse(MODULE.read_echo_message(io.StringIO(encoded), token))
        with self.assertRaises(ValueError):
            MODULE.read_echo_message(io.StringIO("a\nb\n.\n"), "a")

    def test_refuse_missing_duplicate_settings_wrong_command_or_fixed_data(self):
        first = command_block(EVENTS[0])
        good = "".join(set_defaults() + command_block(event) for event in EVENTS)
        for bad in (first, set_defaults()*2, set_defaults(rate=1) + first,
                    set_defaults(volume=0) + first, set_defaults(language="en-us") + first,
                    set_defaults() + "KEY\na\n.\n", set_defaults() + "CHAR\nb\n.\n",
                    set_defaults() + "CHAR\na\nextra\n.\n", set_defaults() + first + first,
                    good + set_defaults()):
            with self.subTest(bad=bad[:80]), contextlib.redirect_stdout(io.StringIO()), \
                    contextlib.redirect_stderr(io.StringIO()), self.assertRaises(ValueError):
                MODULE.serve(io.StringIO(INIT + bad), EchoVoice,
                             ENGINE.PersistentPiperEngine, lambda _: None, echo_test=True)

    def test_defaults_require_language_rate_volume_and_known_keys(self):
        good = {"rate": "0", "volume": "100", "language": "en-gb"}
        MODULE.p27_defaults(good)
        for settings in ({**good, "rate": "1"}, {**good, "volume": "99"},
                         {**good, "language": "en-GB"}, {**good, "unknown": "x"},
                         {k: v for k, v in good.items() if k != "language"}):
            with self.subTest(settings=settings), self.assertRaises(ValueError):
                MODULE.p27_defaults(settings)

    def test_mode_boundary_and_sound_icon_not_synthesized(self):
        for options in ({"rate_test": True}, {"async_rate_test": True}, {"volume_test": True},
                        {"interruption_test": True}, {"async_interruption_test": True}, {"combined_test": True}):
            with self.subTest(options=options), self.assertRaises(ValueError):
                MODULE.serve(io.StringIO("INIT\n"), EchoVoice, ENGINE.PersistentPiperEngine,
                             echo_test=True, **options)
        with self.assertRaises(ValueError):
            MODULE.serve(io.StringIO("INIT\n"), EchoVoice, echo_test=True)
        for echo in (False, True):
            voice, out = EchoVoice(), io.StringIO()
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
                MODULE.serve(io.StringIO(INIT + "SOUND_ICON\nQUIT\n"),
                             lambda: voice, ENGINE.PersistentPiperEngine, lambda _: None, echo_test=echo)
            self.assertFalse(voice.calls)
            self.assertIn("301 ERROR CANT SPEAK", out.getvalue())


class EchoEvidenceTests(unittest.TestCase):
    @staticmethod
    def specimen():
        lines = ["P27_MODEL_LOADED"]
        daemon = "Using pulse audio output method\n"
        for n, (cmd, token, text) in enumerate(EVENTS, 1):
            lines.extend([f"P27_SET {n} 0 100 en-gb", f"P27_START {n} {cmd} {token!r} {text!r}",
                          f"P27_FRAME {n} 10000 32767 107367628900",
                          f"P27_FRAME {n} 2000 32767 10736762890",
                          f"P27_RESULT {n} 12000 2 0.04 0.06"])
            daemon += daemon_group(cmd, [10000, 2000])
        return "\n".join(lines) + "\n", daemon

    @staticmethod
    def evidence(module, daemon, audible=False):
        with patch.object(PROBE, "read_p19_logs", return_value=[module, daemon]), \
                patch.object(PROBE, "read_p19_log", return_value=""):
            return PROBE.echo_evidence(Path("unused"), audible=audible)

    def test_exact_mixed_commands_and_timing_evidence(self):
        result = self.evidence(*self.specimen())
        self.assertEqual([r["command"] for r in result["requests"]], [cmd for cmd, _, _ in EVENTS])
        self.assertEqual([r["input"] for r in result["requests"]], [token for _, token, _ in EVENTS])
        self.assertEqual(result["requests"][0]["native_first_chunk_seconds"], 0.04)
        self.assertEqual(result["requests"][-1]["native_elapsed_seconds"], 0.06)

    def test_refuse_extra_wrong_mixed_commands_and_pcm_mismatch(self):
        module, daemon = self.specimen()
        for bad in (daemon.replace("|CHAR\n|", "|SPEAK\n|", 1),
                    daemon.replace("|KEY\n|", "|CHAR\n|", 1),
                    daemon_group("SOUND_ICON", [10000]) + daemon,
                    "Got audio: eventually 2 bytes\n" + daemon,
                    daemon.replace("Got audio: eventually 10000 bytes", "Got audio: eventually 9998 bytes", 1),
                    daemon + daemon_group("KEY", [10000]),
                    daemon + "Discarding audio still coming from the synth\n",
                    daemon + "Clearing playback queue.\n"):
            with self.subTest(bad=bad[:80]), self.assertRaises(ValueError):
                self.evidence(module, bad)

    def test_refuse_wrong_mapping_amplitude_timing_and_extra_module_activity(self):
        module, daemon = self.specimen()
        for bad in (module.replace("P27_START 1 CHAR 'a' 'A'", "P27_START 1 CHAR 'a' 'bee'"),
                    module.replace("P27_START 1 CHAR 'a' 'A'", "P27_START 1 CHAR 'a' 'ay'"),
                    module.replace("P27_START 10 KEY 'shift_a' 'shift A'",
                                   "P27_START 10 KEY 'shift_a' 'shift ay'"),
                    module.replace("P27_SET 1 0 100 en-gb", "P27_SET 1 0 100 en-us"),
                    module.replace("P27_FRAME 1 10000 32767 107367628900", "P27_FRAME 1 10000 0 0")
                          .replace("P27_FRAME 1 2000 32767 10736762890", "P27_FRAME 1 2000 0 0"),
                    module.replace("P27_FRAME 1 10000 32767 107367628900", "P27_FRAME 1 10000 32767 1"),
                    module.replace("P27_RESULT 1 12000 2 0.04 0.06", "P27_RESULT 1 12000 2 0.08 0.06"),
                    module.replace("P27_RESULT 1 12000 2 0.04 0.06", "P27_RESULT 1 12000 2 -0.04 0.06"),
                    module.replace("P27_RESULT 1 12000 2 0.04 0.06", "P27_RESULT 1 12000 2 0.04 1e999"),
                    module + "P27_SET 12 0 100 en-gb\n",
                    module.replace("P27_MODEL_LOADED", "P27_MODEL_LOADED\nP27_MODEL_LOADED")):
            with self.subTest(bad=bad[:160]), self.assertRaises(ValueError):
                self.evidence(bad, daemon)

    def test_local_evidence_requires_actual_pulse_backend(self):
        module, daemon = self.specimen()
        self.assertTrue(self.evidence(module, daemon, audible=True)["fixed_mapping_verified"])
        with self.assertRaises(ValueError):
            self.evidence(module, daemon.replace("Using pulse audio output method\n", ""), audible=True)


class EchoClientTests(unittest.TestCase):
    @staticmethod
    def data(early=False):
        defaults = frame(251, 0) + frame(251, 100) + frame(251, "en-gb")
        data = frame(216) + frame(202) + frame(220)*3 + frame(203) + frame(218) + frame(201) + defaults
        for n, (cmd, _, _) in enumerate(EVENTS, 1):
            if cmd == "SPEAK":
                data += frame(230)
            if early and n == 1:
                data += frame(701, n, 7) + frame(702, n, 7) + frame(225, n)
            else:
                data += frame(225, n) + frame(701, n, 7) + frame(702, n, 7)
        return data + defaults

    def client(self, data=None):
        return rate_helpers.RateInterruptionClientTests().client(self.data() if data is None else data)

    def test_direct_utf8_char_key_commands_and_text_recovery(self):
        client = self.client(self.data(early=True))
        with patch.object(PROBE.socket, "socket", return_value=client), \
                patch.object(PROBE, "wait_for_p21_stream") as audio:
            result = PROBE.echo_query(Path("endpoint"), Path("root"))
        audio.assert_not_called()
        self.assertEqual([r["message_id"] for r in result["requests"]], list(range(1, len(EVENTS)+1)))
        self.assertEqual([cmd for cmd in client.sent if cmd.startswith((b"CHAR ", b"KEY "))],
                         [f"{cmd} {token}\r\n".encode("utf-8") for cmd, token, _ in EVENTS if cmd != "SPEAK"])
        self.assertEqual(client.sent.count(b"SPEAK\r\n"), 1)
        self.assertIn(b"Cori qualification\r\n.\r\n", client.sent)
        self.assertEqual(client.sent.count(b"GET LANGUAGE\r\n"), 2)
        self.assertEqual(result["language"], "en-gb")
        for r in result["requests"]:
            self.assertGreaterEqual(r["request_to_terminal_observation_seconds"], 0)

    def test_refuse_bad_default_ack_readback_identity_or_extra_event(self):
        data = self.data()
        for bad in (data.replace(frame(218), frame(203), 1),
                    data.replace(frame(201), frame(203), 1),
                    data.replace(frame(251, "en-gb"), frame(251, "en-us"), 1),
                    data.replace(frame(225, 2), frame(225, 1), 1),
                    data.replace(frame(702, 5, 7), frame(702, 4, 7), 1),
                    data.replace(frame(701, 2, 7), frame(701, 2, 8), 1),
                    data[:-len(frame(251, "en-gb"))] + frame(251, "en-us"),
                    data + frame(702, 11, 7)):
            with self.subTest(bad=bad[-80:]), patch.object(PROBE.socket, "socket", return_value=self.client(bad)), \
                    self.assertRaises(ValueError):
                PROBE.echo_query(Path("endpoint"), Path("root"))

    def test_client_refuse_outside_allowlist(self):
        client = self.client()
        probe = PROBE.InterruptionProbe(client, client.stream)
        for cmd, token in (("CHAR", "z"), ("KEY", "x"), ("KEY", "enter\r\nSPEAK"), ("SOUND_ICON", "x")):
            with self.assertRaises(ValueError):
                probe.submit_echo(cmd, token)
        self.assertFalse(client.sent)

    def test_audible_checks_all_mixed_requests_and_refuses_missing_route(self):
        context = {"proc": SimpleNamespace(pid=1234), "env": {}, "route": reliability.EXPECTED_ROUTE,
                   "trace": PROBE.StreamTrace()}
        with patch.object(PROBE.socket, "socket", return_value=self.client()), \
                patch.object(PROBE, "wait_for_p21_stream", return_value=8) as audio, \
                patch.object(PROBE.time, "sleep") as sleep:
            result = PROBE.echo_query(Path("endpoint"), Path("root"), **context)
        self.assertEqual([c.args[-1] for c in audio.call_args_list], list(range(1, len(EVENTS)+1)))
        self.assertTrue(all(c.kwargs["echo_mode"] is True for c in audio.call_args_list))
        self.assertEqual([r["pulse_stream_index"] for r in result["requests"]], [8]*len(EVENTS))
        self.assertEqual(sleep.call_count, len(EVENTS)-1)
        with patch.object(PROBE.socket, "socket", return_value=self.client()), \
                patch.object(PROBE, "wait_for_p21_stream", side_effect=ValueError("missing route")), \
                self.assertRaisesRegex(ValueError, "missing route"):
            PROBE.echo_query(Path("endpoint"), Path("root"), **context)

    def test_mixed_char_frame_is_observed_by_existing_route_guard(self):
        proc = SimpleNamespace(pid=1234, poll=lambda: None)
        with patch.object(PROBE, "read_p19_logs", return_value=["", daemon_group("CHAR", [10000])]), \
                patch.object(PROBE.AUDIO_ROUTE, "require_stream", return_value=8) as route:
            value = PROBE.wait_for_p21_stream(proc, Path("unused"), {}, reliability.EXPECTED_ROUTE,
                                             1, echo_mode=True)
        self.assertEqual(value, 8)
        self.assertTrue(route.call_args.kwargs["allow_initial_pending"])


class EchoIntegrationTests(unittest.TestCase):
    def test_silent_and_local_modes_restrict_private_configuration_and_cleanup(self):
        for audible in (False, True):
            fixture = reliability.QualificationIntegrationTests()
            route = reliability.EXPECTED_ROUTE
            with self.subTest(audible=audible), fixture.isolated([route, route] if audible else []) as (
                    spawn, stop, gone, snapshot), \
                    patch.object(PROBE, "echo_query", return_value={}) as query, \
                    patch.object(PROBE, "echo_evidence", return_value={}) as evidence:
                options = {"echo_audio_sink": reliability.SINK} if audible else {"echo_test": True}
                result = PROBE.qualify(Path("unused"), **options)
                root = spawn.call_args.kwargs["cwd"]
                config = json.loads((root / "config/modules/qualification-piper.json").read_text())
                self.assertEqual(set(config), {"verified_model", "engine", "echo_test"})
                self.assertIs(config["echo_test"], True)
                conf = (root / "config/speechd.conf").read_text()
                self.assertIn('SymbolsPreproc "none"', conf)
                self.assertNotIn("SymbolsPreprocFile", conf)
                if audible:
                    self.assertIn('AudioOutputMethod "pulse"', conf)
                    self.assertIn(reliability.SINK, conf)
                    evidence.assert_called_once_with(root, audible=True)
                    self.assertTrue(result["audio_route_unchanged_at_readback"])
                    gone.assert_called_once()
                else:
                    self.assertIn('AudioALSADevice "qualification_null"', conf)
                    self.assertNotIn("PULSE_SERVER", spawn.call_args.kwargs["env"])
                    evidence.assert_called_once_with(root)
                    snapshot.assert_not_called()
                    gone.assert_not_called()
                self.assertTrue(result["character_protocol_tested"])
                self.assertTrue(result["key_protocol_tested"])
                self.assertFalse(result["actual_orca_keyboard_echo_tested"])
                self.assertFalse(result["echo_interruption_tested"])
                self.assertFalse(result["activation_authorized"])
                stop.assert_called_once()
                query.assert_called_once()

    def test_local_failure_cleanup_is_retained(self):
        fixture = reliability.QualificationIntegrationTests()
        route = reliability.EXPECTED_ROUTE
        with fixture.isolated([route, route]) as (spawn, stop, gone, snapshot), \
                patch.object(PROBE, "echo_query", side_effect=ValueError("echo refusal")):
            with self.assertRaises(PROBE.DISPATCHER.QualificationError) as caught:
                PROBE.qualify(Path("unused"), echo_audio_sink=reliability.SINK)
            self.assertEqual(str(caught.exception), "echo refusal")
            cleanup = caught.exception.diagnostics["audio_cleanup"]
            self.assertTrue(cleanup["private_playback_stream_removed"])
            self.assertTrue(cleanup["audio_route_unchanged_at_readback"])
            stop.assert_called_once()
            gone.assert_called_once()

    def test_echo_modes_mutually_exclusive(self):
        for other in ({"echo_audio_sink": "ignored"}, {"combined_test": True},
                      {"combined_audio_sink": "ignored"}, {"volume_test": True},
                      {"volume_audio_sink": "ignored"}, {"rate_test": True},
                      {"rate_interruption_test": True}, {"rate_audio_sink": "ignored"},
                      {"audio_sink": "ignored"}, {"pcm_test": True},
                      {"interruption_test": True}, {"async_interruption_test": True}):
            with self.subTest(other=other), self.assertRaisesRegex(
                    PROBE.INFERENCE.InferenceError, "Select one qualification mode"):
                PROBE.qualify(Path("unused"), echo_test=True, **other)
