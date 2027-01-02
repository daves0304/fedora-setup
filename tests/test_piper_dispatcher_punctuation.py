"""P30 installed dictionary identity, synthetic SSIP and exact module evidence."""
import hashlib
from pathlib import Path
from types import SimpleNamespace
import tempfile
import unittest
from unittest.mock import patch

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


def log_fixture():
    module = ["P29_MODEL_LOADED"]
    daemon = ("symbols: Trying to load symbols.dic for 'en_GB' from '/missing'\n"
              "symbols: Failed to open file '/missing': No such file\n"
              f"symbols: Trying to load symbols.dic for 'en' from '{POLICY.DICTIONARY}'\n"
              "symbols: Successful\n"
              f"symbols: Trying to load symbols.dic for 'base' from '{POLICY.BASE_DICTIONARY}'\n"
              "symbols: Successful\n")
    for number, (case, output) in enumerate(zip(POLICY.CASES, EXPECTED), 1):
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

    def test_no_pcm_shortfall_or_extra_audio(self):
        module, daemon = log_fixture()
        with self.assertRaises(ValueError):
            self.evidence(module, daemon.replace("Got audio: eventually 10000 bytes", "Got audio: eventually 2 bytes", 1))
        with self.assertRaises(ValueError):
            self.evidence(module, daemon + "Got audio: eventually 10000 bytes\n")
        with self.assertRaises(ValueError):
            self.evidence(module + "P29_ERROR synthesis_failed\n", daemon)


class QueryTests(unittest.TestCase):
    def data(self):
        data = frame(216) + frame(202) + frame(220) * 3
        data += b"".join(frame(code) for code in (201, 209, 205, 219, 204, 207, 206, 203, 218))
        data += frame(251, "en-gb") + frame(251, 0) + frame(251, 100)
        for n, (level, command, _, _) in enumerate(POLICY.CASES, 1):
            data += frame(205) + frame(251, level)
            if command == "SPEAK":
                data += frame(230)
            data += frame(225, n) + frame(701, n, 7) + frame(702, n, 7) + frame(251, level)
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
