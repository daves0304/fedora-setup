"""Offline P22 bounded private-stream diagnosis and repeatability orchestration."""
import contextlib
import copy
import json
import os
from pathlib import Path
from types import SimpleNamespace
import tempfile
import unittest
from unittest.mock import patch

from test_piper_dispatcher_handshake import PROBE
from test_piper_audio_route import ROUTE, SINK, STREAM, ENV
from test_piper_dispatcher_interruption import daemon_group

EXPECTED_ROUTE = {"sink_name": SINK, "sink_index": 42, "sink_muted": False,
                  "sink_volume_raw": {"front-left": 32768, "front-right": 32768}}


class StreamDiagnosticTests(unittest.TestCase):
    def test_refusal_snapshot_only_own_stream_precise_sink_value(self):
        unrelated = copy.deepcopy(STREAM)
        unrelated["properties"]["application.process.id"] = "999"
        unrelated["properties"]["application.name"] = "unrelated private application"
        own = copy.deepcopy(STREAM)
        own["sink"] = 43
        own["properties"]["unrelated.property"] = "private property never report"
        own["description"] = "private description never report"
        samples = []
        with patch.object(ROUTE, "pactl_json", return_value=[unrelated, own]):
            with self.assertRaisesRegex(ValueError, "unexpected sink"):
                ROUTE.require_stream(ENV, EXPECTED_ROUTE, 1234, observe=samples.append)
        self.assertEqual(len(samples), 1)
        self.assertEqual(samples[0]["match_count"], 1)
        self.assertEqual(samples[0]["expected_sink_index"], 42)
        snapshot = samples[0]["streams"][0]
        self.assertEqual(snapshot, {"stream_index": 8, "sink_index": 43, "muted": False,
                                    "corked": False, "sample_specification": "s16le 1ch 22050Hz",
                                    "volume": {"channels": 1, "min_raw": 65536, "max_raw": 65536}})
        encoded = json.dumps(samples)
        for secret in ("unrelated", "private property", "private description", "application.process.id"):
            self.assertNotIn(secret, encoded)

    def test_missing_malformed_muted_and_invalid_sink_fail_immediately(self):
        for key, value, expected, status in (
                ("sink", None, "sink index unavailable or invalid", "missing"),
                ("sink", "42", "sink index unavailable or invalid", "invalid"),
                ("sink", -1, "sink index unavailable or invalid", None),
                ("mute", None, "mute readback unavailable or invalid", "missing"),
                ("mute", "false", "mute readback unavailable or invalid", "invalid"),
                ("mute", True, "stream muted", None)):
            item = {**STREAM}
            if value is None:
                del item[key]
            else:
                item[key] = value
            samples = []
            with patch.object(ROUTE, "pactl_json", return_value=[item]):
                with self.assertRaisesRegex(ValueError, expected):
                    ROUTE.require_stream(ENV, EXPECTED_ROUTE, 1234, observe=samples.append)
            snapshot = samples[0]["streams"][0]
            label = "sink_index" if key == "sink" else "muted"
            self.assertEqual(snapshot.get(label + "_status"), status)
            if value is True or value == -1:
                self.assertEqual(snapshot[label], value)
            else:
                self.assertIsNone(snapshot[label])

    def test_absent_pending_and_ambiguous_streams_bounded(self):
        samples = []
        for items in ([], [{**STREAM, "corked": True}],
                      [{**STREAM, "sample_specification": "s16le 1ch 44100Hz"}]):
            with patch.object(ROUTE, "pactl_json", return_value=items):
                self.assertIsNone(ROUTE.require_stream(ENV, EXPECTED_ROUTE, 1234, observe=samples.append))
        self.assertEqual(samples[0]["match_count"], 0)
        self.assertTrue(samples[1]["streams"][0]["corked"])
        self.assertEqual(samples[2]["streams"][0]["sample_specification"], "s16le 1ch 44100Hz")
        with patch.object(ROUTE, "pactl_json", return_value=[STREAM] * 30):
            with self.assertRaisesRegex(ValueError, "Ambiguous"):
                ROUTE.require_stream(ENV, EXPECTED_ROUTE, 1234, observe=samples.append)
        self.assertEqual(samples[-1]["match_count"], 30)
        self.assertEqual(len(samples[-1]["streams"]), 2)

    def test_invalid_volume_and_format_values_do_not_leak(self):
        item = {**STREAM, "sample_specification": "unrelated secret sample",
                "volume": {"private channel name": {"value": "private value"}}}
        samples = []
        with patch.object(ROUTE, "pactl_json", return_value=[item]):
            with self.assertRaises(ValueError):
                ROUTE.require_stream(ENV, EXPECTED_ROUTE, 1234, observe=samples.append)
        snapshot = samples[0]["streams"][0]
        self.assertIsNone(snapshot["sample_specification"])
        self.assertEqual(snapshot["sample_specification_status"], "invalid")
        self.assertEqual(snapshot["volume"], {"status": "invalid"})
        self.assertNotIn("private", json.dumps(samples))
        self.assertNotIn("secret", json.dumps(samples))

    def test_state_trace_changes_deduplicated_and_limit(self):
        trace = PROBE.StreamTrace()
        observe = trace.observe("await_playback", 1)
        with patch.object(PROBE, "P22_TRACE_LIMIT", 3):
            for _ in range(10):
                observe({"match_count": 0, "streams": []})
            evidence = trace.evidence()
            self.assertEqual(evidence["records"][0]["samples"], 10)
            self.assertEqual(evidence["total_samples"], 10)
            for n in range(1, 4):
                observe({"match_count": n, "streams": []})
            self.assertEqual(trace.evidence()["dropped_records"], 1)
            self.assertEqual([r["observation"]["match_count"] for r in trace.evidence()["records"]], [1, 2, 3])
            self.assertEqual(trace.evidence()["total_samples"], 13)

    def test_observe_before_reject_on_actual_wait_path(self):
        trace = PROBE.StreamTrace()
        process = SimpleNamespace(pid=1234, poll=lambda: None)
        with patch.object(PROBE, "read_p19_logs", return_value=["", daemon_group([10000])]), \
                patch.object(ROUTE, "pactl_json", return_value=[{**STREAM, "sink": 43}]):
            with self.assertRaisesRegex(ValueError, "unexpected sink"):
                PROBE.wait_for_p21_stream(process, Path("unused"), ENV, EXPECTED_ROUTE, 1, trace)
        record = trace.evidence()["records"][0]["observation"]
        self.assertEqual(record["stage"], "await_playback")
        self.assertEqual(record["request_number"], 1)
        self.assertEqual(record["streams"][0]["sink_index"], 43)


