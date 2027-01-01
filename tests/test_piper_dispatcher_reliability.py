"""Offline P22 bounded private-stream diagnosis and repeatability orchestration."""
import contextlib
import copy
import json
import os
from pathlib import Path
import subprocess
from types import SimpleNamespace
import tempfile
import unittest
from unittest.mock import patch

from test_piper_dispatcher_handshake import PROBE
from test_piper_audio_route import ROUTE, SINK, STREAM, ENV, SERVER, SINK_INFO
from test_piper_dispatcher_interruption import daemon_group

EXPECTED_ROUTE = {"sink_name": SINK, "sink_index": 42, "sink_muted": False,
                  "sink_volume_raw": {"front-left": 32768, "front-right": 32768}}
PENDING = {**STREAM, "sink": ROUTE.INVALID_PULSE_INDEX, "volume": {"mono": {"value": 0}}}
PENDING_POSITIVE = {**PENDING, "volume": {"mono": {"value": ROUTE.MAX_VOLUME}}}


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


class InitialLinkageTests(unittest.TestCase):
    def read(self, items, *, allow=False):
        with patch.object(ROUTE, "pactl_json", return_value=items):
            return ROUTE.require_stream(ENV, EXPECTED_ROUTE, 1234, allow_initial_pending=allow)

    def test_only_exact_pending_signature_and_only_explicit_opt_in(self):
        for raw in (0, 1, 32768, ROUTE.MAX_VOLUME):
            pending = {**PENDING, "volume": {"mono": {"value": raw}}}
            with self.subTest(raw=raw):
                with self.assertRaisesRegex(ValueError, "unexpected sink"):
                    self.read([pending])  # Includes the strict pre-cancel check.
                self.assertEqual(self.read([pending], allow=True), ROUTE.PendingPlaybackLink(8))
        for change in ({"sink": 43}, {"sink": -1}, {"sink": "4294967295"},
                       {"mute": True}, {"mute": 0}, {"mute": None},
                       {"corked": True}, {"corked": 0}, {"corked": None},
                       {"index": True}, {"index": -1}, {"index": ROUTE.INVALID_PULSE_INDEX},
                       {"sample_specification": "s16le 1ch 44100Hz"},
                       {"sample_specification": None}, {"volume": None},
                       {"volume": {"mono": {"value": False}}},
                       {"volume": {"mono": {"value": -1}}},
                       {"volume": {"mono": {"value": 1.0}}},
                       {"volume": {"mono": {"value": "1"}}},
                       {"volume": {"mono": {}}},
                       {"volume": {"mono": {"value": 65537}}},
                       {"volume": {"front-left": {"value": 0}}},
                       {"volume": {"mono": {"value": 0}, "front-left": {"value": 0}}}):
            with self.subTest(change=change), self.assertRaises(ValueError):
                self.read([{**PENDING, **change}], allow=True)
        for key in ("sink", "mute", "corked", "index", "sample_specification", "volume"):
            with self.subTest(missing=key), self.assertRaises(ValueError):
                self.read([{k: v for k, v in PENDING.items() if k != key}], allow=True)
        with self.assertRaisesRegex(ValueError, "Ambiguous"):
            self.read([PENDING, STREAM], allow=True)
        unrelated = {**PENDING, "properties": {"application.process.id": "999",
                                               "application.name": "unrelated"}}
        self.assertIsNone(self.read([unrelated], allow=True))
        self.assertEqual(self.read([STREAM], allow=True), 8)

    def test_invalid_index_never_verifies_as_expected_sink_or_stream(self):
        with patch.object(ROUTE, "pactl_json", side_effect=[
                SERVER, [{**SINK_INFO, "index": ROUTE.INVALID_PULSE_INDEX}]]):
            with self.assertRaisesRegex(ValueError, "Sink index unavailable"):
                ROUTE.route_snapshot(ENV, SINK)
        with self.assertRaisesRegex(ValueError, "playback stream index unavailable"):
            self.read([{**STREAM, "index": ROUTE.INVALID_PULSE_INDEX}], allow=True)
        with patch.object(ROUTE, "pactl_json", return_value=[PENDING]):
            with self.assertRaisesRegex(ValueError, "unexpected sink"):
                ROUTE.require_stream(ENV, {**EXPECTED_ROUTE, "sink_index": ROUTE.INVALID_PULSE_INDEX}, 1234)

    def test_query_timeout_reaches_actual_read_only_subprocess(self):
        with tempfile.TemporaryDirectory() as temp:
            executable = Path(temp) / "pactl"
            executable.touch()
            with patch.object(ROUTE, "PACTL", executable), \
                    patch.object(ROUTE.subprocess, "run", return_value=SimpleNamespace(
                        returncode=0, stdout=json.dumps([PENDING]).encode())) as run:
                result = ROUTE.require_stream(ENV, EXPECTED_ROUTE, 1234,
                                              allow_initial_pending=True, timeout=0.12)
            self.assertEqual(result, ROUTE.PendingPlaybackLink(8))
            self.assertEqual(run.call_args.args[0], [str(executable), "--format=json", "list", "sink-inputs"])
            self.assertEqual(run.call_args.kwargs["timeout"], 0.12)

    @contextlib.contextmanager
    def clocked(self, samples, number=1, delays=()):
        """Run real observer and validators on deterministic time and pactl samples."""
        clock = SimpleNamespace(now=0.0, sleeps=[], calls=[])
        observations = iter(samples)
        query_delays = iter(delays)

        def sleep(seconds):
            clock.sleeps.append(seconds)
            clock.now += seconds

        def query(env, *command, timeout):
            self.assertEqual(command, ("list", "sink-inputs"))
            clock.calls.append((clock.now, timeout))
            clock.now += next(query_delays, 0)
            sample = next(observations)
            if isinstance(sample, BaseException):
                raise sample
            return sample

        process = SimpleNamespace(pid=1234, poll=lambda: None)
        with patch.object(PROBE.time, "monotonic", side_effect=lambda: clock.now), \
                patch.object(PROBE.time, "sleep", side_effect=sleep), \
                patch.object(PROBE, "read_p19_logs",
                             return_value=["", daemon_group([10000]) * number]), \
                patch.object(ROUTE, "pactl_json", side_effect=query):
            trace = PROBE.StreamTrace()
            def run():
                return PROBE.wait_for_p21_stream(process, Path("unused"), ENV, EXPECTED_ROUTE, number, trace)
            yield run, clock, trace

    def test_pending_to_verified_returns_immediately_with_measured_trace(self):
        with self.clocked([[PENDING], [PENDING], [STREAM]]) as (run, clock, trace):
            self.assertEqual(run(), 8)
            self.assertAlmostEqual(clock.now, 0.04)
            self.assertEqual(clock.sleeps, [0.02, 0.02])
            self.assertAlmostEqual(clock.calls[1][1], 0.48)
            self.assertAlmostEqual(clock.calls[2][1], 0.46)
            evidence = trace.evidence()
            self.assertEqual(evidence["initial_pending_link_budget_seconds"], 0.5)
            self.assertEqual([r["observation"]["streams"][0]["sink_index"] for r in evidence["records"]],
                             [ROUTE.INVALID_PULSE_INDEX, 42])
            self.assertEqual(evidence["records"][0]["samples"], 2)
            self.assertAlmostEqual(evidence["records"][1]["first_seconds"], 0.04)

    def test_positive_pending_to_verified_returns_on_first_valid_readback(self):
        with self.clocked([[PENDING_POSITIVE], [STREAM]]) as (run, clock, trace):
            self.assertEqual(run(), 8)
            self.assertAlmostEqual(clock.now, 0.02)
            self.assertEqual(clock.sleeps, [0.02])
            records = trace.evidence()["records"]
            self.assertEqual([r["observation"]["streams"][0]["sink_index"] for r in records],
                             [ROUTE.INVALID_PULSE_INDEX, 42])
            self.assertTrue(all(r["observation"]["streams"][0]["volume"]["max_raw"] == ROUTE.MAX_VOLUME
                                for r in records))

    def test_zero_then_positive_pending_still_requires_valid_link(self):
        with self.clocked([[PENDING], [PENDING_POSITIVE], [STREAM]]) as (run, clock, trace):
            self.assertEqual(run(), 8)
            self.assertAlmostEqual(clock.now, 0.04)
            records = trace.evidence()["records"]
            self.assertEqual([r["observation"]["streams"][0]["sink_index"] for r in records],
                             [ROUTE.INVALID_PULSE_INDEX, ROUTE.INVALID_PULSE_INDEX, 42])
            self.assertEqual([r["observation"]["streams"][0]["volume"]["max_raw"] for r in records],
                             [0, ROUTE.MAX_VOLUME, ROUTE.MAX_VOLUME])

    def test_changing_pending_volume_cannot_renew_budget(self):
        with self.clocked([[PENDING_POSITIVE], [PENDING]] * 15) as (run, clock, trace):
            with self.assertRaisesRegex(ValueError, "did not resolve"):
                run()
            self.assertAlmostEqual(clock.now, 0.5)
            self.assertTrue(all(start + timeout <= 0.500001
                                for start, timeout in clock.calls[1:]))
            self.assertFalse(any(r["observation"]["streams"][0]["sink_index"] == 42
                                 for r in trace.evidence()["records"]))

    def test_valid_first_observation_no_wait(self):
        with self.clocked([[STREAM]]) as (run, clock, trace):
            self.assertEqual(run(), 8)
            self.assertEqual(clock.sleeps, [])
            self.assertEqual(len(clock.calls), 1)

    def test_pending_expires_without_reset_or_retry(self):
        with self.clocked([[PENDING]] * 30) as (run, clock, trace):
            with self.assertRaisesRegex(ValueError, "did not resolve"):
                run()
            self.assertAlmostEqual(clock.now, 0.5)
            self.assertTrue(all(start + timeout <= 0.500001
                                for start, timeout in clock.calls[1:]))
            self.assertEqual(len(trace.evidence()["records"]), 1)
            self.assertGreater(len(clock.calls), 1)

    def test_pending_budget_never_extends_overall_deadline(self):
        # Start the original 5 s deadline before the first slow readback.
        with patch.object(PROBE, "P19_TIMEOUT", 0.06):
            with self.clocked([[PENDING]] * 5, delays=[0.05]) as (run, clock, trace):
                with self.assertRaisesRegex(ValueError, "did not resolve"):
                    run()
                self.assertAlmostEqual(clock.now, 0.06)
                self.assertEqual(len(clock.calls), 1)

    def test_no_late_valid_pass_and_query_timeout_propagates(self):
        with self.clocked([[PENDING], [STREAM]], delays=[0, 0.49]) as (run, clock, trace):
            with self.assertRaisesRegex(ValueError, "did not resolve"):
                run()
            self.assertEqual(len(clock.calls), 2)
        with self.clocked([[PENDING], subprocess.TimeoutExpired("pactl", 0.48)]) as (run, clock, trace):
            with self.assertRaisesRegex(ValueError, "linkage query timed out"):
                run()
            self.assertEqual(len(clock.calls), 2)

    def test_pending_does_not_mask_unsafe_or_changed_observations(self):
        for items, error in (([{**STREAM, "sink": 43}], "unexpected sink"),
                             ([{**STREAM, "mute": True}], "stream muted"),
                             ([{**STREAM, "volume": {"mono": {"value": 0}}}], "volume is zero"),
                             ([{**PENDING, "index": 9}], "identity changed"),
                             ([{**STREAM, "index": 9}], "disappeared or changed"),
                             ([{**STREAM, "corked": True}], "disappeared or changed"),
                             ([{**PENDING_POSITIVE, "mute": True}], "unexpected sink"),
                             ([{**PENDING_POSITIVE, "volume": {"mono": {"value": 65537}}}],
                              "unexpected sink"),
                             ([], "disappeared or changed"),
                             ([PENDING, STREAM], "Ambiguous")):
            with self.subTest(items=items), self.clocked([[PENDING], items]) as (run, clock, trace):
                with self.assertRaisesRegex(ValueError, error):
                    run()
                self.assertEqual(len(clock.calls), 2)
                self.assertAlmostEqual(clock.now, 0.02)

    def test_no_pending_grace_after_first_verified_request(self):
        for number in (2, 3):
            for pending in (PENDING, PENDING_POSITIVE):
                with self.subTest(number=number, pending=pending), \
                        self.clocked([[pending]], number) as (run, clock, trace):
                    with self.assertRaisesRegex(ValueError, "unexpected sink"):
                        run()
                    self.assertEqual(clock.sleeps, [])
                    self.assertEqual(len(clock.calls), 1)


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
