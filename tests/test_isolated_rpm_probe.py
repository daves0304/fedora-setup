import importlib.util
from pathlib import Path
from subprocess import CompletedProcess
import unittest
import tempfile
from unittest.mock import patch

path = Path(__file__).resolve().parents[1] / "roles/fedora_package_trust/files/isolated_rpm_probe.py"
spec = importlib.util.spec_from_file_location("isolated_rpm_probe", path)
probe = importlib.util.module_from_spec(spec)
spec.loader.exec_module(probe)


class Checks(unittest.TestCase):
    def result(self, code, output):
        return CompletedProcess([], code, output, "")

    def test_full_acceptance(self):
        self.assertEqual(probe.classify(self.result(0, "/x.rpm: digests signatures OK\n"), "/x.rpm"), "accepted")

    def test_missing_signature(self):
        self.assertEqual(probe.classify(self.result(1, "/x.rpm: digests SIGNATURES NOT OK\n"), "/x.rpm"), "signature_rejected")

    def test_bad_digest(self):
        for verdict in ("DIGESTS signatures NOT OK", "DIGESTS SIGNATURES NOT OK", "DIGESTS NOT OK"):
            self.assertEqual(probe.classify(self.result(1, "/x.rpm: " + verdict), "/x.rpm"), "digest_rejected")

    def test_ambiguous_and_partial_results_fail_closed(self):
        for code, verdict in ((0, "digests OK"), (0, "signatures OK"),
                              (0, "digests SIGNATURES NOT OK"), (1, "digests signatures OK"),
                              (255, "digests SIGNATURES NOT OK"), (1, "error"),
                              (0, "digests signatures OK\nadditional line")):
            self.assertEqual(probe.classify(self.result(code, "/x.rpm: " + verdict), "/x.rpm"), "unrecognised")

    def test_wrong_specimen(self):
        self.assertEqual(probe.classify(self.result(0, "/other.rpm: digests signatures OK"), "/x.rpm"), "unrecognised")

    def test_empty_keyring(self):
        self.assertEqual(probe.fingerprints(self.result(0, "")), [])

    def test_full_fingerprint_only(self):
        fp = "a" * 40
        self.assertEqual(probe.fingerprints(self.result(0, fp + " Fedora user public key\n")), [fp])
        for output in ("key public key", "a" * 16 + " user public key", "warning"):
            with self.assertRaises(probe.ProbeError):
                probe.fingerprints(self.result(0, output))

    def test_keyring_failure(self):
        with self.assertRaises(probe.ProbeError):
            probe.fingerprints(self.result(1, ""))

    def test_root_refusal_before_running_commands(self):
        with patch.object(probe.os, "geteuid", return_value=0), patch.object(probe, "run") as run:
            result = probe.probe({})
            self.assertFalse(result["verified"])
            self.assertEqual(result["stage"], "initialisation")
            run.assert_not_called()

    def test_gpg_primary_fingerprint_not_subkey(self):
        fp = "A" * 40
        sub = "B" * 40
        data = f"pub:::::::::\nfpr:::::::::{fp}:\nsub:::::::::\nfpr:::::::::{sub}:\n"
        self.assertEqual(probe.gpg_primary_fingerprints(self.result(0, data)), [fp.lower()])

    def test_malformed_signer_fingerprint_refused(self):
        with self.assertRaises(probe.ProbeError):
            probe.gpg_primary_fingerprints(self.result(0, "pub:::::::::\nfpr:::::::::short:\n"))

    def test_signer_listing_failure_refused(self):
        with self.assertRaises(probe.ProbeError):
            probe.gpg_primary_fingerprints(self.result(1, ""))

    def test_native_signature_edit_uses_isolated_inputs(self):
        with patch.object(probe, "run") as run:
            probe.edit_test_signature("sign", "/tmp/negative.rpm", "/tmp/private-db",
                                      "/tmp/private-gpg", "a" * 40)
            args = run.call_args.args[0]
            self.assertEqual(args[:4], ["/usr/bin/python3", "-I", "-B", "-c"])
            self.assertEqual(args[-5:], ["sign", "/tmp/negative.rpm", "/tmp/private-db",
                                         "/tmp/private-gpg", "a" * 40])
            self.assertIn('rpm.addMacro("_dbpath", db)', args[4])
            self.assertIn('os.environ["GNUPGHOME"] = home', args[4])

    def test_unsupported_signature_edit_refused(self):
        with patch.object(probe, "run") as run:
            with self.assertRaises(probe.ProbeError):
                probe.edit_test_signature("install", "/tmp/test.rpm", "/tmp/db", "/tmp/gpg")
            run.assert_not_called()

    def exercise_negative_controls(self, unsigned_accepted=False):
        with tempfile.TemporaryDirectory() as work:
            root = Path(work)
            trusted, empty = root / "trusted", root / "empty"
            expected, alternate = "a" * 40, "b" * 40
            keys = {str(trusted): [expected], str(empty): []}
            calls = []

            def run(args, timeout=60):
                calls.append(args)
                if args[0] == "/usr/bin/gpgconf":
                    return self.result(0, "")
                if args[0] == "/usr/bin/gpg":
                    if "--list-keys" in args:
                        return self.result(0, f"pub:::::::::\nfpr:::::::::{alternate}:\n")
                    if "--export" in args:
                        return self.result(0, "-----BEGIN PGP PUBLIC KEY BLOCK-----\n")
                    return self.result(0, "")
                db = args[args.index("--dbpath") + 1]
                if "--import" in args:
                    keys[db] = [alternate]
                return self.result(0, "".join(f"{key} test public key\n" for key in keys.get(db, [])))

            def edit(mode, path, db, home, fingerprint=""):
                path.write_bytes(path.read_bytes() + mode.encode())
                return self.result(0, "")

            def check(db, path, verbose=False):
                if verbose:
                    return self.result(1, "Header RSA signature: " +
                                       ("NOTFOUND" if path.name == "unsigned.rpm" else "NOKEY") + "\n")
                if ((path.name == "unsigned.rpm" and unsigned_accepted) or
                        (path.name == "unapproved.rpm" and db.name == "test-signer")):
                    return self.result(0, str(path) + ": digests signatures OK")
                return self.result(1, str(path) + ": digests SIGNATURES NOT OK")

            report = {}
            with patch.object(probe, "run", side_effect=run), patch.object(
                    probe, "check", side_effect=check), patch.object(
                    probe, "edit_test_signature", side_effect=edit):
                if unsigned_accepted:
                    with self.assertRaises(probe.ProbeError):
                        probe.qualify_negative_signatures(root, trusted, empty, [expected], b"specimen", report)
                else:
                    probe.qualify_negative_signatures(root, trusted, empty, [expected], b"specimen", report)
                    self.assertEqual(report["test_signer_verdict"], "accepted")
                    self.assertEqual(report["unapproved_verdict"], "signature_rejected")
                    self.assertEqual(report["unsigned_verdict"], "signature_rejected")
                    self.assertEqual(keys[str(trusted)], [expected])
                self.assertTrue(report["test_agent_stopped"])
                self.assertEqual(calls[-1], ["/usr/bin/gpgconf", "--homedir",
                                             str(root / "gnupg"), "--kill", "all"])

    def test_negative_control_workflow(self):
        self.exercise_negative_controls()

    def test_unsigned_acceptance_fails_and_cleans_agent(self):
        self.exercise_negative_controls(unsigned_accepted=True)

    def test_explicit_strict_policy_and_backend(self):
        with patch.object(probe, "run") as run:
            probe.check("/tmp/private", "/tmp/specimen.rpm")
            self.assertEqual(run.call_args.args[0],
                ["/usr/bin/rpmkeys", "--dbpath", "/tmp/private", "--define",
                 "_keyring rpmdb", "--define", "_db_backend sqlite", "--define",
                 "_pkgverify_level all", "--define", "_pkgverify_flags 0x0",
                 "--checksig", "/tmp/specimen.rpm"])


if __name__ == "__main__":
    unittest.main()
