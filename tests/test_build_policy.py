"""Portable policy regression fixtures; no package operations are executed."""
import importlib.util
import json
from pathlib import Path
import unittest

import yaml


ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location("build_policy", ROOT / "scripts/check_build_policy.py")
CHECK = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(CHECK)
POLICY = json.loads((ROOT / "policy/package_operations.json").read_text())


class PackagePolicyTests(unittest.TestCase):
    def check(self, source, path="roles/feature/tasks/main.yml"):
        return CHECK.inspect_yaml(path, source, POLICY)

    def test_fully_qualified_and_short_modules(self):
        for module in ("ansible.builtin.dnf", "dnf", "ansible.legacy.yum",
                       "ansible.builtin.package", "ansible.builtin.dnf5",
                       "ansible.builtin.rpm_key", "ansible.builtin.yum_repository"):
            with self.subTest(module=module):
                self.assertEqual(len(self.check(f"- {module}: {{name: hello}}")), 1)

    def test_action_forms(self):
        for task in ("action: ansible.builtin.dnf name=hello",
                     "local_action: {module: dnf, name: hello}",
                     "action: {module: ansible.builtin.command, argv: [yum, install, hello]}"):
            with self.subTest(task=task):
                self.assertEqual(len(self.check("- " + task)), 1)

    def test_native_command_forms(self):
        for task in ("command: /usr/bin/dnf install hello",
                     "ansible.builtin.command: {argv: ['/usr/bin/rpm', '-i', 'hello.rpm']}",
                     "shell: sudo yum install hello",
                     "raw: /usr/bin/rpmkeys --import foo",
                     "ansible.builtin.command: {argv: ['python3', '-c', \"subprocess.run(['dnf','install'])\"]}"):
            with self.subTest(task=task):
                self.assertEqual(len(self.check("- " + task)), 1)

    def test_separate_task_args(self):
        self.assertEqual(len(self.check("- command:\n  args:\n    argv: [dnf, install, hello]")), 1)
        self.assertEqual(len(self.check("- action: command\n  args: {argv: [rpm, -i, hello.rpm]}")), 1)

    def test_nested_block_and_alias(self):
        source = "- block:\n  - &action\n    dnf: {name: hello}\n  rescue:\n  - *action\n"
        self.assertTrue(self.check(source))

    def test_approved_role_only(self):
        task = "- ansible.builtin.dnf: {name: hello}"
        self.assertFalse(self.check(task, "roles/fedora_package_trust/tasks/main.yml"))
        self.assertTrue(self.check(task, "roles/fedora_package_trust_extra/tasks/main.yml"))
        self.assertTrue(self.check(task, "roles/feature/files/embedded.yml"))

    def test_read_only_unrelated_and_message(self):
        source = "- ansible.builtin.package_facts: {}\n- command: journalctl -u dnf5-offline-transaction.service\n- debug: {msg: 'dnf install hello'}\n"
        self.assertFalse(self.check(source))

    def test_exact_provider_abi_version_data_exception(self):
        valid = 'fedora_provider_reviewed_versions: {"45": {dnf: ["5.4.10.0"]}}'
        path = "inventory/group_vars/fedora.yml"
        self.assertFalse(self.check(valid, path))
        self.assertTrue(self.check(valid, "roles/example/tasks/main.yml"))
        self.assertTrue(self.check('fedora_provider_reviewed_versions: {"45": {dnf: {name: hello}}}', path))
        self.assertTrue(self.check('fedora_provider_reviewed_versions: {"45": {dnf: ["install hello"]}}', path))
        self.assertTrue(self.check('elsewhere: {dnf: ["5.4.10.0"]}', path))

    def test_invalid_yaml_is_not_a_pass(self):
        with self.assertRaises(yaml.YAMLError):
            self.check("- dnf: [")

    def test_recursive_alias_is_not_a_pass(self):
        with self.assertRaises(ValueError):
            self.check("- &a [*a]")


if __name__ == "__main__":
    unittest.main()
