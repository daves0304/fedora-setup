"""Structural regression checks for inventory-owned package routing."""
from pathlib import Path
import unittest
import yaml

ROOT = Path(__file__).resolve().parents[1]


def read(path):
    return yaml.safe_load((ROOT / path).read_text())


class WorkstationPackageProfileTests(unittest.TestCase):
    def test_intent_split_preserves_desired_features_with_exact_rpm_names(self):
        common = read("inventory/group_vars/fedora.yml")["fedora_base_packages"]
        workstation = read("inventory/group_vars/fedora_workstation.yml")
        desktop = workstation["fedora_workstation_desktop_packages"]
        access = workstation["fedora_workstation_accessibility_packages"]
        self.assertEqual(set(common), {"openssh-server", "firewalld", "git", "vim-enhanced"})
        self.assertEqual(set(desktop), {"ptyxis"})
        self.assertEqual(set(access), {"orca", "speech-dispatcher"})
        self.assertEqual(len(set(common + desktop + access)), len(common + desktop + access))

    def test_profile_and_generic_entrypoints_share_explicit_paths(self):
        for mode, task in (("preview", "preview.yml"), ("apply", "main.yml")):
            base = read("roles/base/tasks/" + task)
            generic = read("package-request-" + mode + ".yml")[0]["tasks"][0]
            expected = "request_" + mode + "_entry.yml"
            self.assertEqual(base[1]["ansible.builtin.include_role"]["tasks_from"], expected)
            self.assertEqual(generic["ansible.builtin.import_role"]["tasks_from"], expected)
            entry = read("roles/fedora_package_trust/tasks/" + expected)
            self.assertEqual(entry[0]["ansible.builtin.import_tasks"], "request_preflight.yml")
            self.assertEqual(entry[1]["ansible.builtin.include_tasks"], "request_" + mode + ".yml")
            self.assertEqual(entry[1]["when"], "not ansible_check_mode")

    def test_site_requires_base_before_configuration(self):
        site = read("site.yml")[0]
        self.assertEqual(site["roles"][0]["role"], "base")
        self.assertIn("always", site["roles"][0]["tags"])
        self.assertEqual(read("workstation-packages.yml")[0]["vars"]["workstation_package_action"], "preview")


if __name__ == "__main__":
    unittest.main()
