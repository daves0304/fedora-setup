"""P28 controlled first-frame mixed echo cancellation, recovery and queue evidence."""
import contextlib
import io
import json
import os
from pathlib import Path
from types import SimpleNamespace
import threading
import time
import unittest
from unittest.mock import patch

from test_piper_dispatcher_handshake import MODULE, PROBE
from test_piper_dispatcher_interruption import frame
from test_piper_dispatcher_rate import INIT
from test_piper_dispatcher_async import CLEAR, DISCARD
from test_piper_engine import MODULE as ENGINE
import test_piper_dispatcher_echo as echo
import test_piper_dispatcher_reliability as reliability

EVENTS = (("CHAR", "a", "A"), ("KEY", "left", "left arrow"), ("CHAR", "7", "seven"),
          ("CHAR", ".", "full stop"), ("KEY", "shift_a", "shift A"),
          ("SPEAK", "Cori qualification", "Cori qualification"))
GATED = (2, 4)
QUEUED = {2: ("CHAR", "b", "bee"), 4: ("KEY", "enter", "enter")}


class EchoInterruptionModuleTests(unittest.TestCase):
    def test_exact_events_and_corrected_mapping(self):
        self.assertEqual(MODULE.P28_EVENTS, EVENTS)
        self.assertEqual(PROBE.P28_EVENTS, EVENTS)
        self.assertEqual(MODULE.P28_GATED, GATED)
        self.assertEqual(PROBE.P28_GATED, GATED)
        self.assertEqual(PROBE.P28_QUEUED, QUEUED)
        self.assertEqual(MODULE.P27_EVENTS, echo.EVENTS)
        self.assertEqual(PROBE.P27_EVENTS, echo.EVENTS)

    def test_real_command_pipe_stop_at_both_gates_and_one_warm_model(self):
        voice = echo.EchoVoice()
        loads, frames, errors, fatal = [], [], [], []
        out, log = io.StringIO(), io.StringIO()
        real_worker = MODULE.AsyncQualification

        def load():
            loads.append(True)
            return voice

        def wait_for(value):
            deadline = time.monotonic() + 2
            while time.monotonic() < deadline:
                if value in log.getvalue():
                    return
                if errors or fatal:
                    self.fail(f"module failure: {errors} {fatal} {log.getvalue()}")
                time.sleep(0.002)
            self.fail(f"missing {value}: {log.getvalue()}")

        read, write = os.pipe()
        with os.fdopen(read, "r") as stream, os.fdopen(write, "w", buffering=1) as commands, \
                contextlib.redirect_stdout(out), contextlib.redirect_stderr(log), \
                patch.object(MODULE, "AsyncQualification",
                             side_effect=lambda *a, **kw: real_worker(*a, fatal=fatal.append, **kw)):
            def run():
                try:
                    MODULE.serve(stream, load, ENGINE.PersistentPiperEngine,
                                 lambda pcm: frames.append((len(voice.calls), pcm)),
                                 echo_interrupt_test=True)
                except Exception as exc:
                    errors.append(exc)
            worker = threading.Thread(target=run, daemon=True)
            worker.start()
            try:
                commands.write(INIT)
                for number, event in enumerate(EVENTS, 1):
                    commands.write(echo.set_defaults() + echo.command_block(event))
                    if number in GATED:
                        wait_for(f"P28_READY {number}\n")
                        self.assertEqual(len([p for n, p in frames if n == number]), 1)
                        self.assertNotIn(f"P28_RESULT {number}", log.getvalue())
                        commands.write("STOP\n")
                        wait_for(f"P28_RESULT {number} cancelled 10000 1 ")
                    else:
                        wait_for(f"P28_RESULT {number} completed ")
                commands.write("QUIT\n")
            finally:
                commands.close()
                worker.join(3)
        self.assertFalse(worker.is_alive())
        self.assertFalse(errors, errors)
        self.assertFalse(fatal, fatal)
        self.assertEqual(loads, [True])
        self.assertEqual(voice.calls, [e[2] for e in EVENTS])
        self.assertEqual(out.getvalue().count("701 BEGIN"), 6)
        self.assertEqual(out.getvalue().count("702 END"), 4)
        self.assertEqual(out.getvalue().count("703 STOP"), 2)
        daemon = "".join(echo.daemon_group(cmd, [len(pcm) for n, pcm in frames if n == number])
                         + (CLEAR if number in GATED else "")
                         for number, (cmd, _, _) in enumerate(EVENTS, 1))
        with patch.object(PROBE, "read_p19_logs", return_value=[log.getvalue(), daemon]):
            result = PROBE.echo_interruption_evidence(Path("unused"))
        self.assertTrue(result["queued_events_not_sent_to_module"])
        self.assertEqual(result["module_requests"], 6)
        for n, item in enumerate(result["requests"], 1):
            size = sum(len(p) for k, p in frames if n == k)
            self.assertEqual(item["module_pcm_bytes"], size)
            self.assertEqual(item["dispatcher_decoded_bytes"], size)
            self.assertEqual(item["controlled_gate"], n in GATED)
            if n in GATED:
                self.assertEqual(size, 10000)
                self.assertGreater(item["engine_chunk_bytes"], size)

    def test_wrong_token_command_settings_and_mode_refused(self):
        first = echo.command_block(EVENTS[0])
        for bad in (first, echo.set_defaults()*2 + first,
                    echo.set_defaults(rate=1) + first, echo.set_defaults(volume=0) + first,
                    echo.set_defaults(language="en-us") + first,
                    echo.set_defaults() + echo.command_block(QUEUED[2]),
                    echo.set_defaults() + echo.command_block(EVENTS[1]),
                    echo.set_defaults() + "CHAR\nA\n.\n"):
            with self.subTest(bad=bad[:80]), contextlib.redirect_stdout(io.StringIO()), \
                    contextlib.redirect_stderr(io.StringIO()), self.assertRaises(ValueError):
                MODULE.serve(io.StringIO(INIT + bad), echo.EchoVoice, ENGINE.PersistentPiperEngine,
                             lambda _: None, echo_interrupt_test=True)
        for mode in ("echo_test", "echo_compare_test", "standalone_compare_test", "combined_test",
                     "volume_test", "rate_test", "async_rate_test", "interruption_test", "async_interruption_test"):
            with self.subTest(mode=mode), self.assertRaises(ValueError):
                MODULE.serve(io.StringIO("INIT\n"), echo.EchoVoice, ENGINE.PersistentPiperEngine,
                             echo_interrupt_test=True, **{mode: True})

    def test_worker_requires_full_event_identity_and_no_settings_override(self):
        with contextlib.redirect_stderr(io.StringIO()):
            state = MODULE.AsyncQualification(ENGINE.PersistentPiperEngine(echo.EchoVoice()), lambda _: None,
                                              echo_interrupt_mode=True)
        for kwargs in ({}, {"event": ("KEY", "a", "A")}, {"event": EVENTS[0], "rate": 0},
                       {"event": EVENTS[0], "volume": 100}):
            with self.subTest(kwargs=kwargs), self.assertRaises(ValueError):
                state.start("A", **kwargs)
        self.assertEqual(state.number, 0)

    def test_gate_fails_without_stop_or_with_no_withheld_pcm(self):
        for short in (False, True):
            voice = echo.EchoVoice()
            if short:
                voice.synthesize = lambda _: iter([SimpleNamespace(sample_rate=22050, sample_width=2,
                    sample_channels=1, audio_int16_bytes=b"\x01\x00"*5000)])
            terminal, emitted, out, log = [], [], io.StringIO(), io.StringIO()
            with self.subTest(short=short), contextlib.redirect_stdout(out), \
                    contextlib.redirect_stderr(log), patch.object(MODULE, "P28_GATE_FAILURE_SECONDS", 0):
                state = MODULE.AsyncQualification(ENGINE.PersistentPiperEngine(voice), emitted.append,
                                                  terminal.append, echo_interrupt_mode=True)
                state.number = 1
                state.start(EVENTS[1][2], event=EVENTS[1])
                state.worker.join(1)
            self.assertEqual(terminal, [1])
            self.assertIn("P28_ERROR", log.getvalue())
            self.assertNotIn("703 STOP", out.getvalue())
            self.assertEqual(len(emitted), 0 if short else 1)


