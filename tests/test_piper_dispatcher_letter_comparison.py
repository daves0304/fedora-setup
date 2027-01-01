"""P27 standalone A comparison, isolated from the existing Shift A sequence."""
import contextlib
import io
import json
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import test_piper_dispatcher_echo as echo
import test_piper_dispatcher_shift_comparison as shift
from test_piper_dispatcher_handshake import MODULE, PROBE
from test_piper_dispatcher_interruption import frame
from test_piper_dispatcher_rate import INIT
from test_piper_engine import MODULE as ENGINE
import test_piper_dispatcher_reliability as reliability

GROUPS = (("literal", "CHAR", "a", "A"),
          ("explicit_letter", "CHAR", "a", "letter A"),
          ("alpha_context", "CHAR", "a", "A as in alpha"))
CASES = tuple((group[0], n, *group[1:]) for group in GROUPS for n in (1, 2, 3)) + (
    ("recovery", 1, "SPEAK", "Cori qualification", "Cori qualification"),)
EVENTS = tuple(case[2:] for case in CASES)


def commands(events=EVENTS):
    return "".join(echo.set_defaults() + echo.command_block(event) for event in events)


class LetterModuleTests(unittest.TestCase):
    def test_exact_scenario_and_distinct_current_mapping(self):
        self.assertEqual(MODULE.P27_LETTER_EVENTS, EVENTS)
        self.assertEqual(PROBE.P27_LETTER_EVENTS, EVENTS)
        self.assertEqual(PROBE.P27_LETTER_CASES, CASES)
        self.assertEqual(MODULE.P27_EVENTS, echo.EVENTS)
        self.assertEqual(PROBE.P27_EVENTS, echo.EVENTS)
        self.assertEqual(PROBE.P27_EVENTS[0], ("CHAR", "a", "A"))
        self.assertEqual(PROBE.P27_EVENTS[9], ("KEY", "shift_a", "shift A"))
        self.assertEqual(MODULE.P27_COMPARE_EVENTS, shift.EVENTS)
        self.assertEqual(PROBE.P27_COMPARE_EVENTS, shift.EVENTS)

    def test_one_model_exact_fake_native_pcm_and_candidate_evidence(self):
        voice, out, log = echo.EchoVoice(), io.StringIO(), io.StringIO()
        loads, frames = [], []

        def load():
            loads.append(True)
            return voice

        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(log):
            MODULE.serve(io.StringIO(INIT + commands() + "QUIT\n"), load,
                         ENGINE.PersistentPiperEngine,
                         lambda pcm: frames.append((len(voice.calls), pcm)), standalone_compare_test=True)
        self.assertEqual(loads, [True])
        self.assertEqual(voice.calls, [e[2] for e in EVENTS])
        self.assertEqual(out.getvalue().count("701 BEGIN"), 10)
        self.assertEqual(out.getvalue().count("702 END"), 10)
        daemon = "".join(echo.daemon_group(cmd, [len(pcm) for n, pcm in frames if n == number])
                         for number, (cmd, _, _) in enumerate(EVENTS, 1))
        with patch.object(PROBE, "read_p19_logs", return_value=[log.getvalue(), daemon]):
            result = PROBE.echo_evidence(Path("unused"), standalone_comparison=True)
        self.assertEqual(result["model_loads"], 1)
        self.assertEqual(result["module_requests"], 10)
        self.assertEqual([(r["candidate"], r["repetition"], r["command"], r["input"],
                           r["expected_spoken_text"]) for r in result["requests"]], list(CASES))
        self.assertTrue(all(r["module_pcm_bytes"] == r["dispatcher_pcm_bytes"] > 0
                            for r in result["requests"]))

    def test_wrong_token_command_settings_order_and_extra_request_refused(self):
        first = echo.command_block(EVENTS[0])
        for bad in (first, echo.set_defaults()*2 + first, echo.set_defaults(rate=1) + first,
                    echo.set_defaults(volume=0) + first, echo.set_defaults(language="en-us") + first,
                    echo.set_defaults() + "CHAR\nA\n.\n",
                    echo.set_defaults() + "CHAR\nletter A\n.\n",
                    echo.set_defaults() + "KEY\nshift_a\n.\n",
                    commands(EVENTS[:2]) + echo.set_defaults() + "SPEAK\n<speak>Cori qualification</speak>\n.\n",
                    commands() + echo.set_defaults() + first):
            with self.subTest(bad=bad[:80]), contextlib.redirect_stdout(io.StringIO()), \
                    contextlib.redirect_stderr(io.StringIO()), self.assertRaises(ValueError):
                MODULE.serve(io.StringIO(INIT + bad), echo.EchoVoice, ENGINE.PersistentPiperEngine,
                             lambda _: None, standalone_compare_test=True)

    def test_modes_and_missing_engine_rejected(self):
        for mode in ("echo_test", "echo_compare_test", "combined_test", "volume_test", "rate_test",
                     "async_rate_test", "interruption_test", "async_interruption_test"):
            with self.subTest(mode=mode), self.assertRaises(ValueError):
                MODULE.serve(io.StringIO("INIT\n"), echo.EchoVoice, ENGINE.PersistentPiperEngine,
                             standalone_compare_test=True, **{mode: True})
        with self.assertRaises(ValueError):
            MODULE.serve(io.StringIO("INIT\n"), echo.EchoVoice, standalone_compare_test=True)


