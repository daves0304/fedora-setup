"""Isolated maintenance state tests; never access the host state directory."""
from contextlib import contextmanager
import json
import shutil
import subprocess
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


class EligibilityTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.directory = Path(self.temporary.name)
        self.lock = self.directory / "maintenance.lock"
        self.calls = []

    def evaluate(self, automatic=True, due=True, requires_ac=True,
                 power="mains_online", busy=False, trusted=False):
        def due_probe():
            self.calls.append("due")
            return due
        def power_probe():
            self.calls.append("power")
            return power
        @contextmanager
        def lock_factory():
            self.calls.append("lock")
            try:
                yield not busy
            finally:
                self.calls.append("unlock")
        def trust_probe():
            self.calls.append("trust")
            return trusted
        return state.eligibility("security", automatic, due_probe, requires_ac,
                                 power_probe, lock_factory, trust_probe)

    def test_disabled_policy_short_circuits(self):
        self.assertEqual(self.evaluate(automatic=False)["reason"], "automatic_policy_disabled")
        self.assertEqual(self.calls, [])

    def test_not_due_short_circuits(self):
        self.assertEqual(self.evaluate(due=False)["reason"], "not_due")
        self.assertEqual(self.calls, ["due"])

    def test_offline_and_unknown_power_defer(self):
        for power, reason in (("mains_offline", "mains_offline"), ("unknown", "power_unknown")):
            self.calls.clear()
            result = self.evaluate(power=power)
            self.assertEqual(result["outcome"], "deferred")
            self.assertEqual(result["reason"], reason)
            self.assertEqual(self.calls, ["due", "power"])

    def test_lock_contention_defers_without_trust_probe(self):
        self.assertEqual(self.evaluate(busy=True)["reason"], "lock_busy")
        self.assertEqual(self.calls, ["due", "power", "lock", "unlock"])

    def test_closed_trust_gate_blocks_and_releases_lock(self):
        result = self.evaluate()
        self.assertEqual((result["outcome"], result["reason"]),
                         ("blocked", "package_trust_incomplete"))
        self.assertEqual(self.calls, ["due", "power", "lock", "due", "power", "trust", "unlock"])

    def test_mock_verified_trust_only_reports_eligibility(self):
        self.assertEqual(self.evaluate(trusted=True)["outcome"], "eligible")
        self.assertEqual(self.calls, ["due", "power", "lock", "due", "power", "trust", "unlock"])
        self.assertEqual(list(self.directory.iterdir()), [])

    def test_ac_not_required_policy(self):
        self.assertEqual(self.evaluate(requires_ac=False)["power"], "not_required")
        self.assertEqual(self.calls, ["due", "lock", "due", "trust", "unlock"])

    def test_due_state_rechecked_under_lock(self):
        with state.shared_maintenance_lock(self.lock) as acquired:
            self.assertTrue(acquired)
        due = iter((True, False))
        result = state.eligibility("security", True, lambda: next(due), True,
                                   lambda: "mains_online",
                                   lambda: state.shared_maintenance_lock(self.lock),
                                   lambda: self.fail("trust checked after due state changed"))
        self.assertEqual(result["reason"], "not_due_after_lock")

    def test_power_rechecked_under_lock(self):
        power = iter(("mains_online", "mains_offline"))
        result = state.eligibility("security", True, lambda: True, True,
                                   lambda: next(power),
                                   lambda: state.shared_maintenance_lock(self.lock),
                                   lambda: self.fail("trust checked after power changed"))
        self.assertEqual(result["reason"], "mains_offline")
        self.assertEqual(result["lock"], "acquired")

    def test_real_lock_contention_and_release(self):
        with state.shared_maintenance_lock(self.lock) as acquired:
            self.assertTrue(acquired)
            with state.shared_maintenance_lock(self.lock) as second:
                self.assertFalse(second)
        with state.shared_maintenance_lock(self.lock) as acquired:
            self.assertTrue(acquired)
        self.assertTrue(self.lock.exists())

    @unittest.skipUnless(shutil.which("flock"), "util-linux flock not installed")
    def test_util_linux_flock_interoperability(self):
        with state.shared_maintenance_lock(self.lock):
            result = subprocess.run(["flock", "-n", str(self.lock), "/usr/bin/true"])
            self.assertEqual(result.returncode, 1)
        result = subprocess.run(["flock", "-n", str(self.lock), "/usr/bin/true"])
        self.assertEqual(result.returncode, 0)

    def test_lock_release_after_exception(self):
        with self.assertRaisesRegex(RuntimeError, "simulated"):
            with state.shared_maintenance_lock(self.lock):
                raise RuntimeError("simulated")
        with state.shared_maintenance_lock(self.lock) as acquired:
            self.assertTrue(acquired)

    def test_untrusted_lock_is_error_not_contention(self):
        self.lock.symlink_to("/dev/null")
        with self.assertRaises(OSError):
            with state.shared_maintenance_lock(self.lock):
                self.fail("symlink accepted")
        self.lock.unlink()
        self.lock.touch()
        self.lock.chmod(0o666)
        with self.assertRaises(ValueError):
            with state.shared_maintenance_lock(self.lock):
                self.fail("writable lock accepted")

    def test_mains_detection_and_unknown_power(self):
        self.assertEqual(state.mains_power_state(self.directory), "unknown")
        battery = self.directory / "BAT0"
        battery.mkdir()
        (battery / "type").write_text("Battery")
        self.assertEqual(state.mains_power_state(self.directory), "unknown")
        mains = self.directory / "AC0"
        mains.mkdir()
        (mains / "type").write_text("Mains")
        self.assertEqual(state.mains_power_state(self.directory), "unknown")
        (mains / "online").write_text("0")
        self.assertEqual(state.mains_power_state(self.directory), "mains_offline")
        (mains / "online").write_text("1")
        self.assertEqual(state.mains_power_state(self.directory), "mains_online")
        (mains / "online").write_text("invalid")
        self.assertEqual(state.mains_power_state(self.directory), "unknown")


if __name__ == "__main__":
    unittest.main(verbosity=2)