class EchoInterruptionEvidenceTests(unittest.TestCase):
    @staticmethod
    def specimen():
        lines = ["P28_MODEL_LOADED"]
        daemon = "Using pulse audio output method\n"
        for n, (cmd, token, text) in enumerate(EVENTS, 1):
            lines += [f"P28_SET {n} 0 100 en-gb", f"P28_START {n} {cmd} {token!r} {text!r}",
                      f"P28_ENTER {n}", f"P28_FRAME {n} 10000 32767 107367628900"]
            if n in GATED:
                lines += [f"P28_READY {n}", f"P28_STOP {n}", f"P28_RESULT {n} cancelled 10000 1 20000 500000"]
                daemon += echo.daemon_group(cmd, [10000]) + CLEAR
            else:
                lines += [f"P28_RESULT {n} completed 10000 1 10000 -"]
                daemon += echo.daemon_group(cmd, [10000])
        return "\n".join(lines) + "\n", daemon

    @staticmethod
    def evidence(module, daemon, audible=False):
        with patch.object(PROBE, "read_p19_logs", return_value=[module, daemon]), \
                patch.object(PROBE, "read_p19_log", return_value=""):
            return PROBE.echo_interruption_evidence(Path("unused"), audible=audible)

    def test_valid_both_gates_and_independent_queue_clear(self):
        result = self.evidence(*self.specimen(), audible=True)
        self.assertEqual([(r["command"], r["input"], r["expected_spoken_text"])
                          for r in result["requests"]], list(EVENTS))
        self.assertEqual([r["outcome"] for r in result["requests"]],
                         ["completed", "cancelled", "completed", "cancelled", "completed", "completed"])
        self.assertEqual(result["requests"][1]["stop_to_module_terminal_seconds"], 0.0005)
        self.assertTrue(result["queued_events_not_sent_to_module"])

    def test_refuse_misordered_gate_stop_and_missing_withheld_pcm(self):
        module, daemon = self.specimen()
        for bad in (module.replace("P28_READY 2\nP28_STOP 2", "P28_STOP 2\nP28_READY 2"),
                    module.replace("P28_READY 4\n", ""),
                    module.replace("P28_STOP 2\n", ""),
                    module.replace("P28_FRAME 2 10000 32767 107367628900\n", ""),
                    module.replace("P28_READY 2\n", "P28_READY 2\nP28_FRAME 2 10000 32767 107367628900\n"),
                    module.replace("cancelled 10000 1 20000 500000", "cancelled 10000 1 10000 500000", 1),
                    module.replace("cancelled 10000 1 20000 500000", "cancelled 10000 1 20000 -", 1)):
            with self.subTest(bad=bad[:100]), self.assertRaises(ValueError):
                self.evidence(bad, daemon)

    def test_refuse_wrong_mapping_settings_model_or_stale_activity(self):
        module, daemon = self.specimen()
        for bad in (module.replace("P28_MODEL_LOADED", "P27_MODEL_LOADED"),
                    module.replace("P28_SET 1 0 100 en-gb", "P28_SET 1 0 0 en-gb"),
                    module.replace("P28_START 1 CHAR 'a' 'A'", "P28_START 1 CHAR 'a' 'ay'"),
                    module.replace("P28_START 2 KEY 'left' 'left arrow'", "P28_START 2 KEY 'enter' 'enter'"),
                    module + "P28_SET 7 0 100 en-gb\n", module + "P28_ERROR failed\n"):
            with self.subTest(bad=bad[:100]), self.assertRaises(ValueError):
                self.evidence(bad, daemon)

    def test_refuse_missing_queue_clear_wrong_audio_stale_commands_and_discard(self):
        module, daemon = self.specimen()
        for bad in (daemon.replace(CLEAR, "", 1),
                    daemon.replace("Got audio: eventually 10000 bytes", "Got audio: eventually 9998 bytes", 1),
                    daemon.replace("|KEY\n|", "|CHAR\n|", 1),
                    daemon + echo.daemon_group("CHAR", [10000]),
                    daemon + echo.daemon_group("SOUND_ICON", [10000]),
                    daemon + DISCARD, daemon + CLEAR):
            with self.subTest(bad=bad[:80]), self.assertRaises(ValueError):
                self.evidence(module, bad)
        with self.assertRaises(ValueError):
            self.evidence(module, daemon.replace("Using pulse audio output method\n", ""), audible=True)

    def test_gate_only_after_both_module_ready_and_independent_actual_frame(self):
        daemon = echo.daemon_group("CHAR", [10000]) + echo.daemon_group("KEY", [10000])
        with patch.object(PROBE, "read_p19_logs", side_effect=[
                ("P28_START 2\n", daemon), ("P28_READY 2\n", daemon)]), \
                patch.object(PROBE.time, "sleep") as sleep:
            PROBE.wait_for_p28_gate(Path("unused"), 2)
        sleep.assert_called_once()

    def test_gate_refuses_wrong_command_terminal_and_extra_frame(self):
        first = echo.daemon_group("CHAR", [10000])
        last = echo.daemon_group("KEY", [10000])
        for log, daemon in (("P28_READY 2\n", first + echo.daemon_group("KEY", [10000, 10000])),
                            ("P28_READY 2\n", first + echo.daemon_group("SPEAK", [10000])),
                            ("P28_READY 2\nP28_RESULT 2 completed 10000 1 10000 -\n", first + last),
                            ("P28_READY 2\nP28_STOP 2\n", first + last),
                            ("P28_READY 2\n", first + last + first)):
            with self.subTest(log=log, daemon=daemon[:80]), \
                    patch.object(PROBE, "read_p19_logs", return_value=[log, daemon]), self.assertRaises(ValueError):
                PROBE.wait_for_p28_gate(Path("unused"), 2)
        with patch.object(PROBE.time, "monotonic", side_effect=[0, 6]), self.assertRaises(ValueError):
            PROBE.wait_for_p28_gate(Path("unused"), 2)


