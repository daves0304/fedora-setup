"""Provisioning and manifest tests using temporary files and real shared locks."""
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "roles/fedora_update_worker/files"))
sys.path.insert(0, str(ROOT / "roles/fedora_update_state/files"))
import maintenance_state as state
import provision_runtime as provision
import rpm_preview_worker as worker


class ProvisionTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.parent = Path(self.temp.name)
        self.runtime = self.parent / "runtime"
        self.lock = self.parent / "lock"
        self.files = {name: "fixture " + name for name in provision.FILES}

    def lock_factory(self):
        return state.shared_maintenance_lock(self.lock)

    def apply(self, files=None, check=False):
        return provision.provision(self.runtime, self.files if files is None else files,
                                   self.lock_factory, check)

    def test_check_predicts_without_writing_or_locking(self):
        result = self.apply(check=True)
        self.assertTrue(result["changed"])
        self.assertIn(provision.MANIFEST, result["files_changed"])
        self.assertFalse(self.runtime.exists())
        self.assertFalse(self.lock.exists())

    def test_apply_converges_with_manifest_and_permissions(self):
        self.assertTrue(self.apply()["changed"])
        digest = worker.validate_runtime_manifest(self.runtime)
        self.assertEqual(self.runtime.stat().st_mode & 0o777, 0o700)
        for path in self.runtime.iterdir():
            self.assertEqual(path.stat().st_mode & 0o777, 0o600)
        self.assertFalse(self.apply(check=True)["changed"])
        self.assertFalse(self.apply()["changed"])
        self.assertEqual(digest, worker.validate_runtime_manifest(self.runtime))

    def test_busy_lock_cannot_modify_runtime(self):
        self.apply()
        changed = dict(self.files, **{"policy.json": "updated"})
        before = worker.validate_runtime_manifest(self.runtime)
        with self.lock_factory() as acquired:
            self.assertTrue(acquired)
            with self.assertRaises(provision.RuntimeBusy):
                self.apply(changed)
            self.assertTrue(self.apply(changed, check=True)["changed"])
        self.assertEqual(before, worker.validate_runtime_manifest(self.runtime))

    def test_every_runtime_write_occurs_under_lock(self):
        original = provision.atomic_write
        writes = []
        def observe(path, data):
            with self.lock_factory() as acquired:
                self.assertFalse(acquired)
            writes.append(path.name)
            original(path, data)
        with patch.object(provision, "atomic_write", side_effect=observe):
            self.apply()
        self.assertEqual(writes[-1], provision.MANIFEST)

    def test_interrupted_update_rejects_mixed_runtime_then_repairs(self):
        self.apply()
        old_digest = worker.validate_runtime_manifest(self.runtime)
        changed = dict(self.files, **{"initialise.yml": "updated", "policy.json": "updated"})
        original = provision.atomic_write
        def interrupted(path, data):
            if path.name == provision.MANIFEST:
                raise OSError("simulated interrupted deployment")
            original(path, data)
        with patch.object(provision, "atomic_write", side_effect=interrupted):
            with self.assertRaises(OSError):
                self.apply(changed)
        with self.assertRaisesRegex(ValueError, "content mismatch"):
            worker.validate_runtime_manifest(self.runtime)
        with self.lock_factory() as acquired:
            self.assertTrue(acquired)
        self.assertTrue(self.apply(changed)["changed"])
        self.assertNotEqual(old_digest, worker.validate_runtime_manifest(self.runtime))
        self.assertFalse(self.apply(changed)["changed"])

    def test_manifest_refuses_tampered_content_or_mode(self):
        self.apply()
        policy = self.runtime / "policy.json"
        policy.write_text("tampered")
        with self.assertRaisesRegex(ValueError, "content mismatch"):
            worker.validate_runtime_manifest(self.runtime)
        self.apply()
        policy.chmod(0o644)
        with self.assertRaisesRegex(ValueError, "unsafe"):
            worker.validate_runtime_manifest(self.runtime)

    def test_runtime_cache_removed_under_lock(self):
        self.apply()
        cache = self.runtime / "__pycache__"
        cache.mkdir()
        (cache / "fixture.pyc").touch()
        original = provision.shutil.rmtree
        def observe(path):
            with self.lock_factory() as acquired:
                self.assertFalse(acquired)
            original(path)
        with patch.object(provision.shutil, "rmtree", side_effect=observe):
            self.assertTrue(self.apply()["cache_removed"])
        self.assertFalse(cache.exists())

    def test_changed_runtime_before_preview_refuses(self):
        with patch.object(worker, "require_runtime", return_value="new"), patch.object(worker, "run_supervised") as launch:
            with self.assertRaisesRegex(ValueError, "changed before lock"):
                worker.run_installed_preview("security", "old")
            launch.assert_not_called()


if __name__ == "__main__":
    unittest.main(verbosity=2)