class CleanupTests(unittest.TestCase):
    def test_checks_both_readbacks_even_when_one_fails(self):
        trace = PROBE.StreamTrace()
        changed = {**EXPECTED_ROUTE, "sink_volume_raw": {"mono": 100}}
        with patch.object(ROUTE, "require_stream_gone", side_effect=ValueError("still present")), \
                patch.object(ROUTE, "route_snapshot", return_value=changed) as route:
            result = PROBE.audible_cleanup(ENV, EXPECTED_ROUTE, 1234, trace)
        route.assert_called_once_with(ENV, SINK)
        self.assertEqual(set(result["errors"]), {"stream", "route"})
        self.assertFalse(result["private_playback_stream_removed"])
        self.assertFalse(result["audio_route_unchanged_at_readback"])
        self.assertEqual(result["observed_route"], changed)

    def test_cleanup_observes_stream_removal_and_termination_failure(self):
        trace = PROBE.StreamTrace()
        with patch.object(ROUTE, "private_streams", side_effect=[[STREAM], []]), \
                patch.object(ROUTE, "route_snapshot", return_value=EXPECTED_ROUTE), \
                patch.object(ROUTE.time, "sleep"):
            result = PROBE.audible_cleanup(ENV, EXPECTED_ROUTE, 1234, trace)
        self.assertEqual(result["errors"], {})
        self.assertTrue(result["private_daemon_terminated"])
        self.assertTrue(result["private_playback_stream_removed"])
        self.assertTrue(result["audio_route_unchanged_at_readback"])
        self.assertEqual([record["observation"]["match_count"] for record in trace.evidence()["records"]], [1, 0])
        with patch.object(ROUTE, "require_stream_gone"), patch.object(ROUTE, "route_snapshot", return_value=EXPECTED_ROUTE):
            failed = PROBE.audible_cleanup(ENV, EXPECTED_ROUTE, 1234, trace, RuntimeError("termination failed"))
        self.assertFalse(failed["private_daemon_terminated"])
        self.assertIn("termination", failed["errors"])


