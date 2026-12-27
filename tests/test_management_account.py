"""Exercise account input and NSS assertions with synthetic Ansible data."""
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

import yaml

ROOT = Path(__file__).resolve().parents[1]
TASKS = ROOT / "roles/linux_management_account/tasks"
ANSIBLE = shutil.which("ansible-playbook")
LOCAL = "ansible-local:x:1234:1234:Management:/home/ansible-local:/bin/sh"
PUBLIC = "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIExampleFixture synthetic"


@unittest.skipUnless(ANSIBLE, "ansible-playbook required for management account assertion fixtures")
class ManagementAccountTests(unittest.TestCase):
    def validate(self, task, variables, failure=None):
        play = [{"hosts": "localhost", "gather_facts": False, "vars": variables,
                 "tasks": [{"ansible.builtin.import_tasks": str(TASKS / task)}]}]
        with tempfile.TemporaryDirectory() as directory:
            fixture = Path(directory) / "fixture.yml"
            fixture.write_text(yaml.safe_dump(play), encoding="utf-8")
            result = subprocess.run([ANSIBLE, "-i", "localhost,", "-c", "local",
                                     str(fixture), "--check"], cwd=directory,
                                    env=dict(os.environ, ANSIBLE_NOCOLOR="1", ANSIBLE_FORCE_COLOR="0"),
                                    capture_output=True, text=True, timeout=60)
        output = result.stdout + result.stderr
        if failure is None:
            self.assertEqual(result.returncode, 0, output)
        else:
            self.assertEqual(result.returncode, 2, output)
            self.assertIn(failure, output)

    def identity(self, local, nss, failure=None):
        def result(value):
            return {"rc": 0 if value else 2, "stdout": value, "stdout_lines": value.splitlines()}
        self.validate("validate_identity.yml",
                      {"management_local_user": "ansible-local",
                       "management_account_local": result(local),
                       "management_account_nss": result(nss)}, failure)

    def test_absent_identity(self):
        self.identity("", "")

    def test_matching_local_identity_resolved(self):
        self.identity(LOCAL, LOCAL)

    def test_directory_collision(self):
        self.identity("", LOCAL, "Refuse identity provider collision")

    def test_mismatched_nss_identity(self):
        self.identity(LOCAL, LOCAL.replace("1234", "2222"), "Refuse identity provider collision")

    def test_uid_zero_refused(self):
        root = LOCAL.replace("1234", "0")
        self.identity(root, root, "Require a non-root local identity")

    def test_plain_public_key_format(self):
        self.validate("validate_key.yml", {"management_public_key": PUBLIC})

    def test_private_material_refused(self):
        self.validate("validate_key.yml", {"management_public_key": "-----BEGIN OPENSSH PRIVATE KEY-----"},
                      "Validate selected public key format")

    def test_multiple_key_lines_refused(self):
        self.validate("validate_key.yml", {"management_public_key": PUBLIC + "\n" + PUBLIC},
                      "Validate selected public key format")


if __name__ == "__main__":
    unittest.main()
