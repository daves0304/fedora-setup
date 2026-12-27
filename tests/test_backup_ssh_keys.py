"""Controller SSH backup fixtures; all key contents are synthetic."""
import contextlib
import importlib.util
import io
import os
from pathlib import Path
import stat
import tarfile
import tempfile
import unittest
from unittest.mock import patch

SCRIPT = Path(__file__).resolve().parents[1] / "scripts/backup_ssh_keys.py"
spec = importlib.util.spec_from_file_location("backup_ssh_keys", SCRIPT)
backup = importlib.util.module_from_spec(spec)
spec.loader.exec_module(backup)
PRIVATE = b"-----BEGIN OPENSSH PRIVATE KEY-----\nsynthetic-fixture\n"
PUBLIC = b"ssh-ed25519 Zml4dHVyZQ== synthetic-fixture\n"
HAS_ANSIBLE = importlib.util.find_spec("ansible") is not None


class BackupTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.ssh = Path(self.temp.name)
        self.ssh.chmod(0o700)
        for name in ("dave", "management"):
            (self.ssh / name).write_bytes(PRIVATE)
            (self.ssh / name).chmod(0o600)
            (self.ssh / (name + ".pub")).write_bytes(PUBLIC)
            (self.ssh / (name + ".pub")).chmod(0o644)

    def selected(self):
        return backup.collect_keys(self.ssh, ["dave", "management"])

    def test_exact_selected_pairs(self):
        (self.ssh / "unselected").write_bytes(PRIVATE)
        self.assertEqual(set(self.selected()), {"dave", "dave.pub", "management", "management.pub"})

    def test_reject_duplicate_and_traversal(self):
        with self.assertRaises(ValueError):
            backup.collect_keys(self.ssh, ["dave", "dave"])
        with self.assertRaises(ValueError):
            backup.collect_keys(self.ssh, ["dave", "../management"])

    def test_reject_missing_public_key(self):
        (self.ssh / "dave.pub").unlink()
        with self.assertRaises(FileNotFoundError):
            self.selected()

    def test_reject_unsafe_private_mode(self):
        (self.ssh / "dave").chmod(0o644)
        with self.assertRaises(ValueError):
            self.selected()

    def test_reject_symlink(self):
        (self.ssh / "dave").unlink()
        (self.ssh / "dave").symlink_to("management")
        with self.assertRaises(OSError):
            self.selected()

    def test_prompt_repeats_until_matching(self):
        responses = iter(["", "one", "two", "correct passphrase", "correct passphrase"])
        with contextlib.redirect_stderr(io.StringIO()) as errors:
            result = backup.ask_password(True, prompt=lambda _: next(responses))
        self.assertEqual(result, b"correct passphrase")
        self.assertIn("do not match", errors.getvalue())
        self.assertNotIn("correct passphrase", errors.getvalue())

    def test_archive_round_trip_and_modes(self):
        files = self.selected()
        plaintext = backup.archive_keys(files)
        self.assertEqual(backup.inspect_archive(plaintext), files)
        with tarfile.open(fileobj=io.BytesIO(plaintext), mode="r:") as archive:
            self.assertEqual(archive.getmember("dave").mode, 0o600)
            self.assertEqual(archive.getmember("dave.pub").mode, 0o644)

    def test_unsafe_archive_member_rejected(self):
        buffer = io.BytesIO()
        with tarfile.open(fileobj=buffer, mode="w") as archive:
            item = tarfile.TarInfo("../outside")
            item.size = len(PRIVATE)
            item.mode = 0o600
            archive.addfile(item, io.BytesIO(PRIVATE))
        with self.assertRaises(ValueError):
            backup.inspect_archive(buffer.getvalue())

    def test_publish_private_no_overwrite(self):
        path = backup.publish(self.ssh, "sample.tar.vault", b"$ANSIBLE_VAULT;fixture")
        self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)
        with self.assertRaises(FileExistsError):
            backup.publish(self.ssh, path.name, b"other")
        self.assertEqual(path.read_bytes(), b"$ANSIBLE_VAULT;fixture")
        self.assertFalse(list(self.ssh.glob(".pending-vault-*")))

    def test_mac_command_only_encrypted_file(self):
        source = self.ssh / "sample.tar.vault"
        command = backup.mac_command("dave", "192.168.0.20", source)
        self.assertIn("scp dave@192.168.0.20:", command)
        self.assertIn("sample.tar.vault", command)
        self.assertIn("chmod 600", command)
        self.assertIn("shasum -a 256", command)
        with self.assertRaises(ValueError):
            backup.mac_command("dave", "bad;command", source)

    @unittest.skipUnless(HAS_ANSIBLE, "ansible-core required for actual Vault crypto fixture")
    def test_real_vault_round_trip_wrong_password_and_tampering(self):
        plaintext = backup.archive_keys(self.selected())
        password = b"synthetic strong test passphrase"
        ciphertext = backup.encrypt_backup(plaintext, password)
        self.assertTrue(ciphertext.startswith(b"$ANSIBLE_VAULT;"))
        self.assertNotIn(PRIVATE, ciphertext)
        self.assertEqual(backup.decrypt_backup(ciphertext, password), plaintext)
        with self.assertRaises(ValueError):
            backup.decrypt_backup(ciphertext, b"wrong password")
        tampered = bytearray(ciphertext)
        offset = len(ciphertext) // 2
        while tampered[offset] == 10:
            offset += 1
        tampered[offset] = ord("1") if tampered[offset] != ord("1") else ord("2")
        with self.assertRaises(ValueError):
            backup.decrypt_backup(bytes(tampered), password)


if __name__ == "__main__":
    unittest.main()
