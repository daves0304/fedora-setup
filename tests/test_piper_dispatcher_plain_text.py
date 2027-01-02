"""P29 text boundary, warm adapter, cancellation and synthetic qualification."""
import contextlib
import hashlib
import importlib.util
import io
import json
import os
import socket
from pathlib import Path
import threading
import time
from types import SimpleNamespace
import unicodedata
import unittest
from unittest.mock import Mock, patch

from test_piper_dispatcher_handshake import PROBE
from test_piper_dispatcher_interruption import frame, daemon_group
from test_piper_dispatcher_async import CLEAR, DISCARD
from test_piper_dispatcher_rate import INIT
from test_piper_engine import MODULE as ENGINE
import test_piper_dispatcher_echo as echo
import test_piper_dispatcher_reliability as reliability

PATH = Path(__file__).resolve().parents[1] / "roles/fedora_accessibility_speech/files/piper_dispatcher_text.py"
spec = importlib.util.spec_from_file_location("plain_text_adapter", PATH)
ADAPTER = importlib.util.module_from_spec(spec)
spec.loader.exec_module(ADAPTER)


def settings(**overrides):
    values = {**ADAPTER.FIXED_SETTINGS, "rate": "0", "volume": "100", **overrides}
    return ("SET\n" + "".join(f"{k}={v}\n" for k, v in values.items()) + ".\n").encode()


def speech(envelope):
    return ("SPEAK\n" + envelope + "\n.\n").encode()


class TextBoundaryTests(unittest.TestCase):
    def test_literal_punctuation_and_exact_once_escaping(self):
        for wire, text in (
            ("<speak>Café résumé.<mark name=\"__spd_0\"/> Next?!<mark name=\"__spd_1\"/> &lt;tag&gt; &amp; &amp;lt;</speak>",
             "Café résumé. Next?! <tag> & &lt;"),
            ("<speak>one\n.\nsecond\tline; comma, question?</speak>", "one\n.\nsecond\tline; comma, question?"),
            ("<speak>&lt;speak&gt; &amp;#65; &lt;mark name=\"__spd_0\"/&gt;</speak>",
             '<speak> &#65; <mark name="__spd_0"/>'),
            ("<speak>Hi.<mark name=\"__spd_0\"/>&amp; there</speak>", "Hi.& there"),
        ):
            self.assertEqual(ADAPTER.text_from_envelope(wire), text)

    def test_unsupported_or_malformed_markup_refused(self):
        for wire in ("Hi", "<speak/>", '<speak lang="en">Hi</speak>', "<speak> </speak>",
                     "<speak><break/></speak>", "<speak>&quot;</speak>", "<speak>&#65;</speak>",
                     "<speak><!DOCTYPE x></speak>", "<speak>a & b</speak>", "<speak>a > b</speak>",
                     "<speak>a\x00b</speak>", "<speak>a\x1bb</speak>",
                     '<speak>Hi.<mark name="__spd_1"/> Next</speak>',
                     '<speak>Hi<mark name="__spd_0"/> Next</speak>',
                     '<speak>Hi.<mark name="__spd_0"/>Next</speak>',
                     '<speak>Hi.<mark name="__spd_0"/><mark name="__spd_1"/> Next</speak>',
                     '<speak>Hi.<mark name="__spd_0"/> Next.<mark name="__spd_0"/> Again</speak>'):
            with self.subTest(wire=wire), self.assertRaises(ADAPTER.TextRefused):
                ADAPTER.text_from_envelope(wire)

    def test_character_limit_applies_after_decoding(self):
        self.assertEqual(ADAPTER.text_from_envelope("<speak>" + "&amp;" * 4096 + "</speak>"), "&" * 4096)
        with self.assertRaises(ADAPTER.TextRefused):
            ADAPTER.text_from_envelope("<speak>" + "é" * 4097 + "</speak>")

    def test_wire_framing_utf8_crlf_and_dot_stuffing(self):
        stream = io.BytesIO("<speak>Café\r\n..\r\n...prefix\r\n</speak>\r\n.\r\nSTOP\r\n".encode())
        self.assertEqual(ADAPTER.read_message(stream), "<speak>Café\n.\n..prefix\n</speak>")
        self.assertEqual(ADAPTER.read_line(stream), "STOP")

    def test_wire_limits_and_unsafe_framing_fail_closed(self):
        for wire in (b"\xff\n.\n", b"line", b"line\n", b".not-stuffed\n.\n", b"x" * 65536 + b"\n.\n",
                     b"x\n" * 513 + b".\n", b"x" * 40000 + b"\n" + b"x" * 30000 + b"\n.\n"):
            with self.subTest(size=len(wire)), self.assertRaises(ADAPTER.ProtocolError):
                ADAPTER.read_message(io.BytesIO(wire))

    def test_settings_exact_and_bounded(self):
        values = {**ADAPTER.FIXED_SETTINGS, "rate": "-100", "volume": "0"}
        self.assertEqual(ADAPTER.settings_pair(values), (-100, 0))
        self.assertEqual(ADAPTER.settings_pair({**values, "synthesis_voice": ADAPTER.VOICE}), (-100, 0))
        for override in ({"rate": "101"}, {"rate": "-101"}, {"rate": "-0"}, {"volume": "+1"},
                         {"volume": "00"}, {"punctuation_mode": "all"}, {"language": "en-us"},
                         {"pitch": "1"}, {"spelling_mode": "on"}, {"cap_let_recogn": "icon"},
                         {"synthesis_voice": "other"}, {"unknown": "1"}):
            with self.subTest(override=override), self.assertRaises(ADAPTER.TextRefused):
                ADAPTER.settings_pair({**values, **override})
        with self.assertRaises(ADAPTER.TextRefused):
            ADAPTER.settings_pair({k: v for k, v in values.items() if k != "pitch_range"})


