"""Exercise the actual effective SSH policy assertions using synthetic outputs."""
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

import yaml

ROOT = Path(__file__).resolve().parents[1]
VALIDATE = ROOT / "roles/linux_management_ssh/tasks/validate.yml"
ANSIBLE = shutil.which("ansible-playbook")
GOOD = ["DenyUsers ansible-local", "AuthenticationMethods publickey", "PubkeyAuthentication yes",
        "PasswordAuthentication no", "KbdInteractiveAuthentication no",
        "GSSAPIAuthentication no", "HostbasedAuthentication no",
        "AuthorizedKeysFile none", "AuthorizedKeysCommand none",
        "TrustedUserCAKeys none"]
OPERATOR = "PasswordAuthentication yes\nAuthenticationMethods any"


@unittest.skipUnless(ANSIBLE, "ansible-playbook required for management SSH assertion fixtures")
class ManagementSSHTests(unittest.TestCase):
    def validate(self, lines=None, before=OPERATOR, after=OPERATOR,
                 count=1, failure=None, check=False):
        lines = GOOD if lines is None else lines
        variables = {
            "management_local_user": "ansible-local",
            "management_ssh_contexts": [{"label": "loopback"}],
            "management_ssh_effective": {"results": [
                {"rc": 0, "stdout_lines": lines}] * count},
            "management_ssh_operator_before": {"results": [{"rc": 0, "stdout": before}]},
            "management_ssh_operator_after": {"results": [{"rc": 0, "stdout": after}]},
        }
        play = [{"hosts": "localhost", "gather_facts": False, "vars": variables,
                 "tasks": [{"ansible.builtin.import_tasks": str(VALIDATE)}]}]
        with tempfile.TemporaryDirectory() as directory:
            fixture = Path(directory) / "fixture.yml"
            fixture.write_text(yaml.safe_dump(play), encoding="utf-8")
            args = [ANSIBLE, "-i", "localhost,", "-c", "local", str(fixture)]
            if check:
                args.append("--check")
            result = subprocess.run(args, cwd=directory,
                                    env=dict(os.environ, ANSIBLE_NOCOLOR="1", ANSIBLE_FORCE_COLOR="0"),
                                    capture_output=True, text=True, timeout=60)
        output = result.stdout + result.stderr
        if failure is None:
            self.assertEqual(result.returncode, 0, output)
            self.assertIn("PASS - local-only management policy", output)
        else:
            self.assertEqual(result.returncode, 2, output)
            self.assertIn(failure, output)
            self.assertNotIn("PASS - local-only management policy", output)

    def test_valid_and_case_insensitive(self):
        self.validate(check=True)

    def test_password_allowed_refused(self):
        self.validate(lines=[line.replace("PasswordAuthentication no", "PasswordAuthentication yes")
                             for line in GOOD], failure="Require denied management SSH access")

    def test_alternate_authorized_key_source_refused(self):
        self.validate(lines=[line.replace("AuthorizedKeysCommand none", "AuthorizedKeysCommand /some/helper")
                             for line in GOOD], failure="Require denied management SSH access")

    def test_missing_explicit_denial_refused(self):
        self.validate(lines=GOOD[1:], failure="Require denied management SSH access")

    def test_wrong_user_denial_refused(self):
        self.validate(lines=["DenyUsers ANSIBLE-LOCAL"] + GOOD[1:],
                      failure="Require denied management SSH access")

    def test_key_file_enabled_refused(self):
        self.validate(lines=[line.replace("AuthorizedKeysFile none", "AuthorizedKeysFile .ssh/authorized_keys")
                             for line in GOOD], failure="Require denied management SSH access")

    def test_operator_policy_change_refused(self):
        self.validate(after="PasswordAuthentication no",
                      failure="Require unchanged bootstrap operator effective SSH policy")

    def test_missing_context_refused(self):
        self.validate(count=0, failure="Require unchanged bootstrap operator effective SSH policy")


if __name__ == "__main__":
    unittest.main()
