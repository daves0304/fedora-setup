"""Portable tests for the isolated native module witness experiment."""
import hashlib
import importlib.util
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
import xml.etree.ElementTree as ET

SPEC = importlib.util.spec_from_file_location(
    "probe_module_witness", Path(__file__).with_name("probe_module_witness.py"))
PROBE = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(PROBE)


class ModuleWitnessFixtureTests(unittest.TestCase):
    def test_local_metadata_digest_and_empty_primary(self):
        with tempfile.TemporaryDirectory() as directory:
            root = PROBE.make_repo(Path(directory))
            ns = {"r": "http://linux.duke.edu/metadata/repo"}
            tree = ET.parse(root / "repodata/repomd.xml")
            self.assertEqual({entry.attrib["type"] for entry in tree.findall("r:data", ns)},
                             {"primary", "modules"})
            for entry in tree.findall("r:data", ns):
                data = (root / entry.find("r:location", ns).attrib["href"]).read_bytes()
                self.assertEqual(hashlib.sha256(data).hexdigest(), entry.find("r:checksum", ns).text)
                self.assertEqual(len(data), int(entry.find("r:size", ns).text))
            self.assertEqual(ET.parse(root / "repodata/primary.xml").getroot().attrib["packages"], "0")
            modules = (root / "repodata/modules.yaml").read_text()
            self.assertIn("proof-child: [stable]", modules)

    def test_module_request_supplies_explicit_goal_settings(self):
        settings = object()
        calls = []

        def add_module_enable(spec, supplied_settings):
            calls.append((spec, supplied_settings))

        api = SimpleNamespace(GoalJobSettings=lambda: settings)
        goal = SimpleNamespace(add_module_enable=add_module_enable)
        PROBE.request_fixture_module(api, goal)
        self.assertEqual(calls, [("proof-parent:stable", settings)])

    def test_native_empty_predicate_strict_and_action_checks(self):
        api = SimpleNamespace(GoalProblem_NO_PROBLEM=0)

        def tx(empty=True, count=0, groups=(), envs=(), problems=0):
            return SimpleNamespace(empty=lambda: empty, get_problems=lambda: problems,
                                   get_transaction_packages_count=lambda: count,
                                   get_transaction_packages=lambda: [None] * count,
                                   get_transaction_groups=lambda: groups,
                                   get_transaction_environments=lambda: envs)

        self.assertIs(PROBE.check_transaction(tx(), api, True), True)
        self.assertIs(PROBE.check_transaction(tx(False), api, False), False)
        for bad in (tx(1), tx(False), tx(count=1), tx(groups=["group"]),
                    tx(envs=["environment"]), tx(problems=1)):
            with self.subTest(bad=bad), self.assertRaises(RuntimeError):
                PROBE.check_transaction(bad, api, True)


if __name__ == "__main__":
    unittest.main()