class QualificationIntegrationTests(unittest.TestCase):
    @contextlib.contextmanager
    def isolated(self, snapshots, failure=None):
        process = SimpleNamespace(pid=1234, poll=lambda: None)
        fd = os.open(os.devnull, os.O_RDONLY)
        with contextlib.ExitStack() as stack:
            temp = stack.enter_context(tempfile.TemporaryDirectory())
            stack.enter_context(patch.object(PROBE, "tempfile",
                                             SimpleNamespace(TemporaryDirectory=lambda **_: contextlib.nullcontext(temp))))
            stack.enter_context(patch.object(PROBE.os, "getuid", return_value=1000))
            stack.enter_context(patch.object(PROBE.os, "geteuid", return_value=1000))
            stack.enter_context(patch.object(PROBE, "version", return_value="1.4.2"))
            stack.enter_context(patch.object(PROBE.INFERENCE, "load_policy",
                                             return_value={"runtime_version": "1.4.2", "artifacts": []}))
            stack.enter_context(patch.object(PROBE.INFERENCE, "private_candidate", return_value=fd))
            stack.enter_context(patch.object(ROUTE, "session_socket", return_value=Path("unused")))
            stack.enter_context(patch.object(ROUTE, "private_pulse_environment", return_value=ENV))
            snapshot = stack.enter_context(patch.object(ROUTE, "route_snapshot", side_effect=snapshots))
            spawn = stack.enter_context(patch.object(PROBE.subprocess, "Popen", return_value=process))
            stack.enter_context(patch.object(PROBE.DISPATCHER, "query", return_value=[PROBE.MODULE]))
            stack.enter_context(patch.object(PROBE, "voice_query",
                                             return_value=[PROBE.INFERENCE.VOICE + "\ten-GB\tnone"]))
            stack.enter_context(patch.object(PROBE, "require_p19_dispatcher", return_value="0.12.1"))
            stack.enter_context(patch.object(PROBE, "failure_diagnostics", return_value={"launcher.log": "safe"}))
            stop = stack.enter_context(patch.object(PROBE.DISPATCHER, "terminate"))
            gone = stack.enter_context(patch.object(ROUTE, "require_stream_gone"))
            if failure is not None:
                def fail(*args, trace, **kwargs):
                    trace.observe("await_playback", 1)({"expected_sink_index": 42, "match_count": 1,
                                                        "streams": [{"sink_index": 43, "muted": False}]})
                    raise failure
                stack.enter_context(patch.object(PROBE, "audible_query", side_effect=fail))
            yield spawn, stop, gone, snapshot

    def test_reject_changed_route_before_launching_next_daemon(self):
        changed = {**EXPECTED_ROUTE, "sink_index": 43}
        with self.isolated([changed]) as (spawn, stop, gone, snapshot):
            with self.assertRaisesRegex(PROBE.INFERENCE.InferenceError, "changed between"):
                PROBE.qualify(Path("unused"), audio_sink=SINK, expected_audio_route=EXPECTED_ROUTE)
            spawn.assert_not_called()
            stop.assert_not_called()
            gone.assert_not_called()

    def test_primary_refusal_retained_with_pre_cleanup_trace_and_cleanup(self):
        with self.isolated([EXPECTED_ROUTE, EXPECTED_ROUTE], ValueError("Private stream on unexpected sink")) as (
                spawn, stop, gone, snapshot):
            with self.assertRaises(PROBE.DISPATCHER.QualificationError) as caught:
                PROBE.qualify(Path("unused"), audio_sink=SINK)
            self.assertEqual(str(caught.exception), "Private stream on unexpected sink")
            diag = caught.exception.diagnostics
            self.assertEqual(diag["expected_audio_route"], EXPECTED_ROUTE)
            obs = diag["private_audio_stream_trace"]["records"][0]["observation"]
            self.assertEqual(obs["streams"][0]["sink_index"], 43)
            self.assertTrue(diag["audio_cleanup"]["private_playback_stream_removed"])
            self.assertTrue(diag["audio_cleanup"]["audio_route_unchanged_at_readback"])
            stop.assert_called_once()
            gone.assert_called_once()
            self.assertEqual(snapshot.call_count, 2)