class AdapterTests(unittest.TestCase):
    def test_bad_complete_requests_do_not_synthesize_or_log_input(self):
        voice = SimpleNamespace(config=SimpleNamespace(sample_rate=22050))
        out, log, loads, calls = io.StringIO(), io.StringIO(), [], []
        private = "SecretSensitiveString"
        data = (INIT.encode() + settings() + speech(f"<speak><foo>{private}</foo></speak>")
                + speech(f"<speak>{private}</speak>") + settings(pitch="9")
                + speech(f"<speak>{private}</speak>") + b"QUIT\n")
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(log):
            ADAPTER.serve(io.BytesIO(data), lambda: loads.append(1) or voice,
                          lambda v: SimpleNamespace(synthesize=lambda *a, **kw: calls.append(a)),
                          lambda x: self.fail("unexpected PCM"))
        self.assertEqual(loads, [1])
        self.assertEqual(calls, [])
        self.assertEqual(out.getvalue().count("301 ERROR CANT SPEAK"), 3)
        self.assertIn("210 OK QUIT", out.getvalue())
        self.assertNotIn(private, out.getvalue() + log.getvalue())
        self.assertEqual(log.getvalue(), "")

    def test_warm_variable_text_and_stop_on_real_pipe_then_recovery(self):
        out, log, errors, loads, emitted, fatal, calls = io.StringIO(), io.StringIO(), [], [], [], [], []
        claimed, release = threading.Event(), threading.Event()

        class FakeEngine:
            def synthesize(self, text, consume, cancelled, *, length_scale_multiplier, volume_gain):
                calls.append((text, length_scale_multiplier, volume_gain))
                cancelled()
                pcm = b"\x01\x00" * 10000
                consume(pcm)
                return {"outcome": "cancelled" if cancelled() else "completed",
                        "pcm_bytes": len(pcm), "length_scale": length_scale_multiplier, "volume_gain": volume_gain}

        def emit(piece):
            emitted.append(piece)
            if len(calls) == 2:
                claimed.set()
                if not release.wait(2):
                    raise RuntimeError("test did not release blocked emit")

        def wait_for(needle, source):
            deadline = time.monotonic() + 2
            while time.monotonic() < deadline:
                if needle in source.getvalue():
                    return
                if fatal or errors:
                    self.fail(f"adapter failure: {fatal} {errors}")
                time.sleep(0.002)
            self.fail(f"missing {needle}: {source.getvalue()}")

        def serve(stream):
            try:
                ADAPTER.serve(stream, lambda: loads.append(1) or SimpleNamespace(config=SimpleNamespace(sample_rate=22050)),
                              lambda _: FakeEngine(), emit, evidence=True, fatal=fatal.append)
            except Exception as exc:
                errors.append(exc)

        r, w = os.pipe()
        with os.fdopen(r, "rb") as reader, os.fdopen(w, "wb", buffering=0) as writer, \
                contextlib.redirect_stdout(out), contextlib.redirect_stderr(log):
            worker = threading.Thread(target=serve, args=(reader,), daemon=True)
            worker.start()
            try:
                writer.write(INIT.encode() + settings() + speech("<speak>First phrase.</speak>"))
                wait_for("702 END", out)
                writer.write(settings(rate="-100", volume="0") + speech("<speak>Different café.</speak>"))
                self.assertTrue(claimed.wait(2))
                writer.write(b"STOP\n")
                wait_for("P29_STOP 2", log)
                release.set()
                wait_for("703 STOP", out)
                writer.write(settings(volume="100") + speech("<speak>Recovery &amp; reset.</speak>"))
                wait_for("P29_RESULT 3 completed", log)
                writer.write(b"QUIT\n")
                worker.join(2)
                self.assertFalse(worker.is_alive())
            finally:
                release.set()
        self.assertEqual(errors + fatal, [])
        self.assertEqual(loads, [1])
        self.assertEqual(calls, [("First phrase.", 1., 1.), ("Different café.", 2., .5),
                                 ("Recovery & reset.", 1., 1.)])
        self.assertEqual(len(emitted), 5)  # Two frames, one claimed before STOP, two recovery frames.
        self.assertNotIn("Different café", log.getvalue())

    def test_nonqualification_engine_error_never_logs_exception_text(self):
        def fail(*args, **kwargs):
            raise ValueError("secret text from native exception")
        out, log, fatal = io.StringIO(), io.StringIO(), []
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(log):
            worker = ADAPTER.TextWorker(SimpleNamespace(synthesize=fail), lambda _: None, fatal=fatal.append)
            worker.start("secret request", (0, 100))
            worker.worker.join(1)
        self.assertEqual(fatal, [1])
        self.assertEqual(log.getvalue(), "P29_ERROR synthesis_failed\n")


    def test_binary_server_audio_frame_matches_accepted_wire_format(self):
        pcm = b"\x00\x0a\x7d\x01" * 200
        buf = io.BytesIO()
        from test_piper_dispatcher_handshake import MODULE as FIXTURE
        with patch.object(ADAPTER.sys, "stdout", SimpleNamespace(buffer=buf)):
            ADAPTER.emit_pcm(pcm)
        self.assertEqual(buf.getvalue(), next(FIXTURE.audio_frames(pcm)))
        for invalid in (b"", b"a", b"\x00" * 10002):
            with self.assertRaises(ADAPTER.ProtocolError):
                ADAPTER.emit_pcm(invalid)