class LetterEvidenceTests(unittest.TestCase):
    @staticmethod
    def specimen():
        lines = ["P27_LETTER_MODEL_LOADED"]
        daemon = "Using pulse audio output method\n"
        for n, (cmd, token, spoken) in enumerate(EVENTS, 1):
            lines += [f"P27_SET {n} 0 100 en-gb", f"P27_START {n} {cmd} {token!r} {spoken!r}",
                      f"P27_FRAME {n} 10000 32767 107367628900", f"P27_RESULT {n} 10000 1 0.04 0.06"]
            daemon += echo.daemon_group(cmd, [10000])
        return "\n".join(lines) + "\n", daemon

    @staticmethod
    def evidence(module, daemon, audible=False):
        with patch.object(PROBE, "read_p19_logs", return_value=[module, daemon]), \
                patch.object(PROBE, "read_p19_log", return_value=""):
            return PROBE.echo_evidence(Path("unused"), audible=audible, standalone_comparison=True)

    def test_exact_group_evidence_and_local_pulse_backend(self):
        result = self.evidence(*self.specimen(), audible=True)
        self.assertEqual([(r["candidate"], r["repetition"], r["command"], r["input"],
                           r["expected_spoken_text"]) for r in result["requests"]], list(CASES))
        self.assertTrue(result["command_sequence_verified"])
        self.assertTrue(result["fixed_mapping_verified"])

    def test_refuse_other_scenario_and_wrong_spoken_text(self):
        module, daemon = self.specimen()
        for bad in (module.replace("P27_LETTER_MODEL_LOADED", "P27_MODEL_LOADED"),
                    module.replace("P27_LETTER_MODEL_LOADED", "P27_COMPARE_MODEL_LOADED"),
                    module.replace("P27_START 1 CHAR 'a' 'A'", "P27_START 1 CHAR 'a' 'ay'"),
                    module.replace("P27_START 4 CHAR 'a' 'letter A'", "P27_START 4 CHAR 'a' 'A'"),
                    module.replace("P27_SET 7 0 100 en-gb\n", ""),
                    module + "P27_SET 11 0 100 en-gb\n"):
            with self.subTest(bad=bad[:80]), self.assertRaises(ValueError):
                self.evidence(bad, daemon)
        with self.assertRaises(ValueError):
            self.evidence(*shift.ComparisonEvidenceTests.specimen())

    def test_refuse_daemon_wrong_commands_pcm_or_backend(self):
        module, daemon = self.specimen()
        for bad in (daemon.replace("|CHAR\n|", "|KEY\n|", 1),
                    daemon.replace("10000 bytes", "9998 bytes", 1),
                    daemon + echo.daemon_group("CHAR", [10000])):
            with self.subTest(bad=bad[:80]), self.assertRaises(ValueError):
                self.evidence(module, bad)
        with self.assertRaises(ValueError):
            self.evidence(module, daemon.replace("Using pulse audio output method\n", ""), audible=True)


