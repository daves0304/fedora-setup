"""Experimental speech intent is opt-in and uses only the trusted provider."""
import unittest
from pathlib import Path
import yaml

ROOT = Path(__file__).resolve().parents[1]


def read(path):
    return yaml.safe_load((ROOT / path).read_text())


class SpeechProfileTests(unittest.TestCase):
    def test_candidate_separate_from_normal_profile(self):
        profile = read("inventory/group_vars/fedora_workstation.yml")
        self.assertEqual(profile["fedora_workstation_piper_candidate_packages"], ["python3-piper-tts"])
        self.assertNotIn("python3-piper-tts", profile["fedora_workstation_accessibility_packages"])
        self.assertNotIn("fedora_accessibility_speech", [r["role"] for r in read("site.yml")[0]["roles"]])

    def test_opt_in_and_shared_provider(self):
        play = read("accessibility-speech.yml")[0]
        self.assertEqual(play["hosts"], "fedora_workstation")
        self.assertEqual(play["vars"]["accessibility_speech_action"], "preview")
        tasks = read("roles/fedora_accessibility_speech/tasks/main.yml")
        includes = [task for task in tasks if "ansible.builtin.include_role" in task]
        self.assertEqual(len(includes), 2)
        for task, mode in zip(includes, ("preview", "apply")):
            self.assertEqual(task["ansible.builtin.include_role"],
                             {"name": "fedora_package_trust", "tasks_from": "request_" + mode + "_entry.yml"})
            self.assertEqual(task["when"], "accessibility_speech_action == '" + mode + "'")


if __name__ == "__main__":
    unittest.main()
