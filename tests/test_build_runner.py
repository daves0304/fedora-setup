"""Exercise the actual build entry point in an isolated synthetic checkout."""
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1]


class BuildRunnerTests(unittest.TestCase):
    def run_build(self, tests, policy_status=0):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / "scripts").mkdir()
            (root / "tests").mkdir()
            shutil.copyfile(ROOT / "scripts/test_build.py", root / "scripts/test_build.py")
            (root / "scripts/check_build_policy.py").write_text(
                f"print('policy checkpoint')\nraise SystemExit({policy_status})\n", encoding="utf-8")
            (root / "tests/test_example.py").write_text(
                "import unittest\n\nclass Examples(unittest.TestCase):\n" + tests,
                encoding="utf-8")
            return subprocess.run([sys.executable, "-B", str(root / "scripts/test_build.py")],
                                  cwd=root, text=True, capture_output=True, timeout=10, check=False)

    def test_success_summary_without_individual_passes_or_skip_names(self):
        result = self.run_build("    def test_pass(self):\n        self.assertTrue(True)\n"
                                "    @unittest.skip('fixture skip')\n"
                                "    def test_skip(self):\n        pass\n")
        self.assertEqual(result.returncode, 0)
        self.assertIn("policy checkpoint", result.stdout)
        self.assertIn("Ran 2 tests", result.stderr)
        self.assertIn("OK (skipped=1)", result.stderr)
        self.assertNotIn("test_pass", result.stderr)
        self.assertNotIn("test_skip", result.stderr)

    def test_failure_and_error_keep_diagnostics_and_nonzero_status(self):
        result = self.run_build("    def test_pass(self):\n        self.assertTrue(True)\n"
                                "    def test_fail(self):\n        self.fail('fixture assertion')\n"
                                "    def test_error(self):\n        raise RuntimeError('fixture error')\n")
        self.assertEqual(result.returncode, 1)
        self.assertIn("FAIL: test_fail", result.stderr)
        self.assertIn("ERROR: test_error", result.stderr)
        self.assertIn("fixture assertion", result.stderr)
        self.assertIn("fixture error", result.stderr)
        self.assertIn("Ran 3 tests", result.stderr)
        self.assertIn("FAILED (failures=1, errors=1)", result.stderr)
        self.assertNotIn("test_pass", result.stderr)

    def test_policy_refusal_prevents_test_discovery_and_propagates_status(self):
        result = self.run_build("    def test_never_runs(self):\n        self.fail('must not run')\n",
                                policy_status=7)
        self.assertEqual(result.returncode, 7)
        self.assertIn("policy checkpoint", result.stdout)
        self.assertNotIn("Ran", result.stderr)
        self.assertNotIn("must not run", result.stderr)
