"""Isolated maintenance state tests; never access the host state directory."""
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] /
                      "roles/fedora_update_state/files"))
import maintenance_state as state

NOW = 1700000000


class MaintenanceStateTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.directory = Path(self.temporary.name)

    def status(self, job="security", frequency="daily", now=NOW):
        return state.status(self.directory, job, frequency, now)

    def record(self, job="security", completed=NOW):
        state.record_success(self.directory, job, completed)

    def test_never_completed_and_missing_directory(self):
        self.assertTrue(self.status()["due"])
        self.assertIsNone(self.status()["last_success_utc"])
        self.assertTrue(state.status(self.directory / "missing", "security", "daily", NOW)["due"])
        self.assertEqual(list(self.directory.iterdir()), [])

    def test_daily_exact_boundary(self):
        self.record()
        self.assertFalse(self.status(now=NOW + 86399)["due"])
        self.assertTrue(self.status(now=NOW + 86400)["due"])

    def test_weekly_exact_boundary(self):
        for job in ("routine", "flatpak"):
            self.record(job)
            self.assertFalse(self.status(job, "weekly", NOW + 604799)["due"])
            self.assertTrue(self.status(job, "weekly", NOW + 604800)["due"])

    def test_isolation_and_persistence(self):
        self.record()
        self.assertFalse(self.status()["due"])
        self.assertTrue(self.status("routine", "weekly")["due"])
        self.assertTrue(self.status("flatpak", "weekly")["due"])
        self.assertEqual(state.read_success(Path(str(self.directory)), "security"), NOW)

    def test_deferred_or_failed_attempt_does_not_change_record(self):
        self.record()
        path = self.directory / "security.json"
        before = path.read_bytes(), path.stat().st_mtime_ns
        for _ in range(3):
            self.assertTrue(self.status(now=NOW + 86400)["due"])
        self.assertEqual((path.read_bytes(), path.stat().st_mtime_ns), before)

    def test_success_resets_interval(self):
        self.record()
        self.record(completed=NOW + 86400)
        self.assertFalse(self.status(now=NOW + 86400)["due"])
        self.assertTrue(self.status(now=NOW + 172800)["due"])

    def test_duplicate_success_is_idempotent(self):
        self.record()
        path = self.directory / "security.json"
        original = path.stat().st_mtime_ns
        self.record()
        self.assertEqual(path.stat().st_mtime_ns, original)

    def test_interrupted_atomic_replace_preserves_previous_success(self):
        self.record()
        with patch.object(state.os, "replace", side_effect=OSError("simulated interrupted write")):
            with self.assertRaises(OSError):
                self.record(completed=NOW + 1)
        self.assertEqual(state.read_success(self.directory, "security"), NOW)
        self.assertEqual([p.name for p in self.directory.iterdir()], ["security.json"])

    def test_invalid_corrupt_and_mismatched_records(self):
        path = self.directory / "security.json"
        for data in ("{", json.dumps({"version": 2, "job": "security", "last_success_epoch": NOW}),
                     json.dumps({"version": 1, "job": "flatpak", "last_success_epoch": NOW}),
                     json.dumps({"version": 1, "job": "security", "last_success_epoch": True})):
            path.write_text(data)
            path.chmod(0o600)
            with self.assertRaises(ValueError):
                self.status()

    def test_future_state_and_backward_completion(self):
        self.record()
        with self.assertRaisesRegex(ValueError, "future"):
            self.status(now=NOW - 1)
        with self.assertRaisesRegex(ValueError, "backwards"):
            self.record(completed=NOW - 1)
        with self.assertRaisesRegex(ValueError, "future"):
            self.record(completed=253402300799)

    def test_untrusted_permissions_and_symlink(self):
        self.record()
        path = self.directory / "security.json"
        path.chmod(0o644)
        with self.assertRaises(ValueError):
            self.status()
        path.unlink()
        path.symlink_to("/dev/null")
        with self.assertRaises(OSError):
            self.status()
        path.unlink()
        self.directory.chmod(0o755)
        with self.assertRaises(ValueError):
            self.status()

    def test_invalid_job_and_frequency(self):
        with self.assertRaises(ValueError):
            self.status(job="../outside")
        with self.assertRaises(ValueError):
            self.status(frequency="monthly")


if __name__ == "__main__":
    unittest.main(verbosity=2)
