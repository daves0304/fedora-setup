import base64
from contextlib import nullcontext
import hashlib
import importlib.util
from pathlib import Path
from subprocess import CompletedProcess
import unittest
import tempfile
from types import SimpleNamespace
import stat
from unittest.mock import patch

path = Path(__file__).resolve().parents[1] / "roles/fedora_package_trust/files/positive_transaction_probe.py"
spec = importlib.util.spec_from_file_location("positive_transaction_probe", path)
probe = importlib.util.module_from_spec(spec)
spec.loader.exec_module(probe)


class TransactionTests(unittest.TestCase):
    def fixture(self):
        data = b"test only"
        return {"name": "hello-2.12.3-2.fc45.x86_64.rpm",
                "sha256": hashlib.sha256(data).hexdigest(),
                "data": base64.b64encode(data).decode()}

    def test_fixture_bytes(self):
        self.assertEqual(probe.fixture_bytes(self.fixture()), b"test only")

    def test_bad_fixture_refused(self):
        for fields in ({"name": "../hello.rpm"}, {"sha256": "0" * 64},
                       {"name": "other.rpm"}, {"data": ""}):
            with self.assertRaises(probe.ProbeError):
                probe.fixture_bytes(dict(self.fixture(), **fields))

    def test_dnf_test_flag_and_no_repositories(self):
        for tool in probe.DNF_TOOLS:
            self.assertEqual(probe.dnf_args(tool), [tool, "--disable-repo=*",
                                                   "--setopt=tsflags=test", "--assumeyes"])
        with self.assertRaises(probe.ProbeError):
            probe.dnf_args("/usr/bin/other")

    def test_rpm_test_flag(self):
        self.assertEqual(probe.rpm_test_args("/tmp/hello.rpm"),
                         ["/usr/bin/rpm", "--test", "--install", "--verbose", "/tmp/hello.rpm"])

    def test_empty_repo_list(self):
        for output in ("", "No repositories available\n", "repo id      repo name\n"):
            self.assertTrue(probe.no_enabled_repositories(CompletedProcess([], 0, output, "")))
        for code, output in ((1, ""), (0, "repo id repo name\nfedora Fedora\n"),
                             (0, "unexpected output")):
            self.assertFalse(probe.no_enabled_repositories(CompletedProcess([], code, output, "")))

    def test_full_key_list(self):
        fp = "a" * 40
        self.assertEqual(probe.key_listing(CompletedProcess([], 0, fp + " test public key\n", "")), [fp])
        with self.assertRaises(probe.ProbeError):
            probe.key_listing(CompletedProcess([], 0, "unknown key\n", ""))

    def test_native_policy_drift(self):
        for output in ("none\n0x20100\n0xf0000\n", "all\n0x0\n0xf0000\n"):
            with patch.object(probe, "run", return_value=CompletedProcess([], 0, output, "")):
                with self.assertRaises(probe.ProbeError):
                    probe.native_policy(3)
        with patch.object(probe, "run", return_value=CompletedProcess([], 0, "all\n0x20100\n0xf0000\n", "")):
            probe.native_policy(3)

    def test_unprivileged_refusal(self):
        with patch.object(probe.os, "geteuid", return_value=1000), patch.object(probe, "run") as run:
            self.assertFalse(probe.probe({})["verified"])
            run.assert_not_called()

    def exercise_probe(self, repo_drift=False, with_negatives=False, unexpected_accept=False):
        fp = "a" * 40
        payload = {"fixture": self.fixture(), "allowed_fingerprints": [fp],
                   "specimen_fingerprints": [fp]}
        if with_negatives:
            payload["negatives"] = {}
            payload["unapproved_fingerprint"] = "b" * 40
            for case in probe.NEGATIVE_CASES:
                data = case.encode()
                payload["negatives"][case] = dict(self.fixture(),
                    data=base64.b64encode(data).decode(), sha256=hashlib.sha256(data).hexdigest())
        calls = []
        before = (["base-1"], [fp + " test public key"], [fp])

        def run(args, fd, timeout=120):
            calls.append(args)
            if "--eval" in args:
                return CompletedProcess(args, 0, "all\n0x20100\n0xf0000\n", "")
            if "-q" in args:
                return CompletedProcess(args, 1, "package hello is not installed\n", "")
            if "--checksig" in args:
                case = Path(args[-1]).parent.name
                if case in probe.NEGATIVE_CASES:
                    verdict = "DIGESTS signatures NOT OK" if case == "tampered" else "digests SIGNATURES NOT OK"
                    return CompletedProcess(args, 1, args[-1] + ": " + verdict + "\n", "")
                return CompletedProcess(args, 0, args[-1] + ": digests signatures OK\n", "")
            if "--dump-main-config" in args:
                return CompletedProcess(args, 0, "pkg_gpgcheck = 1\nlocalpkg_gpgcheck = 1\ntsflags = test\n", "")
            if "repolist" in args:
                return CompletedProcess(args, 0, "fedora Fedora\n" if repo_drift else "", "")
            if "install" in args:
                self.assertIn("--setopt=tsflags=test", args)
                self.assertIn("--disable-repo=*", args)
            else:
                self.assertIn("--test", args)
            case = Path(args[-1]).parent.name
            if case in probe.NEGATIVE_CASES and not unexpected_accept:
                return CompletedProcess(args, 1, "", "digest: BAD" if case == "tampered" else "GPG check FAILED")
            return CompletedProcess(args, 0, "Transaction Summary\nhello\n", "")

        with tempfile.TemporaryDirectory() as work:
            # All operating-system paths, privilege and lock operations are simulated.
            with patch.object(probe.os, "geteuid", return_value=0), patch.object(
                    probe.Path, "resolve", return_value=Path("/usr/bin/dnf5")), patch.object(
                    probe.os, "open", return_value=4), patch.object(
                    probe.os, "fstat", return_value=SimpleNamespace(
                        st_mode=stat.S_IFREG | 0o600, st_uid=0, st_nlink=1)), patch.object(
                    probe.os, "close") as close, patch.object(probe.fcntl, "flock"), patch.object(
                    probe.tempfile, "TemporaryDirectory", return_value=nullcontext(work)), patch.object(
                    probe, "snapshot", return_value=before), patch.object(probe, "run", side_effect=run):
                result = probe.probe(payload)
                self.assertEqual(result["verified"], not (repo_drift or unexpected_accept))
                self.assertTrue(result["installed_packages_unchanged"])
                close.assert_called_once_with(4)
                transactions = [a for a in calls if "install" in a or "--install" in a]
                self.assertEqual(len(transactions), 0 if repo_drift else
                                 (4 if unexpected_accept else (12 if with_negatives else 3)))
                if with_negatives and not unexpected_accept:
                    self.assertTrue(result["negative_controls_verified"])
                    self.assertEqual(len(result["negative_results"]), 3)
                if unexpected_accept:
                    self.assertEqual(result["negative_results"]["unsigned"]["dnf"]["verdict"], "unrecognised")

    def test_mocked_all_positive_tests(self):
        self.exercise_probe()

    def test_repo_drift_prevents_native_transaction(self):
        self.exercise_probe(repo_drift=True)

    def test_mocked_negative_transactions(self):
        self.exercise_probe(with_negatives=True)

    def test_negative_acceptance_fails_closed(self):
        self.exercise_probe(with_negatives=True, unexpected_accept=True)

    def test_native_signature_rejection_messages(self):
        for detail in ("GPG check FAILED", "Header RSA Signature: NOKEY", "error: no signature",
                       "package is not signed", "Signature verification failed", "Public key not installed"):
            self.assertEqual(probe.negative_verdict(CompletedProcess([], 1, "", detail)), "signature_rejected")

    def test_native_digest_rejection_messages(self):
        for detail in ("Payload SHA256 digest: BAD", "checksum mismatch", "digest verification failed"):
            self.assertEqual(probe.negative_verdict(CompletedProcess([], 1, "", detail)), "digest_rejected")

    def test_noncryptographic_failure_not_a_pass(self):
        for code, output in ((1, "Permission denied"), (1, "dependency resolution failed"),
                             (1, "Repository not available"), (0, "GPG check FAILED"),
                             (255, "signature verification failed"), (-9, "NOKEY")):
            self.assertEqual(probe.negative_verdict(CompletedProcess([], code, "", output)), "unrecognised")

    def test_native_child_inherits_shared_fd(self):
        with patch.object(probe.subprocess, "run") as run:
            probe.run(["/usr/bin/rpm", "--test"], 4)
            self.assertEqual(run.call_args.kwargs["pass_fds"], (4,))


if __name__ == "__main__":
    unittest.main()