class RepeatabilityTests(unittest.TestCase):
    def passed(self, route=EXPECTED_ROUTE):
        return {"passed": True, "scope": "private_explicit_pulse_playback_protocol",
                "model_verified": True, "private_playback_stream_verified": True,
                "protocol_interruption_tested": True, "controlled_gate": False,
                "audio_route": route, "private_playback_stream_removed": True,
                "audio_route_unchanged_at_readback": True, "activation_authorized": False,
                "speech": {"requests": [{"outcome": status} for status in
                                        ("completed", "cancelled", "completed")]},
                "pcm": {"model_loads": 1, "module_requests": 3}}

    def test_three_independent_cold_qualifications_same_route_no_implicit_activation(self):
        with patch.object(PROBE, "qualify", side_effect=[self.passed() for _ in range(3)]) as qualify, \
                patch.object(PROBE.time, "sleep") as sleep:
            result = PROBE.audible_repeat(Path("candidate"), SINK)
        self.assertTrue(result["passed"])
        self.assertEqual(result["attempted_runs"], 3)
        self.assertEqual(result["successful_runs"], 3)
        self.assertEqual([r["run"] for r in result["runs"]], [1, 2, 3])
        self.assertEqual([c.kwargs["expected_audio_route"] for c in qualify.call_args_list],
                         [None, EXPECTED_ROUTE, EXPECTED_ROUTE])
        self.assertEqual([c.args[0] for c in sleep.call_args_list], [3.0, 3.0])
        self.assertFalse(result["activation_authorized"])
        self.assertFalse(result["audible_interruption_tested"])

    def test_first_failure_retained_stops_batch_without_retry(self):
        refused = PROBE.DISPATCHER.QualificationError("Private stream muted", None,
                                                     {"private_audio_stream_trace": {"total_samples": 1}})
        for sequence, expected in (([refused], 0), ([self.passed(), refused], 1)):
            with patch.object(PROBE, "qualify", side_effect=sequence) as qualify, patch.object(PROBE.time, "sleep"):
                result = PROBE.audible_repeat(Path("candidate"), SINK)
            self.assertFalse(result["passed"])
            self.assertEqual(result["successful_runs"], expected)
            self.assertEqual(result["attempted_runs"], expected + 1)
            self.assertEqual(qualify.call_count, expected + 1)
            self.assertEqual(result["runs"][-1]["error"], "Private stream muted")
            self.assertEqual(result["runs"][-1]["diagnostics"]["private_audio_stream_trace"]["total_samples"], 1)

    def test_abort_in_gap_retains_prior_evidence_and_does_not_start_new_run(self):
        with patch.object(PROBE, "qualify", return_value=self.passed()) as qualify, \
                patch.object(PROBE.time, "sleep", side_effect=KeyboardInterrupt):
            result = PROBE.audible_repeat(Path("candidate"), SINK)
        self.assertFalse(result["passed"])
        self.assertEqual(result["successful_runs"], 1)
        self.assertEqual(result["attempted_runs"], 1)
        self.assertEqual(result["error"], "KeyboardInterrupt")
        qualify.assert_called_once()

    def test_incomplete_or_changed_result_fails(self):
        for sequence in ([{**self.passed(), "private_playback_stream_removed": False}],
                         [{**self.passed(), "private_playback_stream_verified": False}],
                         [self.passed(), self.passed({**EXPECTED_ROUTE, "sink_index": 43})]):
            with patch.object(PROBE, "qualify", side_effect=sequence) as qualify, patch.object(PROBE.time, "sleep"):
                result = PROBE.audible_repeat(Path("candidate"), SINK)
            self.assertFalse(result["passed"])
            self.assertEqual(qualify.call_count, len(sequence))
