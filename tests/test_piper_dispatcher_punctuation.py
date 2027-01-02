"""P30 installed dictionary identity, synthetic SSIP and exact module evidence."""
import contextlib
import hashlib
import io
from pathlib import Path
from types import SimpleNamespace
import tempfile
import unittest
from unittest.mock import Mock, patch

from test_piper_dispatcher_handshake import PROBE
from test_piper_dispatcher_interruption import frame, daemon_group
import test_piper_dispatcher_echo as echo
import test_piper_dispatcher_reliability as reliability
import test_piper_dispatcher_plain_text as plain

POLICY = PROBE.PUNCTUATION
EXPECTED = (
    "Ready.     Read   (tag), please.", " dot ",
    "Ready.   dot   Read  star  (tag), please.", " dot ",
    "Ready.   dot   Read  star   left paren(tag right paren), please.", " dot ",
    "Ready dot.   dot   Read  star   left paren(tag right paren) comma, please dot.", " dot ",
    "Ready.     Read   (tag), please.",
)


class DictionaryTests(unittest.TestCase):
    def test_identity_exact_read_only_package_and_bytes(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "en" / "symbols.dic"
            path.parent.mkdir()
            data = b"reviewed test dictionary"
            path.write_bytes(data)
            digest = hashlib.sha256(data).hexdigest()
            base = Path(tmp) / "base" / "symbols.dic"
            base.parent.mkdir()
            base_data = b"reviewed test base dictionary"
            base.write_bytes(base_data)
            base_digest = hashlib.sha256(base_data).hexdigest()
            good = SimpleNamespace(returncode=0, stdout=(POLICY.PACKAGE + "\n").encode())
            with patch.object(POLICY, "DICTIONARY", path), patch.object(POLICY, "SHA256", digest), \
                    patch.object(POLICY, "BASE_DICTIONARY", base), \
                    patch.object(POLICY, "BASE_SHA256", base_digest), \
                    patch.object(POLICY.subprocess, "run", return_value=good) as rpm:
                evidence = POLICY.dictionary_identity(Path("/usr/bin/speech-dispatcher"))
                self.assertEqual(evidence["sha256"], digest)
                self.assertEqual(evidence["dictionary_locale"], "en")
                self.assertEqual(evidence["sources"], [
                    {"locale": "en", "path": str(path), "sha256": digest},
                    {"locale": "base", "path": str(base), "sha256": base_digest}])
                self.assertEqual([c.args[0] for c in rpm.call_args_list],
                                 [[str(POLICY.RPM), "-qf", "/usr/bin/speech-dispatcher"],
                                  [str(POLICY.RPM), "-qf", str(path)],
                                  [str(POLICY.RPM), "-qf", str(base)]])
                self.assertEqual(path.read_bytes(), data)
                path.write_bytes(b"changed")
                with self.assertRaisesRegex(ValueError, "bytes differ"):
                    POLICY.dictionary_identity(Path("/usr/bin/speech-dispatcher"))
                path.write_bytes(data)
                base.write_bytes(b"changed base")
                with self.assertRaisesRegex(ValueError, "bytes differ.*base/symbols.dic"):
                    POLICY.dictionary_identity(Path("/usr/bin/speech-dispatcher"))
                base.unlink()
                with self.assertRaises(OSError):
                    POLICY.dictionary_identity(Path("/usr/bin/speech-dispatcher"))
                base.symlink_to(path)
                with self.assertRaises(OSError):
                    POLICY.dictionary_identity(Path("/usr/bin/speech-dispatcher"))
                base.unlink()
                base.write_bytes(base_data)
                rpm.side_effect = [good, good, SimpleNamespace(returncode=0, stdout=b"foreign-package\n")]
                with self.assertRaisesRegex(ValueError, "unreviewed.*base/symbols.dic"):
                    POLICY.dictionary_identity(Path("/usr/bin/speech-dispatcher"))
                rpm.side_effect = None
                localized = Path(tmp) / "en_GB" / path.name
                localized.parent.mkdir()
                localized.write_bytes(data)
                with self.assertRaisesRegex(ValueError, "unexpected en_GB"):
                    POLICY.dictionary_identity(Path("/usr/bin/speech-dispatcher"))
                localized.unlink()
                localized.symlink_to(Path(tmp) / "missing")
                with self.assertRaisesRegex(ValueError, "unexpected en_GB"):
                    POLICY.dictionary_identity(Path("/usr/bin/speech-dispatcher"))
                localized.unlink()
                rpm.return_value = SimpleNamespace(returncode=0, stdout=b"unreviewed-rpm\n")
                with self.assertRaisesRegex(ValueError, "unreviewed"):
                    POLICY.dictionary_identity(Path("/usr/bin/speech-dispatcher"))
                rpm.return_value = good
                path.unlink()
                target = Path(tmp) / "other"
                target.write_bytes(data)
                path.symlink_to(target)
                with self.assertRaises(OSError):
                    POLICY.dictionary_identity(Path("/usr/bin/speech-dispatcher"))


def log_fixture(manual=None):
    module = ["P29_MODEL_LOADED"]
    daemon = ("symbols: Trying to load symbols.dic for 'en_GB' from '/missing'\n"
              "symbols: Failed to open file '/missing': No such file\n"
              f"symbols: Trying to load symbols.dic for 'en' from '{POLICY.DICTIONARY}'\n"
              "symbols: Successful\n"
              f"symbols: Trying to load symbols.dic for 'base' from '{POLICY.BASE_DICTIONARY}'\n"
              "symbols: Successful\n")
    indices = {"text": (0, 2, 4, 6, 8), "character": (1, 3, 5, 7), None: tuple(range(9))}
    for number, index in enumerate(indices[manual], 1):
        case, output = POLICY.CASES[index], EXPECTED[index]
        data = output.encode("utf-8")
        module += [f"P29_START {number} 0 100 {len(data)} {hashlib.sha256(data).hexdigest()}",
                   f"P29_ENTER {number}", f"P29_FRAME {number} 10000 32767 1073676289",
                   f"P29_RESULT {number} completed 10000 1 10000 - 1.0 1.0"]
        daemon += (f"symbols: before: |{case[2].replace(chr(10), chr(13) + chr(10))}|\n"
                   f"symbols: after: |{output}|\n" + daemon_group([10000]))
    return "\n".join(module) + "\n", daemon


class EvidenceTests(unittest.TestCase):
    def evidence(self, module, daemon):
        with patch.object(PROBE, "read_p19_logs", return_value=(module, daemon)):
            return PROBE.p30_evidence(Path("unused"))

    def test_all_levels_char_and_none_reset_independent_exact_module_identity(self):
        result = self.evidence(*log_fixture())
        self.assertEqual(result["module_requests"], 9)
        self.assertEqual(result["model_loads"], 1)
        self.assertTrue(result["text_identity_verified"])
        self.assertFalse(result["duration_order_verified"])
        self.assertFalse(result["mute_pcm_zero_verified"])
        self.assertEqual([r["forwarded_text"] for r in result["requests"]], list(EXPECTED))
        self.assertEqual([r["punctuation"] for r in result["requests"]],
                         ["none", "none", "some", "some", "most", "most", "all", "all", "none"])
        self.assertEqual([r["client_command"] for r in result["requests"]],
                         ["SPEAK", "CHAR"] * 4 + ["SPEAK"])
        self.assertTrue(all(r["module_command"] == "SPEAK" and r["module_punctuation"] == "none"
                            and r["dispatcher_pcm_bytes"] == r["module_pcm_bytes"] > 0
                            for r in result["requests"]))

    def test_semantic_duplicate_punctuation_loss_and_unconverted_char_refused(self):
        module, daemon = log_fixture()
        for changed in ("Ready     Read   (tag), please.", "Ready. dot    Read   (tag), please.",
                        "Ready.     Read   (tag) please.", "Ready.     Read   (tag), please"):
            with self.subTest(changed=changed), self.assertRaisesRegex(ValueError, "transformation mismatch"):
                self.evidence(module, daemon.replace(EXPECTED[0], changed, 1))
        with self.assertRaises(ValueError):
            self.evidence(module, daemon.replace("|SPEAK\n|", "|CHAR\n|", 1))
        with self.assertRaisesRegex(ValueError, "transformation mismatch"):
            self.evidence(module, daemon.replace("after: | dot |", "after: |.|", 1))

    def test_exact_whitespace_at_module_boundary_not_just_semantic_words(self):
        module, daemon = log_fixture()
        # The semantic words match but the independent exact digest does not.
        with self.assertRaisesRegex(ValueError, "text, settings or start"):
            self.evidence(module, daemon.replace(EXPECTED[0], "Ready. Read (tag), please.", 1))

    def test_missing_wrong_or_extra_dictionary_load_and_transform_refused(self):
        module, daemon = log_fixture()
        for changed in (daemon.replace(str(POLICY.DICTIONARY), "/private/user/locale/en/symbols.dic"),
                        daemon.replace("symbols: Successful", "symbols: Failed to open file"),
                        daemon.replace("symbols: before: |.|", "symbols: before: |x|", 1),
                        daemon + "symbols: after: |dot|\n",
                        daemon.replace("symbols: after: | dot |\n", "", 1),
                        daemon.replace("symbols: Failed to open file '/missing': No such file", "symbols: Successful")):
            with self.subTest(changed=changed), self.assertRaises(ValueError):
                self.evidence(module, changed)

    def test_loader_distinguishes_nonlocalized_private_attempts(self):
        # Match native 0.12.1 MSG2 format, not only abbreviated fake messages.
        prefix = "[Sat Jan  2 14:01:25 2027 : 203979] speechd:     "
        lines = [
            "Trying to load symbols.dic for 'en_GB' from '/private/locale'",
            "Failed to open file '/private/locale/en_GB/symbols.dic': No such file",
            "Trying to load symbols.dic from '/private/locale'",
            "Failed to open file '/private/locale/symbols.dic': No such file",
            "Trying to load symbols.dic for 'en_GB' from '/usr/share/speech-dispatcher/locale/en_GB/symbols.dic'",
            "Failed to open file '/usr/share/speech-dispatcher/locale/en_GB/symbols.dic': No such file",
            "Trying to load symbols.dic for 'en' from '(null)/locale'",
            "Failed to open file '': No such file or directory",
            "Trying to load symbols.dic from '(null)/locale'",
            "Failed to open file '': No such file or directory",
            f"Trying to load symbols.dic for 'en' from '{POLICY.DICTIONARY}'",
            "Successful",
            "Trying to load symbols.dic for 'base' from '(null)/locale'",
            "Failed to open file '': No such file or directory",
            "Trying to load symbols.dic from '(null)/locale'",
            "Failed to open file '': No such file or directory",
            f"Trying to load symbols.dic for 'base' from '{POLICY.BASE_DICTIONARY}'",
            "Successful",
        ]
        log = "".join(prefix + line + "\n" for line in lines)
        POLICY.verify_dictionary_load(log)
        attempts = POLICY.dictionary_load_attempts(log)
        self.assertEqual([a["terminal"] for a in attempts], ["failed", "failed", "failed", "failed", "failed", "successful", "failed", "failed", "successful"])
        self.assertIsNone(attempts[1]["locale"])
        alternate = log.replace(lines[3], "Successful")
        with self.assertRaisesRegex(ValueError, "effective dictionary load"):
            POLICY.verify_dictionary_load(alternate)
        missing_terminal = log.replace(prefix + lines[3] + "\n", "")
        with self.assertRaisesRegex(ValueError, "effective dictionary load"):
            POLICY.verify_dictionary_load(missing_terminal)

    def test_require_exact_english_then_implicit_base_load_no_extra_success(self):
        en = f"Trying to load symbols.dic for 'en' from '{POLICY.DICTIONARY}'\nSuccessful\n"
        base = f"Trying to load symbols.dic for 'base' from '{POLICY.BASE_DICTIONARY}'\nSuccessful\n"
        POLICY.verify_dictionary_load(en + base)
        for log in (en, base, base + en, en + base + base,
                    en + base.replace(str(POLICY.BASE_DICTIONARY), "/private/base/symbols.dic"),
                    en + base.replace("'base'", "'en'")):
            with self.subTest(log=log), self.assertRaisesRegex(ValueError, "reviewed English and base"):
                POLICY.verify_dictionary_load(log)

    def test_failure_records_capture_early_loader_and_multiline_transforms_not_pcm(self):
        _, log = log_fixture()
        records = POLICY.failure_evidence(log + "\nGot audio: eventually 10000 bytes\n")
        self.assertEqual(records["parsed_attempt_count"], 3)
        self.assertEqual(records["symbol_transform_count"], 18)
        self.assertEqual(records["symbol_transforms"][0]["text"], POLICY.TEXT.replace("\n", "\r\n"))
        self.assertEqual(records["symbol_transforms"][1]["text"], EXPECTED[0])
        self.assertNotIn("Got audio", str(records))
        many = "Trying to load unexpected path " + "x" * 500 + "\n"
        bounded = POLICY.failure_evidence(many * 100)
        self.assertEqual(bounded["loader_record_count"], 100)
        self.assertEqual(len(bounded["loader_records"]), POLICY.MAX_DIAGNOSTIC_RECORDS)
        self.assertTrue(all(len(line) <= POLICY.MAX_DIAGNOSTIC_CHARS for line in bounded["loader_records"]))

    def test_manual_subsets_require_exact_selected_evidence_and_pulse(self):
        for name, length in (("text", 5), ("character", 4)):
            with self.subTest(name=name), patch.object(PROBE, "read_p19_logs", return_value=log_fixture(name)), \
                    patch.object(PROBE, "require_pulse_backend") as pulse:
                result = PROBE.p30_evidence(Path("unused"), audible=True, manual=name)
                self.assertEqual(result["module_requests"], length)
                self.assertTrue(result["text_identity_verified"])
                self.assertFalse(result["duration_order_verified"])
                self.assertEqual({r["client_command"] for r in result["requests"]},
                                 {"SPEAK" if name == "text" else "CHAR"})
                pulse.assert_called_once()
                with self.assertRaises(ValueError):
                    PROBE.p30_evidence(Path("unused"), audible=False, manual=name)
                with self.assertRaises(ValueError):
                    PROBE.p30_evidence(Path("unused"))
                other = "character" if name == "text" else "text"
                with self.assertRaises(ValueError):
                    PROBE.p30_evidence(Path("unused"), audible=True, manual=other)
        with self.assertRaises(ValueError):
            PROBE.p30_evidence(Path("unused"), audible=True)

    def test_no_pcm_shortfall_or_extra_audio(self):
        module, daemon = log_fixture()
        with self.assertRaises(ValueError):
            self.evidence(module, daemon.replace("Got audio: eventually 10000 bytes", "Got audio: eventually 2 bytes", 1))
        with self.assertRaises(ValueError):
            self.evidence(module, daemon + "Got audio: eventually 10000 bytes\n")
        with self.assertRaises(ValueError):
            self.evidence(module + "P29_ERROR synthesis_failed\n", daemon)


class QueryTests(unittest.TestCase):
    def data(self, manual=None):
        data = frame(216) + frame(202) + frame(220) * 3
        data += b"".join(frame(code) for code in (201, 209, 205, 219, 204, 207, 206, 203, 218))
        data += frame(251, "en-gb") + frame(251, 0) + frame(251, 100)
        for n, (level, command, _, _) in enumerate(POLICY.cases(manual), 1):
            data += frame(205) + frame(251, level)
            if command == "SPEAK":
                data += frame(230)
            data += frame(225, n) + frame(701, n, 7) + frame(702, n, 7) + frame(251, level)
        if manual == "character":
            data += frame(205) + frame(251, "none")
        return data + frame(251, "en-gb") + frame(251, 0) + frame(251, 100)

    def run_query(self, data):
        client = echo.EchoClientTests().client(data)
        with patch.object(PROBE.socket, "socket", return_value=client):
            return PROBE.p30_query(Path("endpoint")), client

    def test_query_all_four_settings_explicit_chars_reset_and_lifecycle(self):
        result, client = self.run_query(self.data())
        self.assertEqual([r["message_id"] for r in result["requests"]], list(range(1, 10)))
        self.assertEqual(client.sent.count(b"CHAR .\r\n"), 4)
        self.assertEqual(client.sent.count(b"SPEAK\r\n"), 5)
        self.assertEqual(client.sent.count(b"Ready.\r\n..\r\nRead * (tag), please.\r\n.\r\n"), 5)
        for level in POLICY.LEVELS:
            self.assertIn(f"SET SELF PUNCTUATION {level.upper()}\r\n".encode(), client.sent)
        self.assertEqual(client.sent.count(b"GET PUNCTUATION\r\n"), 18)
        self.assertNotIn(b"CANCEL SELF\r\n", client.sent)
        self.assertEqual(result["requests"][-1]["punctuation"], "none")

    def test_wrong_readback_after_char_and_wrong_message_refused(self):
        data = self.data()
        with self.assertRaisesRegex(ValueError, "setting or readback"):
            self.run_query(data.replace(frame(702, 4, 7) + frame(251, "some"),
                                        frame(702, 4, 7) + frame(251, "none")))
        with self.assertRaises(ValueError):
            self.run_query(data.replace(frame(702, 4, 7), frame(702, 7, 7)))


class ManualQueryTests(unittest.TestCase):
    def options(self, manual, prompts):
        return {"proc": SimpleNamespace(pid=1234), "env": {}, "route": reliability.EXPECTED_ROUTE,
                "trace": PROBE.StreamTrace(), "manual": manual, "prompts": prompts}

    def test_every_sample_has_drained_prompt_enter_route_and_correlated_end(self):
        for name, count, wire in (("text", 5, b"SPEAK\r\n"), ("character", 4, b"CHAR .\r\n")):
            with self.subTest(name=name):
                client = echo.EchoClientTests().client(QueryTests().data(name))
                events = []
                opts = self.options(name, SimpleNamespace())

                def announce(text, label):
                    n = int(label.rsplit("-", 1)[1])
                    self.assertEqual(label, f"punctuation-{name}-{n}")
                    self.assertEqual(client.sent.count(wire), n - 1)
                    self.assertIn("Press Enter", text)
                    self.assertIn(POLICY.cases(name)[n - 1][0].capitalize(), text)
                    events.append(("prompt", n))

                def enter():
                    n = len(events) // 5 + 1
                    self.assertEqual(events[-1], ("prompt", n))
                    self.assertEqual(client.sent.count(wire), n - 1)
                    events.append(("enter", n))
                    return "\n"

                def snapshot(env, sink):
                    n = len(events) // 5 + 1
                    self.assertEqual(events[-1], ("enter", n))
                    self.assertEqual(client.sent.count(wire), n - 1)
                    events.append(("route", n))
                    return opts["route"]

                def stream(proc, root, env, route, n, **kwargs):
                    self.assertEqual(events[-1], ("route", n))
                    self.assertEqual(client.sent.count(wire), n)
                    events.append(("stream", n))
                    return 42

                original_end = PROBE.p29_wait_for_audible_end
                def complete(probe, n, message, stage):
                    self.assertEqual(stage, "P30")
                    self.assertEqual(events[-1], ("stream", n))
                    result = original_end(probe, n, message, stage)
                    events.append(("end", n))
                    return result

                opts["prompts"].speak = announce
                with patch.object(PROBE.socket, "socket", return_value=client), \
                        patch.object(PROBE.sys, "stdin", SimpleNamespace(readline=enter)), \
                        contextlib.redirect_stderr(io.StringIO()), \
                        patch.object(PROBE.AUDIO_ROUTE, "route_snapshot", side_effect=snapshot), \
                        patch.object(PROBE, "wait_for_p21_stream", side_effect=stream), \
                        patch.object(PROBE, "p29_wait_for_audible_end", side_effect=complete), \
                        patch.object(PROBE.time, "sleep") as sleep:
                    result = PROBE.p30_query(Path("endpoint"), Path("unused"), **opts)
                self.assertEqual(events, [(event, n) for n in range(1, count + 1)
                                          for event in ("prompt", "enter", "route", "stream", "end")])
                self.assertEqual(result["operator_enter_confirmations"], count)
                self.assertTrue(result["punctuation_reset_verified"])
                self.assertFalse(result["automatic_listening_gap"])
                self.assertTrue(all(r["pulse_stream_index"] == 42 for r in result["requests"]))
                self.assertEqual(client.sent.count(wire), count)
                self.assertEqual(client.sent.count(b"CHAR .\r\n" if name == "text" else b"SPEAK\r\n"), 0)
                self.assertEqual(client.sent.count(b"SET SELF PUNCTUATION NONE\r\n"), 3)
                sleep.assert_not_called()

    def test_prompt_failure_nonblank_and_eof_do_not_start_candidate(self):
        for name in ("text", "character"):
            with self.subTest(name=name):
                for failed in (True, False):
                    client = echo.EchoClientTests().client(QueryTests().data(name))
                    prompts = Mock()
                    reader = Mock()
                    reader.readline.side_effect = ["not enter\n", ""]
                    if failed:
                        prompts.speak.side_effect = ValueError("prompt failed")
                    with patch.object(PROBE.socket, "socket", return_value=client), \
                            patch.object(PROBE.sys, "stdin", reader), contextlib.redirect_stderr(io.StringIO()), \
                            patch.object(PROBE, "wait_for_p21_stream") as observe:
                        with self.assertRaisesRegex(ValueError, "prompt failed" if failed else "P30 manual input closed"):
                            PROBE.p30_query(Path("endpoint"), Path("unused"), **self.options(name, prompts))
                    self.assertNotIn(b"SPEAK\r\n", client.sent)
                    self.assertNotIn(b"CHAR .\r\n", client.sent)
                    observe.assert_not_called()
                    if failed:
                        reader.readline.assert_not_called()
                    else:
                        self.assertEqual(reader.readline.call_count, 2)
                        self.assertEqual(prompts.speak.call_args_list[-1].args[1], "enter-again")

    def test_changed_route_refused_before_sample_and_wrong_end_refused(self):
        name = "character"
        client = echo.EchoClientTests().client(QueryTests().data(name))
        opts = self.options(name, Mock())
        with patch.object(PROBE.socket, "socket", return_value=client), \
                patch.object(PROBE, "wait_for_manual_enter"), \
                patch.object(PROBE.AUDIO_ROUTE, "route_snapshot", return_value={**opts["route"], "sink_muted": True}):
            with self.assertRaisesRegex(ValueError, "P30 audio route changed"):
                PROBE.p30_query(Path("endpoint"), Path("unused"), **opts)
        self.assertNotIn(b"CHAR .\r\n", client.sent)
        wrong = QueryTests().data(name).replace(frame(702, 1, 7), frame(702, 2, 7), 1)
        client = echo.EchoClientTests().client(wrong)
        with patch.object(PROBE.socket, "socket", return_value=client), \
                patch.object(PROBE, "wait_for_manual_enter") as gate, \
                patch.object(PROBE.AUDIO_ROUTE, "route_snapshot", return_value=opts["route"]), \
                patch.object(PROBE, "wait_for_p21_stream", return_value=42):
            with self.assertRaisesRegex(ValueError, "P30 request 1 wrong playback END"):
                PROBE.p30_query(Path("endpoint"), Path("unused"), **opts)
        gate.assert_called_once()
        self.assertEqual(client.sent.count(b"CHAR .\r\n"), 1)

    def test_missing_manual_context_and_unknown_scenario_refused(self):
        for kwargs in ({"manual": "text"}, {"manual": "invalid"}, {"prompts": Mock()}):
            with self.subTest(kwargs=kwargs), patch.object(PROBE.socket, "socket") as connect:
                with self.assertRaises(ValueError):
                    PROBE.p30_query(Path("endpoint"), **kwargs)
                connect.assert_not_called()


class IntegrationTests(unittest.TestCase):
    def test_mode_uses_existing_adapter_and_exact_dict_no_live_audio(self):
        identity = {"sha256": POLICY.SHA256}
        with reliability.QualificationIntegrationTests().isolated([]) as (spawn, stop, gone, snapshot), \
                patch.object(POLICY, "dictionary_identity", return_value=identity) as check:
            def inspect(endpoint):
                root = endpoint.parent
                self.assertEqual((root / "modules/qualification_piper").read_bytes(), plain.PATH.read_bytes())
                conf = (root / "config/speechd.conf").read_text()
                self.assertIn(POLICY.CONFIG, conf)
                self.assertNotIn('SymbolsPreproc "none"', conf)
                self.assertIn('AudioOutputMethod "alsa"', conf)
                self.assertIn('AudioALSADevice "qualification_null"', conf)
                return {"requests": []}
            with patch.object(PROBE, "p30_query", side_effect=inspect), \
                    patch.object(PROBE, "p30_evidence", return_value={}):
                result = PROBE.qualify(Path("unused"), punctuation_test=True)
            self.assertEqual(check.call_count, 2)
            self.assertTrue(result["punctuation_level_control_tested"])
            self.assertTrue(result["explicit_dot_character_tested"])
            self.assertFalse(result["actual_orca_tested"])
            self.assertFalse(result["audible_playback_tested"])
            self.assertFalse(result["activation_authorized"])
            stop.assert_called_once()
            gone.assert_not_called()
            snapshot.assert_not_called()
            self.assertIn("--config-dir", spawn.call_args.args[0])

    def test_local_manual_modes_exact_route_truthful_scope_and_announcement_after_cleanup(self):
        route = reliability.EXPECTED_ROUTE
        identity = {"sha256": POLICY.SHA256}
        for name in ("text", "character"):
            with self.subTest(name=name), reliability.QualificationIntegrationTests().isolated([route, route]) as (
                    spawn, stop, gone, snapshot), \
                    patch.object(POLICY, "dictionary_identity", return_value=identity) as check, \
                    patch.object(PROBE, "p29_require_local_terminal") as terminal, \
                    patch.object(PROBE.MANUAL_PROMPTS, "require_prerequisites"), \
                    patch.object(PROBE.MANUAL_PROMPTS, "ManualPrompts") as factory:
                prompts = factory.return_value
                prompts.evidence.return_value = {"completed_prompts": 1}
                def announce(text, label):
                    self.assertEqual(label, "machine-pass")
                    stop.assert_called_once()
                    gone.assert_called_once()
                    self.assertEqual(snapshot.call_count, 2)
                prompts.speak.side_effect = announce
                def inspect(endpoint, root, **kwargs):
                    self.assertIn(POLICY.CONFIG, (root / "config/speechd.conf").read_text())
                    self.assertIn('AudioOutputMethod "pulse"', (root / "config/speechd.conf").read_text())
                    self.assertIn(f'AudioPulseDevice "{route["sink_name"]}"', (root / "config/speechd.conf").read_text())
                    self.assertEqual(kwargs["route"], route)
                    self.assertEqual(kwargs["manual"], name)
                    self.assertIs(kwargs["prompts"], prompts)
                    return {"requests": []}
                with patch.object(PROBE, "p30_query", side_effect=inspect), \
                        patch.object(PROBE, "p30_evidence", return_value={}) as evidence:
                    result = PROBE.qualify(Path("unused"), punctuation_manual=name,
                                           punctuation_audio_sink=reliability.SINK)
                terminal.assert_called_once_with(stage="P30")
                self.assertEqual(check.call_count, 2)
                self.assertEqual(evidence.call_args.kwargs, {"audible": True, "manual": name})
                self.assertEqual(result["punctuation_level_control_tested"], name == "text")
                self.assertEqual(result["explicit_dot_character_tested"], name == "character")
                self.assertFalse(result["full_p30_sequence_tested"])
                self.assertTrue(result["operator_enter_required"])
                self.assertTrue(result["private_playback_stream_removed"])
                self.assertTrue(result["operator_audibility_confirmation_required"])
                self.assertFalse(result["audible_playback_tested"])
                self.assertFalse(result["actual_orca_tested"])
                self.assertFalse(result["activation_authorized"])
                prompts.speak.assert_called_once()

    def test_manual_eof_cleanup_without_additional_speech(self):
        route = reliability.EXPECTED_ROUTE
        with reliability.QualificationIntegrationTests().isolated([route, route]) as (_, stop, gone, _), \
                patch.object(POLICY, "dictionary_identity", return_value={}), \
                patch.object(PROBE, "p29_require_local_terminal"), \
                patch.object(PROBE.MANUAL_PROMPTS, "require_prerequisites"), \
                patch.object(PROBE.MANUAL_PROMPTS, "ManualPrompts") as factory, \
                patch.object(PROBE, "p30_query", side_effect=ValueError("P30 manual input closed before sample")):
            factory.return_value.failed = False
            factory.return_value.total = 1
            factory.return_value.evidence.return_value = {}
            with self.assertRaises(PROBE.DISPATCHER.QualificationError):
                PROBE.qualify(Path("unused"), punctuation_manual="text", punctuation_audio_sink=reliability.SINK)
            stop.assert_called_once()
            gone.assert_called_once()
            factory.return_value.speak.assert_not_called()

    def test_manual_rejects_ssh_before_dictionary_or_daemon_and_conflicting_modes(self):
        terminal = SimpleNamespace(isatty=lambda: True)
        with patch.object(PROBE.sys, "stdin", terminal), patch.object(PROBE.sys, "stderr", terminal), \
                patch.dict(PROBE.os.environ, {"SSH_CONNECTION": "present"}), \
                patch.object(POLICY, "dictionary_identity") as identity, \
                patch.object(PROBE.os, "getuid", return_value=1000), \
                patch.object(PROBE.os, "geteuid", return_value=1000), \
                patch.object(PROBE.subprocess, "Popen") as spawn:
            with self.assertRaisesRegex(ValueError, "P30 manual listening requires a local"):
                PROBE.qualify(Path("unused"), punctuation_manual="text", punctuation_audio_sink=reliability.SINK)
            identity.assert_not_called()
            spawn.assert_not_called()
        for kwargs in ({"punctuation_manual": "text"},
                       {"punctuation_audio_sink": reliability.SINK},
                       {"punctuation_test": True, "punctuation_manual": "text",
                        "punctuation_audio_sink": reliability.SINK}):
            with self.subTest(kwargs=kwargs), self.assertRaises(PROBE.INFERENCE.InferenceError):
                PROBE.qualify(Path("unused"), **kwargs)

    def test_p30_failure_preserves_compact_early_evidence_and_cleans_daemon(self):
        identity = {"sha256": POLICY.SHA256}
        _, log = log_fixture()
        with reliability.QualificationIntegrationTests().isolated([]) as (_, stop, _, _), \
                patch.object(POLICY, "dictionary_identity", return_value=identity), \
                patch.object(PROBE, "p30_query", return_value={}), \
                patch.object(PROBE, "p30_evidence", side_effect=ValueError("missing loader evidence")), \
                patch.object(PROBE, "read_p19_log", return_value=log):
            with self.assertRaisesRegex(PROBE.DISPATCHER.QualificationError, "missing loader evidence") as caught:
                PROBE.qualify(Path("unused"), punctuation_test=True)
            compact = caught.exception.diagnostics["p30_symbol_evidence"]
            self.assertEqual(compact["symbol_transform_count"], 18)
            self.assertEqual(compact["parsed_attempt_count"], 3)
            stop.assert_called_once()

    def test_fail_closed_on_dictionary_refusal_change_or_conflicting_mode(self):
        with self.assertRaises(PROBE.INFERENCE.InferenceError):
            PROBE.qualify(Path("unused"), punctuation_test=True, plain_text_test=True)
        with reliability.QualificationIntegrationTests().isolated([]) as (spawn, stop, _, _), \
                patch.object(POLICY, "dictionary_identity", side_effect=ValueError("unreviewed")):
            with self.assertRaisesRegex(ValueError, "unreviewed"):
                PROBE.qualify(Path("unused"), punctuation_test=True)
            spawn.assert_not_called()
            stop.assert_not_called()
        with reliability.QualificationIntegrationTests().isolated([]) as (_, stop, _, _), \
                patch.object(POLICY, "dictionary_identity", side_effect=[{"hash": "a"}, {"hash": "b"}]), \
                patch.object(PROBE, "p30_query", return_value={}), \
                patch.object(PROBE, "p30_evidence", return_value={}):
            with self.assertRaisesRegex(PROBE.DISPATCHER.QualificationError, "changed"):
                PROBE.qualify(Path("unused"), punctuation_test=True)
            stop.assert_called_once()


if __name__ == "__main__":
    unittest.main()