class LetterClientTests(unittest.TestCase):
    @staticmethod
    def client():
        defaults = frame(251, 0) + frame(251, 100) + frame(251, "en-gb")
        data = frame(216) + frame(202) + frame(220)*3 + frame(203) + frame(218) + frame(201) + defaults
        for n, (cmd, _, _) in enumerate(EVENTS, 1):
            if cmd == "SPEAK":
                data += frame(230)
            data += frame(225, n) + frame(701, n, 7) + frame(702, n, 7)
        return echo.EchoClientTests().client(data + defaults)

    def test_same_character_event_nine_times_then_recovery(self):
        client = self.client()
        with patch.object(PROBE.socket, "socket", return_value=client), \
                patch.object(PROBE, "wait_for_p21_stream") as audio, \
                patch.object(PROBE.time, "sleep") as sleep:
            result = PROBE.echo_query(Path("endpoint"), Path("root"), standalone_comparison=True)
        audio.assert_not_called()
        sleep.assert_not_called()
        self.assertEqual([r["message_id"] for r in result["requests"]], list(range(1, 11)))
        self.assertEqual(client.sent.count(b"CHAR a\r\n"), 9)
        self.assertEqual(client.sent.count(b"SPEAK\r\n"), 1)
        self.assertFalse(any(command.startswith(b"KEY ") for command in client.sent))
        self.assertIn(b"Cori qualification\r\n.\r\n", client.sent)
        self.assertEqual([(r["candidate"], r["repetition"]) for r in result["requests"]],
                         [(c[0], c[1]) for c in CASES])
        self.assertEqual(result["planned_repetitions_per_candidate"], 3)

    def test_local_route_each_request_and_group_gaps(self):
        context = {"proc": SimpleNamespace(pid=1234), "env": {}, "route": reliability.EXPECTED_ROUTE,
                   "trace": PROBE.StreamTrace()}
        with patch.object(PROBE.socket, "socket", return_value=self.client()), \
                patch.object(PROBE, "wait_for_p21_stream", return_value=8) as audio, \
                patch.object(PROBE.time, "sleep") as sleep:
            result = PROBE.echo_query(Path("endpoint"), Path("root"), standalone_comparison=True, **context)
        self.assertEqual([c.args[-1] for c in audio.call_args_list], list(range(1, 11)))
        self.assertTrue(all(c.kwargs["echo_mode"] for c in audio.call_args_list))
        self.assertEqual([c.args[0] for c in sleep.call_args_list], [1.5, 1.5, 3.0]*3)
        self.assertEqual([r["pulse_stream_index"] for r in result["requests"]], [8]*10)
        self.assertEqual(result["between_candidate_groups_seconds"], 3.0)

    def test_local_route_failure_aborts_without_retry(self):
        context = {"proc": SimpleNamespace(pid=1234), "env": {}, "route": reliability.EXPECTED_ROUTE,
                   "trace": PROBE.StreamTrace()}
        client = self.client()
        with patch.object(PROBE.socket, "socket", return_value=client), \
                patch.object(PROBE, "wait_for_p21_stream", side_effect=ValueError("missing route")) as audio, \
                self.assertRaisesRegex(ValueError, "missing route"):
            PROBE.echo_query(Path("endpoint"), Path("root"), standalone_comparison=True, **context)
        audio.assert_called_once()
        self.assertEqual(client.sent.count(b"CHAR a\r\n"), 1)
        self.assertNotIn(b"SPEAK\r\n", client.sent)

    def test_direct_scenario_selection_refuses_ambiguous_flags(self):
        with patch.object(PROBE.socket, "socket") as sock, self.assertRaises(ValueError):
            PROBE.echo_query(Path("endpoint"), Path("root"), comparison=True, standalone_comparison=True)
        sock.assert_not_called()
        with self.assertRaises(ValueError):
            PROBE.echo_scenario(True, True)


