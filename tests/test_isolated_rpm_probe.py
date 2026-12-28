import importlib.util
from pathlib import Path
from subprocess import CompletedProcess
import unittest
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