class EchoInterruptionClientTests(unittest.TestCase):
    @staticmethod
    def data():
        defaults = frame(251, 0) + frame(251, 100) + frame(251, "en-gb")
        data = frame(216) + frame(202) + frame(220)*3 + frame(203) + frame(218) + frame(201) + defaults
        message = 0
        for n, (cmd, _, _) in enumerate(EVENTS, 1):
            message += 1
            if cmd == "SPEAK":
                data += frame(230)
            data += frame(225, message) + frame(701, message, 7)
            if n in GATED:
                active = message
                message += 1
                data += frame(225, message) + frame(703, message, 7) + frame(213) + frame(703, active, 7)
            else:
                data += frame(702, message, 7)
        return data + defaults

    def client(self, data=None):
        return echo.EchoClientTests().client(self.data() if data is None else data)

    def test_silent_gate_queue_cancel_and_recovery_command_order(self):
        client = self.client()
        observed = []

        def gate(_, number):
            observed.append((number, list(client.sent)))

        with patch.object(PROBE.socket, "socket", return_value=client), \
                patch.object(PROBE, "wait_for_p28_gate", side_effect=gate), \
                patch.object(PROBE, "wait_for_p21_stream") as audio, \
                patch.object(PROBE.time, "sleep") as sleep:
            result = PROBE.echo_interruption_query(Path("endpoint"), Path("root"))
        audio.assert_not_called()
        sleep.assert_not_called()
        self.assertEqual([n for n, sent in observed], [2, 4])
        self.assertNotIn(b"CHAR b\r\n", observed[0][1])
        self.assertNotIn(b"KEY enter\r\n", observed[1][1])
        self.assertEqual([r["message_id"] for r in result["requests"]], list(range(1, 9)))
        self.assertEqual([r["outcome"] for r in result["requests"]],
                         ["completed", "cancelled", "cancelled_queued", "completed",
                          "cancelled", "cancelled_queued", "completed", "completed"])
        self.assertEqual([r["module_request_number"] for r in result["requests"]],
                         [1, 2, None, 3, 4, None, 5, 6])
        self.assertEqual([c for c in client.sent if c.startswith((b"CHAR ", b"KEY ", b"CANCEL ", b"SPEAK"))],
                         [b"CHAR a\r\n", b"KEY left\r\n", b"CHAR b\r\n", b"CANCEL SELF\r\n",
                          b"CHAR 7\r\n", b"CHAR .\r\n", b"KEY enter\r\n", b"CANCEL SELF\r\n",
                          b"KEY shift_a\r\n", b"SPEAK\r\n"])
        self.assertTrue(result["queued_messages_not_started"])

    def test_queued_begin_wrong_cancel_id_or_stale_data_refused(self):
        data = self.data()
        for bad in (data.replace(frame(225, 3), frame(701, 3, 7) + frame(225, 3), 1),
                    data.replace(frame(703, 3, 7), frame(703, 2, 7), 1),
                    data.replace(frame(703, 2, 7), frame(702, 2, 7), 1),
                    data + frame(701, 3, 7)):
            with self.subTest(bad=bad[:80]), patch.object(PROBE.socket, "socket", return_value=self.client(bad)), \
                    patch.object(PROBE, "wait_for_p28_gate"), self.assertRaises(ValueError):
                PROBE.echo_interruption_query(Path("endpoint"), Path("root"))

    def test_gate_failure_stops_before_queue_or_cancel(self):
        client = self.client()
        with patch.object(PROBE.socket, "socket", return_value=client), \
                patch.object(PROBE, "wait_for_p28_gate", side_effect=ValueError("gate missing")), \
                self.assertRaisesRegex(ValueError, "gate missing"):
            PROBE.echo_interruption_query(Path("endpoint"), Path("root"))
        self.assertNotIn(b"CHAR b\r\n", client.sent)
        self.assertNotIn(b"CANCEL SELF\r\n", client.sent)

    @staticmethod
    def context():
        return {"proc": SimpleNamespace(pid=1234), "env": {}, "route": reliability.EXPECTED_ROUTE,
                "trace": PROBE.StreamTrace()}

    def test_local_each_route_and_immediate_precancel_readback_no_timed_trigger(self):
        with patch.object(PROBE.socket, "socket", return_value=self.client()), \
                patch.object(PROBE, "wait_for_p28_gate") as gate, \
                patch.object(PROBE, "wait_for_p21_stream", return_value=8) as audio, \
                patch.object(PROBE.AUDIO_ROUTE, "require_stream", return_value=8) as recheck, \
                patch.object(PROBE.time, "sleep") as sleep:
            result = PROBE.echo_interruption_query(Path("endpoint"), Path("root"), **self.context())
        self.assertEqual([c.args[-1] for c in audio.call_args_list], list(range(1, 7)))
        self.assertTrue(all(c.kwargs["echo_mode"] for c in audio.call_args_list))
        self.assertEqual([c.args[-1] for c in gate.call_args_list], [2, 4])
        self.assertEqual(recheck.call_count, 2)
        self.assertEqual([c.args[0] for c in sleep.call_args_list], [PROBE.P21_LISTEN_SECONDS]*5)
        self.assertEqual([r["pulse_stream_index"] for r in result["requests"] if r["module_request_number"]],
                         [8]*6)

    def test_local_changed_stream_before_cancel_refused(self):
        client = self.client()
        with patch.object(PROBE.socket, "socket", return_value=client), \
                patch.object(PROBE, "wait_for_p28_gate"), \
                patch.object(PROBE, "wait_for_p21_stream", return_value=8), \
                patch.object(PROBE.AUDIO_ROUTE, "require_stream", return_value=9), \
                patch.object(PROBE.time, "sleep"), self.assertRaisesRegex(ValueError, "stream changed"):
            PROBE.echo_interruption_query(Path("endpoint"), Path("root"), **self.context())
        self.assertNotIn(b"CANCEL SELF\r\n", client.sent)