class ProbeEvidenceTests(unittest.TestCase):
    def fixture(self, manual=None):
        lines = ["P29_MODEL_LOADED"]
        parts = []
        sizes_by_case = {None: (10000, 20000, 4000, 10000, 20000, 10000, 10000),
                         "pronunciation": (10000, 10000, 10000),
                         "recovery": (20000, 10000, 10000)}
        for n, ((text, rate, volume, cancel), size) in enumerate(
                zip(PROBE.p29_cases(manual), sizes_by_case[manual]), 1):
            data = unicodedata.normalize("NFKC", text).encode("utf-8")
            lines += [f"P29_START {n} {rate} {volume} {len(data)} {hashlib.sha256(data).hexdigest()}", f"P29_ENTER {n}"]
            sizes = [min(10000, size - i) for i in range(0, size, 10000)]
            gain = (volume + 100) / 200
            peak = int(32767 * gain)
            lines += [f"P29_FRAME {n} {s} {peak} {peak**2}" for s in sizes]
            if cancel:
                lines.append(f"P29_STOP {n}")
            lines.append(f"P29_RESULT {n} {'cancelled' if cancel else 'completed'} {size} {len(sizes)} "
                         f"{size} {'12345' if cancel else '-'} {2**(-rate/100)} {gain}")
            parts.append(daemon_group(sizes[:1]) + DISCARD + CLEAR if cancel else daemon_group(sizes))
        return "\n".join(lines) + "\n", "".join(parts)

    def evidence(self, module, daemon, audible=False, manual=None):
        with patch.object(PROBE, "read_p19_logs", return_value=[module, daemon]), \
                patch.object(PROBE, "require_pulse_backend"):
            return PROBE.p29_evidence(Path("unused"), audible=audible, manual=manual)

    def test_exact_synthetic_sample_and_frame_accounting(self):
        result = self.evidence(*self.fixture())
        self.assertTrue(result["text_identity_verified"])
        self.assertEqual(result["module_requests"], 7)
        self.assertEqual(result["requests"][4]["dispatcher_discarded_frames"], 1)
        self.assertEqual(result["requests"][5]["module_pcm_peak"], 0)

    def test_refuse_digest_unexpected_command_mute_and_missing_queue_clear(self):
        module, daemon = self.fixture()
        mutations = ((module.replace("P29_START 1 0 100", "P29_START 1 1 100"), daemon),
                     (module, daemon.replace("|SPEAK\n", "|KEY\n", 1)),
                     (module, daemon.replace(CLEAR, "")),
                     (module.replace("P29_FRAME 6 10000 0 0", "P29_FRAME 6 10000 1 1"), daemon),
                     (module + "P29_ERROR synthesis_failed\n", daemon),
                     (module, daemon + "Got audio: eventually 10000 bytes\n"),
                     (module.replace("P29_STOP 5\n", ""), daemon))
        for m, d in mutations:
            with self.subTest(mutation=(m != module, d != daemon)), self.assertRaises(ValueError):
                self.evidence(m, d)

    def test_manual_evidence_only_claims_tested_subset(self):
        for scenario in ("pronunciation", "recovery"):
            with self.subTest(scenario=scenario):
                module, daemon = self.fixture(scenario)
                result = self.evidence(module, daemon, audible=True, manual=scenario)
                self.assertTrue(result["text_identity_verified"])
                self.assertFalse(result["duration_order_verified"])
                self.assertEqual(result["module_requests"], 3)
                self.assertEqual(result["mute_pcm_zero_verified"], scenario == "recovery")
                if scenario == "recovery":
                    self.assertEqual(result["requests"][0]["outcome"], "cancelled")
                    self.assertEqual(result["requests"][1]["module_pcm_peak"], 0)
                with self.assertRaises(ValueError):
                    self.evidence(module, daemon, audible=True)
                with self.assertRaises(ValueError):
                    self.evidence(module, daemon, audible=False, manual=scenario)

    def test_manual_recovery_requires_queue_clear_and_mute(self):
        module, daemon = self.fixture("recovery")
        for m, d in ((module, daemon.replace(CLEAR, "")),
                     (module.replace("P29_FRAME 2 10000 0 0", "P29_FRAME 2 10000 1 1"), daemon)):
            with self.assertRaises(ValueError):
                self.evidence(m, d, audible=True, manual="recovery")

    def test_completed_native_synthesis_requires_daemon_owned_cancel_evidence(self):
        module, daemon = self.fixture()
        module = module.replace("P29_STOP 5\n", "").replace(
            "P29_RESULT 5 cancelled 20000 2 20000 12345", "P29_RESULT 5 completed 20000 2 20000 -")
        with self.assertRaises(ValueError):
            self.evidence(module, daemon, audible=True)
        daemon = daemon.replace(CLEAR, CLEAR + "module is already done, stop speak_queue directly\n")
        with self.assertRaises(ValueError):
            self.evidence(module, daemon)
        self.assertEqual(self.evidence(module, daemon, audible=True)["requests"][4]["outcome"], "completed")


