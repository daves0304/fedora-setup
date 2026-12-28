"""Portable, simulated provider capability tests. No live package operations."""
import importlib.util
from pathlib import Path
from subprocess import CompletedProcess
from types import SimpleNamespace
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location(
    "provider_capabilities", ROOT / "roles/fedora_package_trust/files/provider_capabilities.py")
PROVIDER = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(PROVIDER)
FP = "a" * 40


def policy(profile="runtime"):
    return {"distribution": "Fedora", "architecture": "x86_64",
            "profile": profile, "interpreter": "/usr/bin/python3",
            "versions": {"architectures": ["x86_64"], "dnf": ["5.4.10.0"], "rpm": ["6.1.0"]},
            "release_fingerprints": [FP], "release_key_source": "file:///example.key"}


class CapabilityTests(unittest.TestCase):
    def evaluate(self, data=None, missing=(), incorrect_versions=None, key=None,
                 live_keys=None, missing_binding=None, sign_methods=False, aliases=True):
        data = policy() if data is None else data
        incorrect_versions = incorrect_versions or {}
        versions = {"dnf": "5.4.10.0", "libdnf5": "5.4.10.0", "rpm": "6.1.0",
                    "rpmkeys": "6.1.0", "gpg": "2.4.9", **incorrect_versions}

        def version(tool, regex):
            label = {PROVIDER.RPM: "rpm", PROVIDER.RPMKEYS: "rpmkeys",
                     PROVIDER.GPG: "gpg"}.get(tool)
            if label is None:
                label = "libdnf5" if "libdnf5" in regex else "dnf"
            return versions[label]

        def module(name):
            if name == missing_binding:
                raise ImportError("not installed")
            if name == "rpm":
                methods = {"TransactionSet": lambda: None}
                if sign_methods:
                    methods.update({m: lambda: None for m in ("addSign", "delSign", "addMacro")})
                return SimpleNamespace(**methods)
            classes = {cls: SimpleNamespace(**{m: lambda: None for m in methods})
                       for cls, methods in PROVIDER.SURFACE[name].items()}
            if missing_binding == name + ".method":
                cls, methods = next(iter(PROVIDER.SURFACE[name].items()))
                delattr(classes[cls], methods[0])
            return SimpleNamespace(**classes)

        with patch.object(PROVIDER.os.path, "isfile", side_effect=lambda p: p not in missing), \
             patch.object(PROVIDER.os, "access", return_value=True), \
             patch.object(PROVIDER.os.path, "samefile",
                          side_effect=lambda a, b: a == b or aliases), \
             patch.object(PROVIDER, "read_version", side_effect=version), \
             patch.object(PROVIDER.importlib, "import_module", side_effect=module), \
             patch.object(PROVIDER, "inspect_release_key", return_value={FP} if key is None else key), \
             patch.object(PROVIDER, "installed_keys", return_value={FP} if live_keys is None else live_keys):
            return PROVIDER.preflight(data)

    def test_runtime_no_qualification_tools_or_desktop(self):
        result = self.evaluate(missing=("/usr/bin/yum", "/usr/bin/rpmsign", "/usr/bin/orca"))
        self.assertTrue(result["ready"])
        self.assertEqual(result["authorization"], "closed")

    def test_qualification_requires_native_signing_and_yum(self):
        bad = self.evaluate(policy("qualification"), missing=("/usr/bin/yum",))
        self.assertFalse(bad["ready"])
        self.assertTrue(any("addSign" in b for b in bad["blockers"]))
        self.assertTrue(any("yum" in b for b in bad["blockers"]))
        self.assertTrue(self.evaluate(policy("qualification"), sign_methods=True)["ready"])

    def test_missing_tools_block(self):
        for path in (PROVIDER.DNF, PROVIDER.RPM, PROVIDER.RPMKEYS, PROVIDER.GPG, "/usr/bin/dnf"):
            with self.subTest(path=path):
                result = self.evaluate(missing=(path,))
                self.assertFalse(result["ready"])
                self.assertIn("missing executable " + path, result["blockers"])

    def test_version_and_frontend_drift(self):
        for field in ("dnf", "libdnf5", "rpm", "rpmkeys"):
            with self.subTest(field=field):
                self.assertFalse(self.evaluate(incorrect_versions={field: "99.0"})["ready"])
        self.assertFalse(self.evaluate(aliases=False)["ready"])

    def test_missing_or_incompatible_bindings(self):
        for module in (*PROVIDER.SURFACE, "rpm", "libdnf5.base.method"):
            with self.subTest(module=module):
                self.assertFalse(self.evaluate(missing_binding=module)["ready"])

    def test_unreviewed_platform(self):
        for patch_values in ({"distribution": "Other"}, {"versions": {}}, {"architecture": "arm64"},
                             {"profile": "install"}):
            self.assertFalse(self.evaluate(dict(policy(), **patch_values))["ready"])

    def test_untrusted_missing_release_keys(self):
        for result in (self.evaluate(key={"b" * 40}), self.evaluate(live_keys=set()),
                       self.evaluate(live_keys={"b" * 40}),
                       self.evaluate(dict(policy(), release_fingerprints=[]))):
            self.assertFalse(result["ready"])
            self.assertEqual(result["authorization"], "closed")

    def test_non_system_target_interpreter(self):
        self.assertFalse(self.evaluate(dict(policy(), interpreter="/opt/python"),
                                       aliases=False)["ready"])

    def test_no_installed_keys_does_not_query_rpmkeys(self):
        with patch.object(PROVIDER, "run", return_value=CompletedProcess([], 1, "", "")) as run:
            with self.assertRaises(ValueError):
                PROVIDER.installed_keys()
            run.assert_called_once_with([PROVIDER.RPM, "-q", "gpg-pubkey"])

    def test_native_version_only_accepts_one_expected_line(self):
        for text in ("dnf5 version 5.4.10.0\n", "dnf5 version 5.4.10.0\n\nplugins\n"):
            with patch.object(PROVIDER, "run", return_value=CompletedProcess([], 0, text, "")) as run:
                self.assertEqual(PROVIDER.read_version(PROVIDER.DNF, r"^dnf5 version ([0-9.]+)$"),
                                 "5.4.10.0")
                run.assert_called_once_with([PROVIDER.DNF, "--version"])
        for text in ("unknown\n", "dnf5 version 5.4.10.0\ndnf5 version 5.4.10.0\n"):
            with patch.object(PROVIDER, "run", return_value=CompletedProcess([], 0, text, "")):
                with self.assertRaises(ValueError):
                    PROVIDER.read_version(PROVIDER.DNF, r"^dnf5 version ([0-9.]+)$")

    def test_gpg_primary_and_subkey(self):
        text = "pub:::::::::\nfpr:::::::::" + FP.upper() + ":\nsub:::::::::\nfpr:::::::::" + "B" * 40 + ":\n"
        self.assertEqual(PROVIDER.fingerprints_from_gpg(text), {FP})
        for bad in ("", "pub:::::::::\n", "pub:::::::::\nfpr:::::::::bad:\n"):
            with self.assertRaises(ValueError):
                PROVIDER.fingerprints_from_gpg(bad)

    def test_non_local_bootstrap_source_refused_before_subprocess(self):
        with patch.object(PROVIDER.subprocess, "run") as run:
            with self.assertRaises(ValueError):
                PROVIDER.inspect_release_key("https://example.test/key")
            run.assert_not_called()


if __name__ == "__main__":
    unittest.main()