class EchoInterruptionIntegrationTests(unittest.TestCase):
    def test_distinct_private_modes_route_cleanup_and_scope(self):
        for audible in (False, True):
            fixture = reliability.QualificationIntegrationTests()
            route = reliability.EXPECTED_ROUTE
            with self.subTest(audible=audible), fixture.isolated([route, route] if audible else []) as (
                    spawn, stop, gone, snapshot), \
                    patch.object(PROBE, "echo_interruption_query", return_value={}) as query, \
                    patch.object(PROBE, "echo_interruption_evidence", return_value={}) as evidence:
                options = {"echo_interrupt_audio_sink": reliability.SINK} if audible else {
                    "echo_interrupt_test": True}
                result = PROBE.qualify(Path("unused"), **options)
                root = spawn.call_args.kwargs["cwd"]
                config = json.loads((root / "config/modules/qualification-piper.json").read_text())
                self.assertEqual(set(config), {"verified_model", "engine", "echo_interrupt_test"})
                self.assertIs(config["echo_interrupt_test"], True)
                conf = (root / "config/speechd.conf").read_text()
                self.assertIn('SymbolsPreproc "none"', conf)
                self.assertTrue(result["echo_interruption_tested"])
                self.assertTrue(result["controlled_gate"])
                self.assertFalse(result["ungated_echo_interruption_tested"])
                self.assertFalse(result["automatic_priority_replacement_tested"])
                self.assertFalse(result["native_inference_preemption_tested"])
                self.assertFalse(result["actual_orca_keyboard_echo_tested"])
                self.assertFalse(result["audible_interruption_tested"])
                self.assertFalse(result["activation_authorized"])
                stop.assert_called_once()
                query.assert_called_once()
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

    def test_audible_failure_cleanup(self):
        route = reliability.EXPECTED_ROUTE
        with reliability.QualificationIntegrationTests().isolated([route, route]) as (spawn, stop, gone, snapshot), \
                patch.object(PROBE, "echo_interruption_query", side_effect=ValueError("gate missing")):
            with self.assertRaises(PROBE.DISPATCHER.QualificationError) as caught:
                PROBE.qualify(Path("unused"), echo_interrupt_audio_sink=reliability.SINK)
            self.assertEqual(str(caught.exception), "gate missing")
            self.assertTrue(caught.exception.diagnostics["audio_cleanup"]["private_playback_stream_removed"])
            stop.assert_called_once()
            gone.assert_called_once()

    def test_all_other_modes_exclusive(self):
        for other in ({"echo_interrupt_audio_sink": "ignored"}, {"standalone_compare_test": True},
                      {"standalone_compare_audio_sink": "ignored"}, {"echo_compare_test": True},
                      {"echo_compare_audio_sink": "ignored"}, {"echo_test": True}, {"echo_audio_sink": "ignored"},
                      {"combined_test": True}, {"combined_audio_sink": "ignored"}, {"volume_test": True},
                      {"volume_audio_sink": "ignored"}, {"rate_test": True}, {"rate_interruption_test": True},
                      {"rate_audio_sink": "ignored"}, {"audio_sink": "ignored"}, {"pcm_test": True},
                      {"interruption_test": True}, {"async_interruption_test": True}):
            with self.subTest(other=other), self.assertRaisesRegex(
                    PROBE.INFERENCE.InferenceError, "Select one qualification mode"):
                PROBE.qualify(Path("unused"), echo_interrupt_test=True, **other)