class LetterIntegrationTests(unittest.TestCase):
    def test_private_configuration_cleanup_and_no_inferred_acceptance(self):
        for audible in (False, True):
            fixture = reliability.QualificationIntegrationTests()
            route = reliability.EXPECTED_ROUTE
            with self.subTest(audible=audible), fixture.isolated([route, route] if audible else []) as (
                    spawn, stop, gone, snapshot), \
                    patch.object(PROBE, "echo_query", return_value={}) as query, \
                    patch.object(PROBE, "echo_evidence", return_value={}) as evidence:
                options = {"standalone_compare_audio_sink": reliability.SINK} if audible else {
                    "standalone_compare_test": True}
                result = PROBE.qualify(Path("unused"), **options)
                root = spawn.call_args.kwargs["cwd"]
                config = json.loads((root / "config/modules/qualification-piper.json").read_text())
                self.assertEqual(set(config), {"verified_model", "engine", "standalone_compare_test"})
                self.assertIs(config["standalone_compare_test"], True)
                conf = (root / "config/speechd.conf").read_text()
                self.assertIn('SymbolsPreproc "none"', conf)
                self.assertTrue(result["pronunciation_comparison_only"])
                self.assertFalse(result["comparison_changes_mapping"])
                self.assertTrue(result["operator_choice_required"])
                self.assertFalse(result["audible_playback_tested"])
                self.assertFalse(result["activation_authorized"])
                self.assertTrue(query.call_args.kwargs["standalone_comparison"])
                stop.assert_called_once()
                if audible:
                    self.assertEqual(result["scope"], "private_explicit_pulse_letter_a_pronunciation_comparison")
                    self.assertIn('AudioOutputMethod "pulse"', conf)
                    self.assertIn(reliability.SINK, conf)
                    evidence.assert_called_once_with(root, audible=True, standalone_comparison=True)
                    self.assertTrue(result["audio_route_unchanged_at_readback"])
                    self.assertTrue(result["operator_audibility_confirmation_required"])
                    gone.assert_called_once()
                else:
                    self.assertEqual(result["scope"], "private_alsa_null_letter_a_pronunciation_comparison")
                    self.assertIn('AudioALSADevice "qualification_null"', conf)
                    self.assertNotIn("PULSE_SERVER", spawn.call_args.kwargs["env"])
                    evidence.assert_called_once_with(root, standalone_comparison=True)
                    snapshot.assert_not_called()
                    gone.assert_not_called()

    def test_mode_exclusivity(self):
        for other in ({"standalone_compare_audio_sink": "ignored"}, {"echo_compare_test": True},
                      {"echo_compare_audio_sink": "ignored"}, {"echo_test": True}, {"echo_audio_sink": "ignored"},
                      {"combined_test": True}, {"combined_audio_sink": "ignored"}, {"volume_test": True},
                      {"volume_audio_sink": "ignored"}, {"rate_test": True}, {"rate_interruption_test": True},
                      {"rate_audio_sink": "ignored"}, {"audio_sink": "ignored"}, {"pcm_test": True},
                      {"interruption_test": True}, {"async_interruption_test": True}):
            with self.subTest(other=other), self.assertRaisesRegex(
                    PROBE.INFERENCE.InferenceError, "Select one qualification mode"):
                PROBE.qualify(Path("unused"), standalone_compare_test=True, **other)