class ProbeQueryTests(unittest.TestCase):
    def data(self, manual=None):
        data = frame(216) + frame(202) + frame(220) * 3
        data += b"".join(frame(code) for code in (201, 209, 205, 219, 204, 207, 206))
        data += frame(251, "en-gb") + frame(251, "none")
        for n, (_, rate, volume, cancel) in enumerate(PROBE.p29_cases(manual), 1):
            data += frame(203) + frame(218) + frame(251, rate) + frame(251, volume)
            data += frame(230) + frame(225, n) + frame(701, n, 7)
            data += frame(213) + frame(703, n, 7) if cancel else frame(702, n, 7)
        return data + frame(251, 0) + frame(251, 100) + frame(251, "en-gb") + frame(251, "none")

    def test_private_text_query_utf8_multiline_and_observed_cancellation(self):
        client = echo.EchoClientTests().client(self.data())
        with patch.object(PROBE.socket, "socket", return_value=client), \
                patch.object(PROBE, "wait_for_p29_pcm") as gate:
            result = PROBE.p29_query(Path("endpoint"), Path("unused"))
        self.assertEqual([r["message_id"] for r in result["requests"]], list(range(1, 8)))
        gate.assert_called_once_with(Path("unused"), 5)
        self.assertIn("Café résumé.\r\n..\r\nRead <tag> & continue.\r\n.\r\n".encode(), client.sent)
        self.assertIn(b"SET SELF PUNCTUATION NONE\r\n", client.sent)
        self.assertEqual(client.sent.count(b"CANCEL SELF\r\n"), 1)

    def audible_client(self, fail_on_fourth=False, wrong_identity=False):
        data = self.data()
        if wrong_identity:
            data = data.replace(frame(702, 4, 7), frame(702, 5, 7))
        client = echo.EchoClientTests().client(data)
        timeouts, observations = [], []
        client.settimeout = timeouts.append
        original_read = client.stream.readline

        def read_line(*args):
            line = original_read(*args)
            observations.append((line, timeouts[-1]))
            if line == b"702-4\r\n":
                # Reproduce the observed 223232-byte passage: 5.06 seconds
                # of real audio, longer than the normal control timeout.
                if fail_on_fourth or timeouts[-1] < 223232 / (22050 * 2):
                    raise socket.timeout()
            return line

        client.stream.readline = read_line
        return client, timeouts, observations

    def run_audible_client(self, client):
        with patch.object(PROBE.socket, "socket", return_value=client), \
                patch.object(PROBE, "wait_for_p21_stream", return_value=42), \
                patch.object(PROBE.AUDIO_ROUTE, "require_stream", return_value=42), \
                patch.object(PROBE.time, "sleep"):
            return PROBE.p29_query(Path("endpoint"), Path("unused"),
                                   proc=SimpleNamespace(pid=1234), env={}, route={})

    def test_audible_end_uses_pcm_bound_and_other_events_keep_control_timeout(self):
        client, timeouts, observations = self.audible_client()
        result = self.run_audible_client(client)
        self.assertEqual(PROBE.P29_PCM_LIMIT_BYTES, ENGINE.MAX_PCM)
        self.assertEqual(result["playback_end_budget_seconds"],
                         ENGINE.MAX_PCM / (ENGINE.SAMPLE_RATE * 2) + PROBE.P19_TIMEOUT)
        for line, timeout in observations:
            if line.startswith(b"702"):
                self.assertGreater(timeout, 223232 / (22050 * 2))
                self.assertLessEqual(timeout, PROBE.P29_AUDIBLE_END_BUDGET)
            elif line:
                self.assertEqual(timeout, PROBE.P19_TIMEOUT)
        self.assertEqual(timeouts[-1], PROBE.P19_QUIET_SECONDS)
        self.assertEqual(client.sent.count(b"CANCEL SELF\r\n"), 1)
        self.assertEqual(len(result["requests"]), 7)

    def test_audible_end_still_fails_on_timeout_and_restores_control_budget(self):
        client, timeouts, _ = self.audible_client(fail_on_fourth=True)
        with self.assertRaisesRegex(ValueError, "request 4 timed out awaiting playback END"):
            self.run_audible_client(client)
        self.assertEqual(timeouts[-1], PROBE.P19_TIMEOUT)
        self.assertNotIn(b"CANCEL SELF\r\n", client.sent)

    def test_audible_end_still_requires_exact_message_identity(self):
        client, timeouts, _ = self.audible_client(wrong_identity=True)
        with self.assertRaisesRegex(ValueError, "request 4 wrong playback END identity"):
            self.run_audible_client(client)
        self.assertEqual(timeouts[-1], PROBE.P19_TIMEOUT)

    def test_manual_cases_are_gated_individually_with_no_automatic_gap(self):
        route = reliability.EXPECTED_ROUTE
        for scenario in ("pronunciation", "recovery"):
            client = echo.EchoClientTests().client(self.data(scenario))
            gates = []
            def permit(name, n, prompts):
                self.assertEqual(name, scenario)
                self.assertEqual(client.sent.count(b"SPEAK\r\n"), n - 1)
                gates.append(n)
            with self.subTest(scenario=scenario), patch.object(PROBE.socket, "socket", return_value=client), \
                    patch.object(PROBE, "p29_wait_for_enter", side_effect=permit), \
                    patch.object(PROBE.AUDIO_ROUTE, "route_snapshot", return_value=route) as snapshot, \
                    patch.object(PROBE, "wait_for_p21_stream", return_value=42), \
                    patch.object(PROBE.AUDIO_ROUTE, "require_stream", return_value=42), \
                    patch.object(PROBE.time, "sleep") as sleep:
                result = PROBE.p29_query(Path("endpoint"), Path("unused"),
                                proc=SimpleNamespace(pid=1234), env={}, route=route, manual=scenario, prompts=Mock())
            self.assertEqual(gates, [1, 2, 3])
            self.assertEqual(snapshot.call_count, 3)
            sleep.assert_not_called()
            self.assertEqual(result["operator_enter_confirmations"], 3)
            self.assertEqual(client.sent.count(b"CANCEL SELF\r\n"), int(scenario == "recovery"))
            if scenario == "pronunciation":
                self.assertIn("Café résumé. Read tag and continue.\r\n.\r\n".encode(), client.sent)
                self.assertIn("Café résumé.\r\n..\r\nRead tag and continue.\r\n.\r\n".encode(), client.sent)
                self.assertIn("Café résumé.\r\n..\r\nRead <tag> & continue.\r\n.\r\n".encode(), client.sent)

    def test_manual_independent_prompt_finishes_before_enter_and_speak(self):
        route = reliability.EXPECTED_ROUTE
        client = echo.EchoClientTests().client(self.data("pronunciation"))
        events = []
        def announce(text, label):
            n = int(label[-1])
            self.assertEqual(client.sent.count(b"SPEAK\r\n"), n - 1)
            self.assertIn("Press Enter", text)
            events.append(("prompt", n))
        def enter():
            n = len(events) // 2 + 1
            self.assertEqual(events[-1], ("prompt", n))
            self.assertEqual(client.sent.count(b"SPEAK\r\n"), n - 1)
            events.append(("enter", n))
            return "\n"
        with patch.object(PROBE.socket, "socket", return_value=client), \
                patch.object(PROBE.sys, "stdin", SimpleNamespace(readline=enter)), \
                contextlib.redirect_stderr(io.StringIO()), \
                patch.object(PROBE.AUDIO_ROUTE, "route_snapshot", return_value=route), \
                patch.object(PROBE, "wait_for_p21_stream", return_value=42):
            PROBE.p29_query(Path("endpoint"), Path("unused"), proc=SimpleNamespace(pid=1234),
                            env={}, route=route, manual="pronunciation", prompts=SimpleNamespace(speak=announce))
        self.assertEqual(events, [("prompt", 1), ("enter", 1), ("prompt", 2), ("enter", 2),
                                  ("prompt", 3), ("enter", 3)])

    def test_manual_prompt_failure_prevents_enter_and_speech(self):
        route = reliability.EXPECTED_ROUTE
        client = echo.EchoClientTests().client(self.data("pronunciation"))
        reader = Mock()
        with patch.object(PROBE.socket, "socket", return_value=client), \
                patch.object(PROBE.sys, "stdin", reader), contextlib.redirect_stderr(io.StringIO()):
            with self.assertRaisesRegex(ValueError, "prompt failed"):
                PROBE.p29_query(Path("endpoint"), Path("unused"), proc=SimpleNamespace(pid=1234),
                                env={}, route=route, manual="pronunciation",
                                prompts=SimpleNamespace(speak=Mock(side_effect=ValueError("prompt failed"))))
        reader.readline.assert_not_called()
        self.assertNotIn(b"SPEAK\r\n", client.sent)

    def test_manual_route_change_after_enter_refuses_before_speech(self):
        route = reliability.EXPECTED_ROUTE
        client = echo.EchoClientTests().client(self.data("pronunciation"))
        with patch.object(PROBE.socket, "socket", return_value=client), \
                patch.object(PROBE, "p29_wait_for_enter"), \
                patch.object(PROBE.AUDIO_ROUTE, "route_snapshot", return_value={**route, "sink_muted": True}):
            with self.assertRaisesRegex(ValueError, "route changed"):
                PROBE.p29_query(Path("endpoint"), Path("unused"), proc=SimpleNamespace(pid=1234),
                                env={}, route=route, manual="pronunciation", prompts=Mock())
        self.assertNotIn(b"SPEAK\r\n", client.sent)

    def test_manual_enter_accepts_blank_only_and_eof_aborts(self):
        output = io.StringIO()
        with patch.object(PROBE.sys, "stdin", io.StringIO("not enter\n\n")), \
                contextlib.redirect_stderr(output):
            PROBE.p29_wait_for_enter("pronunciation", 2, Mock())
        self.assertIn("Pronunciation 2 of 3", output.getvalue())
        self.assertIn("Sample not started", output.getvalue())
        self.assertNotIn("not enter", output.getvalue())
        with patch.object(PROBE.sys, "stdin", io.StringIO("")), contextlib.redirect_stderr(io.StringIO()):
            with self.assertRaisesRegex(ValueError, "input closed"):
                PROBE.p29_wait_for_enter("recovery", 1, Mock())

    def test_manual_requires_local_terminal_not_ssh_or_redirected_input(self):
        for stdin, stderr, env in ((False, True, {}), (True, False, {}),
                                    (True, True, {"SSH_CONNECTION": "example"})):
            with self.subTest(stdin=stdin, stderr=stderr, env=env), \
                    patch.object(PROBE.sys, "stdin", SimpleNamespace(isatty=lambda: stdin)), \
                    patch.object(PROBE.sys, "stderr", SimpleNamespace(isatty=lambda: stderr)), \
                    patch.dict(PROBE.os.environ, env, clear=True):
                with self.assertRaisesRegex(ValueError, "local interactive"):
                    PROBE.p29_require_local_terminal()
        with patch.object(PROBE.sys, "stdin", SimpleNamespace(isatty=lambda: True)), \
                patch.object(PROBE.sys, "stderr", SimpleNamespace(isatty=lambda: True)), \
                patch.dict(PROBE.os.environ, {}, clear=True):
            PROBE.p29_require_local_terminal()
        with self.assertRaises(PROBE.INFERENCE.InferenceError):
            PROBE.qualify(Path("unused"), plain_text_test=True, plain_text_manual="recovery")
        with self.assertRaises(ValueError):
            PROBE.p29_cases("unknown")

    def test_manual_subset_result_does_not_claim_full_qualification(self):
        route = reliability.EXPECTED_ROUTE
        for scenario in ("pronunciation", "recovery"):
            with self.subTest(scenario=scenario), \
                    reliability.QualificationIntegrationTests().isolated([route, route]), \
                    patch.object(PROBE, "p29_require_local_terminal") as local, \
                    patch.object(PROBE.MANUAL_PROMPTS, "require_prerequisites"), \
                    patch.object(PROBE.MANUAL_PROMPTS, "ManualPrompts") as factory, \
                    patch.object(PROBE, "p29_query", return_value={"requests": []}) as query, \
                    patch.object(PROBE, "p29_evidence", return_value={}) as evidence:
                factory.return_value.evidence.return_value = {"completed_prompts": 4}
                result = PROBE.qualify(Path("unused"), plain_text_audio_sink=reliability.SINK,
                                       plain_text_manual=scenario)
            factory.return_value.speak.assert_called_once_with(
                "Machine checks passed. Listening assessment still required.", "machine-pass")
            local.assert_called_once()
            self.assertEqual(query.call_args.kwargs["manual"], scenario)
            self.assertEqual(evidence.call_args.kwargs["manual"], scenario)
            self.assertFalse(result["full_p29_sequence_tested"])
            self.assertTrue(result["operator_enter_required"])
            self.assertEqual(result["protocol_interruption_tested"], scenario == "recovery")
            self.assertFalse(result["speech_rate_protocol_tested"])

    def test_manual_failure_is_announced_only_after_safe_cleanup(self):
        route = reliability.EXPECTED_ROUTE
        with reliability.QualificationIntegrationTests().isolated([route, route]) as (_, stop, gone, _), \
                patch.object(PROBE, "p29_require_local_terminal"), \
                patch.object(PROBE.MANUAL_PROMPTS, "require_prerequisites"), \
                patch.object(PROBE.MANUAL_PROMPTS, "ManualPrompts") as factory, \
                patch.object(PROBE, "p29_query", side_effect=ValueError("candidate failed")):
            channel = factory.return_value
            channel.total, channel.failed = 1, False
            channel.evidence.return_value = {"completed_prompts": 2}
            def announce(text, label):
                stop.assert_called_once()
                gone.assert_called_once()
                self.assertEqual(label, "machine-fail")
                self.assertEqual(text, "Machine checks failed. Test stopped.")
            channel.speak.side_effect = announce
            with self.assertRaisesRegex(PROBE.DISPATCHER.QualificationError, "candidate failed") as caught:
                PROBE.qualify(Path("unused"), plain_text_audio_sink=reliability.SINK,
                              plain_text_manual="pronunciation")
            channel.speak.assert_called_once()
            self.assertEqual(caught.exception.diagnostics["independent_instructions"]["completed_prompts"], 2)

    def test_manual_operator_abort_preserves_cleanup(self):
        route = reliability.EXPECTED_ROUTE
        with reliability.QualificationIntegrationTests().isolated([route, route]) as (_, stop, gone, snapshot), \
                patch.object(PROBE, "p29_require_local_terminal"), \
                patch.object(PROBE.MANUAL_PROMPTS, "require_prerequisites"), \
                patch.object(PROBE.MANUAL_PROMPTS, "ManualPrompts") as factory, \
                patch.object(PROBE, "p29_query", side_effect=KeyboardInterrupt):
            with self.assertRaises(PROBE.DISPATCHER.QualificationError) as caught:
                PROBE.qualify(Path("unused"), plain_text_audio_sink=reliability.SINK,
                               plain_text_manual="pronunciation")
        stop.assert_called_once()
        gone.assert_called_once()
        self.assertEqual(snapshot.call_count, 2)
        self.assertTrue(caught.exception.diagnostics["audio_cleanup"]["audio_route_unchanged_at_readback"])
        self.assertEqual(str(caught.exception), "KeyboardInterrupt")
        factory.return_value.speak.assert_not_called()

    def test_native_cancellation_gate_requires_decoded_pcm_and_live_worker(self):
        with patch.object(PROBE, "read_p19_logs", return_value=["P29_ENTER 5\n",
                          daemon_group([]) * 4 + daemon_group([10000])]):
            PROBE.wait_for_p29_pcm(Path("unused"), 5)
        with patch.object(PROBE, "read_p19_logs", return_value=["P29_ENTER 5\nP29_RESULT 5 completed",
                          daemon_group([]) * 4 + daemon_group([10000])]):
            with self.assertRaisesRegex(ValueError, "missed ungated"):
                PROBE.wait_for_p29_pcm(Path("unused"), 5)

    def test_refuses_unlisted_qualification_text_and_conflicting_modes(self):
        with self.assertRaises(ValueError):
            PROBE.p29_submit(None, "private text not in qualification")
        for mode in ({"pcm_test": True}, {"echo_test": True}, {"plain_text_audio_sink": "sink"}):
            with self.assertRaises(PROBE.INFERENCE.InferenceError):
                PROBE.qualify(Path("unused"), plain_text_test=True, **mode)

    def test_stages_separate_candidate_and_no_symbol_preprocessor(self):
        with reliability.QualificationIntegrationTests().isolated([]) as (spawn, stop, gone, snapshot):
            def inspect(endpoint, root, **kwargs):
                self.assertEqual((root / "modules/qualification_piper").read_bytes(), PATH.read_bytes())
                self.assertIn('SymbolsPreproc "none"', (root / "config/speechd.conf").read_text())
                config = json.loads((root / "config/modules/qualification-piper.json").read_text())
                self.assertEqual(set(config), {"verified_model", "engine", "qualification_evidence"})
                self.assertTrue(config["qualification_evidence"])
                return {"requests": []}
            with patch.object(PROBE, "p29_query", side_effect=inspect), \
                    patch.object(PROBE, "p29_evidence", return_value={}):
                result = PROBE.qualify(Path("unused"), plain_text_test=True)
            self.assertTrue(result["plain_text_adapter_tested"])
            self.assertFalse(result["punctuation_level_control_tested"])
            self.assertFalse(result["activation_authorized"])
            stop.assert_called_once()
            gone.assert_not_called()
            snapshot.assert_not_called()

    def test_explicit_audible_mode_revalidates_and_cleans_route(self):
        route = reliability.EXPECTED_ROUTE
        with reliability.QualificationIntegrationTests().isolated([route, route]) as (spawn, stop, gone, snapshot):
            with patch.object(PROBE, "p29_query", return_value={"requests": []}) as query, \
                    patch.object(PROBE, "p29_evidence", return_value={}) as evidence:
                result = PROBE.qualify(Path("unused"), plain_text_audio_sink=reliability.SINK)
            self.assertEqual(query.call_args.kwargs["route"], route)
            self.assertTrue(evidence.call_args.kwargs["audible"])
            self.assertTrue(result["operator_audibility_confirmation_required"])
            self.assertTrue(result["private_playback_stream_removed"])
            self.assertFalse(result["audible_playback_tested"])
            stop.assert_called_once()
            gone.assert_called_once()


if __name__ == "__main__":
    unittest.main()
