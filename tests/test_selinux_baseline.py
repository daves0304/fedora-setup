"""Exercise the actual Ansible SELinux validation tasks with synthetic status."""
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

import yaml

ROOT = Path(__file__).resolve().parents[1]
VALIDATE = ROOT / "roles/linux_selinux/tasks/validate.yml"
ANSIBLE = shutil.which("ansible-playbook")
GOOD = """SELinux status:                 enabled
SELinuxfs mount:                /sys/fs/selinux
SELinux root directory:         /etc/selinux
Loaded policy name:             targeted
Current mode:                   enforcing
Mode from config file:          enforcing
"""


@unittest.skipUnless(ANSIBLE, "ansible-playbook required for SELinux assertion fixtures")
class SELinuxBaselineTests(unittest.TestCase):
    def run_validation(self, stdout=GOOD, rc=0, mode="enforcing",
                       policy="targeted", failure=None, check=False):
        variables = {"selinux_required_mode": mode,
                     "linux_selinux_status": {"rc": rc, "stdout": stdout}}
        if policy is not None:
            variables["selinux_required_policy"] = policy
        play = [{"name": "Test read-only SELinux assertions",
                 "hosts": "localhost", "gather_facts": False,
                 "vars": variables,
                 "tasks": [{"ansible.builtin.import_tasks": str(VALIDATE)}]}]
        with tempfile.TemporaryDirectory() as directory:
            fixture = Path(directory) / "fixture.yml"
            fixture.write_text(yaml.safe_dump(play), encoding="utf-8")
            args = [ANSIBLE, "-i", "localhost,", "-c", "local", str(fixture)]
            if check:
                args.append("--check")
            environment = dict(os.environ, ANSIBLE_NOCOLOR="1", ANSIBLE_FORCE_COLOR="0")
            result = subprocess.run(args, cwd=directory, env=environment,
                                    capture_output=True, text=True, timeout=60)
        output = result.stdout + result.stderr
        if failure is None:
            self.assertEqual(result.returncode, 0, output)
            self.assertIn("PASS: SELinux enabled", output)
            self.assertIn("changed=0", output)
        else:
            self.assertEqual(result.returncode, 2, output)
            self.assertIn(failure, output)
            self.assertNotIn("PASS: SELinux enabled", output)

    def test_fedora_enforcing(self):
        self.run_validation()

    def test_check_mode_still_validates(self):
        self.run_validation(check=True)

    def test_other_linux_policy(self):
        self.run_validation(stdout=GOOD.replace("targeted", "mls"), policy=None)

    def test_disabled(self):
        self.run_validation(stdout="SELinux status: disabled\n",
                            failure="SELinux baseline mismatch: SELinux status")

    def test_runtime_permissive(self):
        self.run_validation(stdout=GOOD.replace("Current mode:                   enforcing",
                                                "Current mode:                   permissive"),
                            failure="SELinux baseline mismatch: Current mode", check=True)

    def test_persistent_permissive(self):
        self.run_validation(stdout=GOOD.replace("Mode from config file:          enforcing",
                                                "Mode from config file:          permissive"),
                            failure="SELinux baseline mismatch: Mode from config file")

    def test_wrong_fedora_policy(self):
        self.run_validation(stdout=GOOD.replace("targeted", "mls"),
                            failure="SELinux loaded policy mismatch")

    def test_missing_policy(self):
        self.run_validation(stdout=GOOD.replace("Loaded policy name:             targeted\n", ""),
                            failure="SELinux loaded policy is missing")

    def test_duplicate_mode(self):
        self.run_validation(stdout=GOOD + "Current mode: enforcing\n",
                            failure="SELinux baseline mismatch: Current mode")

    def test_unavailable_command(self):
        self.run_validation(stdout="", rc=2, failure="SELinux status unavailable")

    def test_permissive_inventory_refused(self):
        self.run_validation(mode="permissive", failure="SELinux inventory must require enforcing")


if __name__ == "__main__":
    unittest.main()
