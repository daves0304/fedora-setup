"""Plan qualification tests using synthetic transactions and a real temporary flock."""
import base64
import fcntl
import hashlib
import importlib.util
from pathlib import Path
import os
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location(
    "dependency_plan", ROOT / "roles/fedora_package_trust/files/dependency_plan.py")
PLAN = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(PLAN)
FP = "a" * 40
DIGEST = "b" * 64


def payload():
    data = b"key fixture"
    fixture = {"fingerprints": [FP], "key_data": base64.b64encode(data).decode(),
               "sha256": hashlib.sha256(data).hexdigest()}
    return {"snapshots": {"fedora": fixture, "updates": fixture, "google-chrome": fixture},
            "sources": {"fedora": "file:///key", "updates": "file:///key"},
            "allowed_fingerprints": [FP], "release_fingerprints": [FP],
            "release": "45", "architecture": "x86_64"}


def binding():
    return {"fedora": {"source": "file:///key", "uri": "file:///snapshot",
                       "key_sha256": DIGEST, "fingerprints": [FP]}}


def item(name="hello", repo="fedora", action=1, check=True, algorithm="sha256", digest=DIGEST,
         installed=False, nevra=None, size=123):
    checksum = SimpleNamespace(get_type_str=lambda: algorithm, get_checksum=lambda: digest)
    pkg = SimpleNamespace(get_name=lambda: name,
                          get_full_nevra=lambda: nevra or name + "-0:1.2-3.fc45.x86_64",
                          get_repo_id=lambda: repo, is_pkg_gpgcheck_enabled=lambda: check,
                          is_installed=lambda: installed, get_checksum=lambda: checksum,
                          get_download_size=lambda: size)
    return SimpleNamespace(get_package=lambda: pkg, get_action=lambda: action)


def transaction(items, problems=0, count=None, groups=()):
    return SimpleNamespace(get_problems=lambda: problems, get_transaction_groups=lambda: groups,
                           get_transaction_environments=lambda: [], get_transaction_modules=lambda: [],
                           get_transaction_packages=lambda: items,
                           get_transaction_packages_count=lambda: len(items) if count is None else count)


class FakeDownloadCallbacks:
    TransferStatus_SUCCESSFUL = 0
    TransferStatus_ALREADYEXISTS = 1
    TransferStatus_ERROR = 2


class PlanTests(unittest.TestCase):
    def test_request_schema_literal_names_and_modes(self):
        good = {"schema": 1, "operation": "ensure_present", "packages": ["tree", "hello"]}
        self.assertEqual(PLAN.validate_request(good), ["hello", "tree"])
        for bad in (None, dict(good, schema=True), dict(good, schema=2),
                    dict(good, operation="remove"), dict(good, mode="apply"),
                    dict(good, repositories=["fedora"]), dict(good, packages="tree"),
                    dict(good, packages=[]), dict(good, packages=["tree"] * 2),
                    dict(good, packages=["@group"]), dict(good, packages=["foo*"]),
                    dict(good, packages=["https://example.test/x.rpm"]),
                    dict(good, packages=["/tmp/x"]), dict(good, packages=["x.RPM"]),
                    dict(good, packages=["-y"]), dict(good, packages=["gpg-pubkey"]),
                    dict(good, packages=["foo:1"]), dict(good, packages=[123]),
                    dict(good, packages=["foo bar"]), dict(good, packages=["a" * 129])):
            with self.subTest(bad=bad), self.assertRaises(PLAN.PlanError):
                PLAN.validate_request(bad)
        with patch.object(PLAN.os, "open") as op:
            self.assertFalse(PLAN.probe(dict(payload(), request=good), preview=True)["verified"])
            self.assertFalse(PLAN.probe(dict(payload(), request=good), preview=True,
                                        acquire=True, test=True, apply=True)["verified"])
            self.assertFalse(PLAN.probe(dict(payload(), request=good), preview=True,
                                        acquire=True, test=True, negative=True)["verified"])
            op.assert_not_called()

    def test_request_installed_exact_name_and_architecture(self):
        installed = ["hello-0:1-2.fc45.x86_64", "tree-extra-0:1-2.fc45.noarch",
                     "info-0:2-1.fc45.noarch"]
        self.assertEqual(PLAN.requested_state(["hello", "info", "tree"], installed, "x86_64"),
                         (["hello", "info"], ["tree"]))
        with self.assertRaises(PLAN.PlanError):
            PLAN.requested_state(["hello"], ["hello-0:1-2.fc45.i686"], "x86_64")

    def test_request_plan_requires_each_literal_root_and_correct_arch(self):
        roots = ["tree", "jq"]
        tx = transaction([item(name="tree"), item(name="jq"), item(name="dep")])
        result = PLAN.records(tx, 1, 0, binding(), requested=roots, architecture="x86_64")
        self.assertEqual([r["name"] for r in result], ["dep", "jq", "tree"])
        for bad in (transaction([item(name="tree"), item(name="jq-provider")]),
                    transaction([item(name="tree"), item(name="jq", nevra="jq-0:1-1.fc45.i686")]),
                    transaction([item(name="tree"), item(name="jq"), item(name="gpg-pubkey")]),
                    transaction([item(name="tree"), item(name="jq", action=2)])):
            with self.assertRaises(PLAN.PlanError):
                PLAN.records(bad, 1, 0, binding(), requested=roots, architecture="x86_64")

    def test_generic_preview_noop_and_mixed_missing_roots(self):
        before = (["hello-0:1-1.fc45.x86_64", "info-0:1-1.fc45.noarch"], ["key"], [FP])
        with tempfile.TemporaryDirectory() as directory:
            lock = str(Path(directory) / "shared.lock")
            real_fstat = os.fstat
            def root_stat(fd):
                info = list(real_fstat(fd))
                info[4] = 0
                return os.stat_result(info)
            for names, missing, apply_mode in ((["hello", "info"], [], False), (["hello", "info"], [], True),
                                               (["hello", "tree", "jq"], ["jq", "tree"], False)):
                def solve(p, b, report, **kwargs):
                    self.assertEqual(kwargs["requested"], missing)
                    with open(lock, "r+") as h:
                        with self.assertRaises(BlockingIOError):
                            fcntl.flock(h, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    if not missing:
                        self.assertNotIn("artifact_context", kwargs)
                        return []
                    report["artifacts_verified"] = True
                    return PLAN.records(transaction([item(name=n) for n in missing]), 1, 0,
                                        binding(), requested=missing)
                def test(p, root, staged, b, fd, report, **opts):
                    self.assertEqual(opts, {"apply": False, "requested": missing, "request_mode": "preview"})
                    report.update(local_test_verified=True, native_transaction_test_called=True)
                request = {"schema": 1, "operation": "ensure_present", "packages": names}
                with patch.object(PLAN, "LOCK", lock), patch.object(PLAN.os, "geteuid", return_value=0), \
                     patch.object(PLAN.os, "fstat", side_effect=root_stat), \
                     patch.object(PLAN, "snapshot", return_value=before), \
                     patch.object(PLAN, "resolve", side_effect=solve), \
                     patch.object(PLAN, "qualify_local_transaction", side_effect=test) as local:
                    report = PLAN.probe(dict(payload(), request=request), acquire=True, test=True,
                                        preview=not apply_mode, request_apply=apply_mode)
                    self.assertTrue(report["verified"], report)
                    self.assertEqual(report["missing"], missing)
                    self.assertIs(report["no_op"], not missing)
                    self.assertFalse(report["native_apply_called"])
                    self.assertTrue(report["installed_state_unchanged"])
                    self.assertEqual(report["authorization"], "closed")
                    self.assertEqual(local.call_count, int(bool(missing)))
                    if not missing:
                        self.assertFalse(report["artifacts_verified"])
                        self.assertFalse(report["native_transaction_test_called"])
                        self.assertEqual(report["plan"], [])
                        self.assertFalse(report["approval_required"])
                        self.assertTrue(report["installed_keys_unchanged"])
                        self.assertTrue(report["installed_state_matches_plan"])

    def test_request_approval_binds_normalized_intent_bytes_reasons_and_state(self):
        from copy import deepcopy
        before = (["hello-0:1-1.fc45.x86_64"], ["key"], [FP])
        request = {"schema": 1, "operation": "ensure_present", "packages": ["tree", "hello"]}
        data = dict(payload(), request=request)
        records = PLAN.records(transaction([item(name="tree")]), 1, 0, binding(), requested=["tree"])
        staged = [(records[0], Path("/private/tree.rpm"), 7)]
        local_plan = [{"nevra": records[0]["nevra"], "sha256": DIGEST, "reason": 7,
                       "reason_matches": True, "exact_local_file": True, "action": "install"}]
        result = {"request": dict(request, packages=["hello", "tree"]), "already_present": ["hello"],
                  "missing": ["tree"], "plan": records, "local_test_plan": local_plan,
                  "local_test_verified": True, "artifacts_verified": True}
        digest = PLAN.request_approval_digest(data, staged, before, result)
        PLAN.require_request_approval(dict(data, approved_request_sha256=digest), staged, before, result)
        for field, changed in (("sha256", "c" * 64), ("reason", 8)):
            altered = deepcopy(result)
            altered["local_test_plan"][0][field] = changed
            with self.assertRaises(PLAN.PlanError):
                PLAN.require_request_approval(dict(data, approved_request_sha256=digest),
                                              staged, before, altered)
        for changed in ((before[0] + ["extra-0:1-1.fc45.noarch"], before[1], before[2]),
                        (before[0], ["different key listing"], before[2])):
            with self.assertRaises(PLAN.PlanError):
                PLAN.require_request_approval(dict(data, approved_request_sha256=digest),
                                              staged, changed, result)
        with self.assertRaises(PLAN.PlanError):
            PLAN.require_request_approval(data, staged, before, result)

    def test_general_apply_rejects_preview_wrong_digest_and_failed_poststate(self):
        before = ([], ["key"], [FP])
        request = {"schema": 1, "operation": "ensure_present", "packages": ["tree"]}
        data = dict(payload(), request=request)
        records = PLAN.records(transaction([item(name="tree")]), 1, 0, binding(), requested=["tree"])
        staged = [(records[0], Path("/private/tree.rpm"), 7)]
        expected = PLAN.expected_apply_snapshot(before, staged)
        local_plan = [{"nevra": records[0]["nevra"], "sha256": DIGEST, "reason": 7,
                       "reason_matches": True, "exact_local_file": True, "action": "install"}]
        for case in ("valid", "preview", "wrong_digest", "poststate", "receipt_failed"):
            with self.subTest(case=case):
                result = {"request": request, "request_mode": "preview" if case == "preview" else "apply",
                          "already_present": [], "missing": ["tree"], "plan": records,
                          "local_test_plan": local_plan, "local_test_verified": True,
                          "native_transaction_test_success": True, "artifacts_verified": True,
                          "module_witness_build_reviewed": True}
                approval = PLAN.request_approval_digest(data, staged, before, result)
                input_data = dict(data, approved_request_sha256="0" * 64 if case == "wrong_digest" else approval)
                conf = SimpleNamespace(tsflags=["test"], pkg_gpgcheck=True, localpkg_gpgcheck=True,
                                       installroot="/")
                local = Mock()
                local.run.return_value = 0
                local.get_transaction_problems.return_value = []
                local.get_gpg_signature_problems.return_value = []
                after = before if case == "poststate" else expected
                with tempfile.TemporaryDirectory() as temp, \
                     patch.object(PLAN, "open_receipt_directory", side_effect=lambda **kw: os.open(temp, os.O_RDONLY)), \
                     patch.object(PLAN, "begin_request_receipt", side_effect=(
                         PLAN.PlanError("receipt failed") if case == "receipt_failed" else lambda *a: ("id", "hash"))) as started, \
                     patch.object(PLAN, "finish_request_receipt") as finished, \
                     patch.object(PLAN, "snapshot", side_effect=[before, after, after]), \
                     patch.object(PLAN, "validate_local_test_plan"), \
                     patch.object(PLAN, "current_available", return_value=[]), \
                     patch.object(PLAN, "require_live_artifacts"):
                    args = (input_data, Mock(), local, conf, {}, SimpleNamespace(
                            Transaction=SimpleNamespace(TransactionRunResult_SUCCESS=0)),
                            Mock(), Mock(), staged, before, 3, result)
                    if case == "valid":
                        PLAN.apply_tested_transaction(*args, scope="request")
                        self.assertTrue(result["request_apply_verified"])
                    else:
                        with self.assertRaises(PLAN.PlanError):
                            PLAN.apply_tested_transaction(*args, scope="request")
                        self.assertNotIn("request_apply_verified", result)
                    self.assertEqual(local.run.call_count, int(case in ("valid", "poststate")))
                    self.assertEqual(started.call_count, int(case in ("valid", "poststate", "receipt_failed")))
                    self.assertEqual(finished.call_count, int(case in ("valid", "poststate")))
                    if case in ("valid", "poststate"):
                        self.assertEqual(finished.call_args.args[2], "verified" if case == "valid" else "not_verified")
                    self.assertEqual(conf.tsflags, ["test"])

    def test_reconciliation_exact_state_and_unattributed_packages(self):
        current = (["base-0:1-1.noarch", "tree-0:1-1.x86_64"], ["key"], [FP])
        receipt = {"id": "a", "installed_nevras": [current[0][1]],
                   "pre_state_sha256": "0" * 64, "post_state_sha256": PLAN.plan_digest(current)}
        clean = PLAN.reconcile_receipt_snapshot([receipt], current)
        self.assertEqual(clean["matching_receipt_ids"], ["a"])
        self.assertEqual(clean["recorded_present"], [current[0][1]])
        self.assertEqual(clean["unattributed_identity_count"], 1)
        self.assertEqual(clean["warnings"], [])
        self.assertFalse(clean["baseline_adopted"])
        self.assertFalse(clean["manual_installation_attributed"])
        changed = PLAN.reconcile_receipt_snapshot([receipt], (current[0] + ["new"], current[1], current[2]))
        self.assertEqual(changed["matching_receipt_ids"], [])
        self.assertEqual(changed["unattributed_identity_count"], 2)
        self.assertEqual(len(changed["warnings"]), 1)
        removed = PLAN.reconcile_receipt_snapshot([receipt], (current[0][:1], current[1], current[2]))
        self.assertEqual(removed["recorded_absent"], [current[0][1]])
        self.assertEqual(len(removed["warnings"]), 2)
        self.assertTrue(PLAN.reconcile_receipt_snapshot([], current)["warnings"])

    def test_reconciliation_detects_disconnected_receipt_history(self):
        current = (["base", "tree", "hello"], ["key"], [FP])
        first = {"id": "a", "installed_nevras": ["tree"], "pre_state_sha256": "0" * 64,
                 "post_state_sha256": "1" * 64}
        second = {"id": "b", "installed_nevras": ["hello"], "pre_state_sha256": "2" * 64,
                  "post_state_sha256": PLAN.plan_digest(current)}
        result = PLAN.reconcile_receipt_snapshot([first, second], current)
        self.assertEqual(result["receipt_history_root_ids"], ["a", "b"])
        self.assertEqual(result["matching_receipt_ids"], ["b"])
        self.assertEqual(len(result["warnings"]), 1)
        second["pre_state_sha256"] = first["post_state_sha256"]
        self.assertEqual(PLAN.reconcile_receipt_snapshot([first, second], current)["warnings"], [])

    def test_receipt_storage_safe_durable_pair_and_no_overwrite(self):
        before = ([], ["key"], [FP])
        request = {"schema": 1, "operation": "ensure_present", "packages": ["tree"]}
        records = PLAN.records(transaction([item(name="tree")]), 1, 0, binding(), requested=["tree"])
        staged = [(records[0], Path("/private/tree.rpm"), 7)]
        data = dict(payload(), request=request)
        result = {"request": request, "request_mode": "apply", "already_present": [],
                  "missing": ["tree"], "plan": records, "local_test_verified": True,
                  "artifacts_verified": True, "local_test_plan": [
                    {"nevra": records[0]["nevra"], "sha256": DIGEST, "reason": 7,
                     "reason_matches": True, "exact_local_file": True, "action": "install"}]}
        result["approval_sha256"] = PLAN.request_approval_digest(data, staged, before, result)
        expected = PLAN.expected_apply_snapshot(before, staged)
        with tempfile.TemporaryDirectory() as directory:
            real_fstat = os.fstat
            def root_stat(fd):
                info = list(real_fstat(fd))
                info[4] = info[5] = 0
                return os.stat_result(info)
            with patch.object(PLAN, "RECEIPT_ANCHOR", directory), \
                 patch.object(PLAN.os, "fstat", side_effect=root_stat):
                self.assertIsNone(PLAN.open_receipt_directory())
                self.assertEqual(list(Path(directory).iterdir()), [])
                fd = PLAN.open_receipt_directory(create=True)
                try:
                    receipt = PLAN.begin_request_receipt(fd, data, staged, before, result)
                    self.assertTrue(result["receipt_started"])
                    ident, start_hash = receipt
                    self.assertEqual(PLAN.receipt_inventory(fd)["unfinished"], [ident])
                    with self.assertRaises(PLAN.PlanError):
                        PLAN.begin_request_receipt(fd, data, staged, before, result)
                    result.update(native_apply_called=True, native_apply_success=True, native_apply_result=0,
                                  native_apply_transaction_problem_count=0, native_apply_signature_problem_count=0,
                                  installed_state_matches_plan=True, installed_keys_unchanged=True)
                    PLAN.finish_request_receipt(fd, receipt, "verified", expected, result)
                    self.assertTrue(result["receipt_completed"])
                    report = PLAN.receipt_inventory(fd)
                    self.assertEqual(report["invalid_count"], 0)
                    self.assertEqual(report["completed"][0]["installed_nevras"], [records[0]["nevra"]])
                    detailed = PLAN.receipt_inventory(fd, include_state_digests=True)
                    self.assertEqual(detailed["completed"][0]["post_state_sha256"], PLAN.plan_digest(expected))
                    self.assertEqual(detailed["completed"][0]["pre_state_sha256"], PLAN.plan_digest(before))
                    self.assertEqual(report["unfinished"], [])
                    with self.assertRaises(FileExistsError):
                        PLAN.finish_request_receipt(fd, receipt, "not_verified", before, result)
                    report = PLAN.receipt_inventory(fd)
                    self.assertEqual(len(report["completed"]), 1)
                    # Corrupt the protected finish link; classify rather than adopt.
                    path = Path(directory).joinpath(*PLAN.RECEIPT_COMPONENTS, ident + ".finished.json")
                    import json
                    value = json.loads(path.read_text())
                    value["started_sha256"] = "0" * 64
                    path.write_text(json.dumps(value))
                    self.assertEqual(PLAN.receipt_inventory(fd)["invalid_count"], 1)
                    with self.assertRaises(PLAN.PlanError):
                        PLAN.begin_request_receipt(fd, data, staged, before, result)
                finally:
                    os.close(fd)

    def test_receipt_directory_refuses_symlink_insecure_mode_and_failed_record(self):
        with tempfile.TemporaryDirectory() as directory:
            real_fstat = os.fstat
            def root_stat(fd):
                info = list(real_fstat(fd))
                info[4] = info[5] = 0
                return os.stat_result(info)
            with patch.object(PLAN, "RECEIPT_ANCHOR", directory), \
                 patch.object(PLAN.os, "fstat", side_effect=root_stat):
                child = Path(directory) / PLAN.RECEIPT_COMPONENTS[0]
                child.symlink_to(directory, target_is_directory=True)
                with self.assertRaises(OSError):
                    PLAN.open_receipt_directory(create=True)
                child.unlink()
                child.mkdir(mode=0o755)
                with self.assertRaises(PLAN.PlanError):
                    PLAN.open_receipt_directory(create=True)
                child.chmod(0o700)
                fd = PLAN.open_receipt_directory(create=True)
                try:
                    ident = "a" * 32
                    record = PLAN.records(transaction([item(name="tree")]), 1, 0, binding(),
                                          requested=["tree"])[0]
                    document = {"approval_schema": 1, "request": {"schema": 1, "operation": "ensure_present",
                                                               "packages": ["tree"]},
                                "release": "45", "architecture": "x86_64", "already_present": [],
                                "missing": ["tree"], "installed_state_sha256": DIGEST, "plan": [record],
                                "local_test_plan": [{"nevra": record["nevra"], "action": "install",
                                                     "sha256": DIGEST, "reason": 7,
                                                     "reason_matches": True, "exact_local_file": True}]}
                    start = {"schema": 1, "id": ident, "phase": "started",
                             "approval_document": document, "approval_sha256": PLAN.plan_digest(document),
                             "expected_post_state_sha256": DIGEST}
                    start_hash = PLAN.receipt_write(fd, ident, "started", start)
                    PLAN.finish_request_receipt(fd, (ident, start_hash), "not_verified", None, {})
                    self.assertEqual(PLAN.receipt_inventory(fd)["failed"], [ident])
                    storage = Path(directory).joinpath(*PLAN.RECEIPT_COMPONENTS)
                    (storage / ("b" * 32 + ".started.json")).symlink_to(storage / (ident + ".started.json"))
                    self.assertEqual(PLAN.receipt_inventory(fd)["invalid_count"], 1)
                finally:
                    os.close(fd)

    def test_only_verified_fedora_snapshots_bound(self):
        with tempfile.TemporaryDirectory() as directory:
            result = PLAN.validated_snapshots(payload(), directory)
            self.assertEqual(set(result), {"fedora", "updates"})
            self.assertEqual(Path(directory, "fedora.key").read_bytes(), b"key fixture")
            self.assertEqual(Path(directory, "fedora.key").stat().st_mode & 0o777, 0o600)

    def test_bad_snapshot_fails(self):
        for modification in ("missing", "digest", "publisher", "source"):
            data = payload()
            if modification == "missing":
                del data["snapshots"]["fedora"]
            elif modification == "digest":
                data["snapshots"]["fedora"]["sha256"] = "0" * 64
            elif modification == "publisher":
                data["snapshots"]["fedora"]["fingerprints"] = ["c" * 40]
            else:
                data["sources"]["fedora"] = "https://example.test/key"
            with self.subTest(modification=modification), tempfile.TemporaryDirectory() as directory:
                with self.assertRaises(PLAN.PlanError):
                    PLAN.validated_snapshots(data, directory)

    def test_install_plan_records_every_dependency(self):
        result = PLAN.records(transaction([item(), item(name="dependency")]), 1, 0, binding())
        self.assertEqual([p["name"] for p in result], ["dependency", "hello"])
        self.assertTrue(all(p["metadata_checksum"] == DIGEST and
                            p["publisher_fingerprints"] == [FP] for p in result))

    def test_fail_closed_on_package_violation(self):
        for bad in (item(action=2), item(repo="rpmfusion"), item(check=False),
                    item(installed=True), item(algorithm="sha1", digest="a" * 40),
                    item(digest="broken"), item(nevra="hello-1.2-3.x86_64"), item(size=0)):
            with self.subTest(bad=bad):
                with self.assertRaises(PLAN.PlanError):
                    PLAN.records(transaction([bad]), 1, 0, binding())

    def test_fail_closed_on_transaction_violation(self):
        for bad in (transaction([]), transaction([item(name="not-hello")]),
                    transaction([item(), item()]), transaction([item()], problems=1),
                    transaction([item()], count=2), transaction([item()], groups=["group"])):
            with self.assertRaises(PLAN.PlanError):
                PLAN.records(bad, 1, 0, binding())

    def test_truthy_swig_empty_containers(self):
        class TruthyEmpty:
            def __bool__(self):
                return True
            def __len__(self):
                return 0

        class SizeOnly:
            def size(self):
                return 0

        report = {}
        tx = transaction([item()], groups=TruthyEmpty())
        tx.get_transaction_modules = lambda: SizeOnly()
        self.assertEqual(len(PLAN.records(tx, 1, 0, binding(), report)), 1)
        self.assertEqual(report["non_rpm_action_counts"], {"groups": 0, "environments": 0, "modules": 0})

    def test_opaque_or_nonempty_swig_action_container_refuses(self):
        class NonEmpty:
            def __bool__(self):
                return False
            def size(self):
                return 1

        for value, expected in ((object(), None), (NonEmpty(), 1)):
            tx = transaction([item()])
            tx.get_transaction_modules = lambda: value
            report = {}
            with self.assertRaises(PLAN.PlanError):
                PLAN.records(tx, 1, 0, binding(), report)
            self.assertEqual(report["non_rpm_action_counts"]["modules"], expected)

    def test_module_witness_exact_reviewed_build(self):
        packages = ["libdnf5-0:5.4.10.0-1.fc45.x86_64",
                    "python3-libdnf5-0:5.4.10.0-1.fc45.x86_64",
                    "libdnf5-cli-0:5.4.10.0-1.fc45.x86_64"]
        self.assertTrue(PLAN.reviewed_module_witness_build(packages, "45", "x86_64"))
        for listing, release, arch in (
                (packages[1:], "45", "x86_64"),
                (packages[:1], "45", "x86_64"),
                (packages + ["libdnf5-0:5.4.10.0-2.fc45.x86_64"], "45", "x86_64"),
                ([p.replace("-1.fc45", "-2.fc45") for p in packages], "45", "x86_64"),
                (packages, "46", "x86_64"), (packages, "45", "aarch64")):
            self.assertFalse(PLAN.reviewed_module_witness_build(listing, release, arch))

    def test_module_witness_native_empty_and_strict_checks(self):
        base = object()
        for empty, problem, items, groups, allowed in (
                (True, 0, [], [], True), (False, 0, [], [], False),
                (1, 0, [], [], False), (True, 1, [], [], False),
                (True, 0, [item()], [], False), (True, 0, [], ["group"], False)):
            with self.subTest(empty=empty, problem=problem, items=items, groups=groups):
                tx = transaction(items, problems=problem, groups=groups)
                tx.empty = lambda: empty
                goal = Mock()
                goal.resolve.return_value = tx
                api = SimpleNamespace(Goal=Mock(return_value=goal), GoalProblem_NO_PROBLEM=0)
                report = {}
                if allowed:
                    PLAN.verify_module_witness(base, api, report)
                    self.assertIs(report["module_witness"]["native_transaction_empty"], True)
                else:
                    with self.assertRaises(PLAN.PlanError):
                        PLAN.verify_module_witness(base, api, report)
                api.Goal.assert_called_once_with(base)
                self.assertEqual(goal.method_calls, [unittest.mock.call.resolve()])

    def test_opaque_module_fallback_uses_native_witness_without_inventing_count(self):
        class SwigPyObject:
            pass

        tx = transaction([item()])
        tx.get_transaction_modules = lambda: SwigPyObject()
        tx.empty = lambda: False
        witness = Mock()
        report = {}
        self.assertEqual(len(PLAN.records(tx, 1, 0, binding(), report, module_witness=witness)), 1)
        witness.assert_called_once_with()
        self.assertIsNone(report["non_rpm_action_counts"]["modules"])
        self.assertEqual(report["module_action_evidence"], "same_base_native_empty")
        for modules, original_empty in ((object(), False), ([1], False), (SwigPyObject(), True)):
            witness.reset_mock()
            tx.get_transaction_modules = lambda: modules
            tx.empty = lambda: original_empty
            with self.assertRaises(PLAN.PlanError):
                PLAN.records(tx, 1, 0, binding(), {}, module_witness=witness)
            witness.assert_not_called()

    def test_repository_restriction_and_binding(self):
        class Repo:
            def __init__(self, ident):
                self.ident, self.enabled, self.strategy = ident, True, 0
                self.conf = SimpleNamespace(pkg_gpgcheck=True, gpgkey=["file:///key"],
                                            auto_import_local_keys=True, skip_if_unavailable=True)
            def get_id(self): return self.ident
            def is_enabled(self): return self.enabled
            def disable(self): self.enabled = False
            def get_config(self): return self.conf
            def set_callbacks(self, value): self.callback = value
            def set_sync_strategy(self, value): self.strategy = value
            def get_sync_strategy(self): return self.strategy

        selected, excluded = Repo("fedora"), Repo("rpmfusion")
        api = SimpleNamespace(RepoCallbacks=object, RepoCallbacksUniquePtr=lambda x: x,
                              Repo=SimpleNamespace(SyncStrategy_ONLY_CACHE=9))
        with patch.object(PLAN, "current_available", return_value=[selected, excluded]):
            PLAN.restrict_repos(None, api, binding())
            self.assertTrue(selected.enabled)
            self.assertFalse(excluded.enabled)
            self.assertFalse(selected.callback.repokey_import(None))
            self.assertEqual(selected.conf.gpgkey, ["file:///snapshot"])
            self.assertFalse(selected.conf.auto_import_local_keys)
            self.assertFalse(selected.conf.skip_if_unavailable)
            self.assertEqual(selected.strategy, 9)
            selected.conf.gpgkey = ["file:///wrong"]
            with self.assertRaises(PLAN.PlanError):
                PLAN.restrict_repos(None, api, binding())

    def test_solver_api_uses_cache_only_and_never_downloads_or_executes(self):
        conf = SimpleNamespace(installroot="/", pkg_gpgcheck=True, localpkg_gpgcheck=True)
        base = Mock()
        base.get_config.return_value = conf
        base.get_vars.return_value.get_value.side_effect = {"releasever": "45", "arch": "x86_64"}.__getitem__
        base.lock_system_repo.return_value = True
        goal = Mock()
        goal.get_allow_erasing.return_value = False
        plan = transaction([item()])
        plan.download = Mock()
        plan.run = Mock()
        plan.test = Mock()
        goal.resolve.return_value = plan
        base_api = SimpleNamespace(Base=lambda: base, Goal=lambda _: goal, GoalProblem_NO_PROBLEM=0)
        repo_api = SimpleNamespace()
        txn_api = SimpleNamespace(TransactionItemAction_INSTALL=1)
        utils_api = SimpleNamespace(LockAccess_READ=1, LockBlocking_NON_BLOCKING=2)
        package = SimpleNamespace(base=base_api, repo=repo_api, transaction=txn_api, utils=utils_api)
        modules = {"libdnf5": package, "libdnf5.base": base_api, "libdnf5.repo": repo_api,
                   "libdnf5.transaction": txn_api, "libdnf5.utils": utils_api}
        repo = Mock()
        repo.get_id.return_value = "fedora"
        repo.is_enabled.return_value = True
        with patch.dict(sys.modules, modules), patch.object(PLAN, "restrict_repos", return_value=[]), \
             patch.object(PLAN, "current_available", return_value=[repo]):
            answer = PLAN.resolve(payload(), binding(), {})
        self.assertEqual(answer[0]["name"], "hello")
        self.assertEqual(conf.cacheonly, "all")
        self.assertFalse(conf.plugins)
        self.assertFalse(conf.assumeyes)
        self.assertTrue(conf.assumeno)
        base.lock_system_repo.assert_called_once_with(1, 2)
        base.unlock_system_repo.assert_called_once()
        goal.set_allow_erasing.assert_called_once_with(False)
        goal.add_rpm_install.assert_called_once_with("hello")
        plan.download.assert_not_called()
        plan.run.assert_not_called()
        plan.test.assert_not_called()

    def test_generic_solver_multiple_names_and_noop(self):
        conf = SimpleNamespace(installroot="/", pkg_gpgcheck=True, localpkg_gpgcheck=True)
        base = Mock()
        base.get_config.return_value = conf
        base.get_vars.return_value.get_value.side_effect = {"releasever": "45", "arch": "x86_64"}.__getitem__
        base.lock_system_repo.return_value = True
        goal = Mock()
        goal.get_allow_erasing.return_value = False
        plan = transaction([item(name="tree"), item(name="jq")])
        plan.download = Mock()
        plan.run = Mock()
        plan.test = Mock()
        goal.resolve.return_value = plan
        base_api = SimpleNamespace(Base=lambda: base, Goal=lambda _: goal, GoalProblem_NO_PROBLEM=0)
        repo_api = SimpleNamespace()
        txn_api = SimpleNamespace(TransactionItemAction_INSTALL=1)
        utils_api = SimpleNamespace(LockAccess_READ=1, LockBlocking_NON_BLOCKING=2)
        package = SimpleNamespace(base=base_api, repo=repo_api, transaction=txn_api, utils=utils_api)
        modules = {"libdnf5": package, "libdnf5.base": base_api, "libdnf5.repo": repo_api,
                   "libdnf5.transaction": txn_api, "libdnf5.utils": utils_api}
        repo = Mock()
        repo.get_id.return_value = "fedora"
        repo.is_enabled.return_value = True
        with patch.dict(sys.modules, modules), patch.object(PLAN, "restrict_repos", return_value=[]), \
             patch.object(PLAN, "current_available", return_value=[repo]):
            answer = PLAN.resolve(payload(), binding(), {}, requested=["jq", "tree"])
        self.assertEqual([r["name"] for r in answer], ["jq", "tree"])
        self.assertEqual(conf.cacheonly, "all")
        self.assertFalse(conf.plugins)
        self.assertFalse(conf.assumeyes)
        self.assertTrue(conf.assumeno)
        base.lock_system_repo.assert_called_once_with(1, 2)
        base.unlock_system_repo.assert_called_once()
        goal.set_allow_erasing.assert_called_once_with(False)
        self.assertEqual(goal.add_rpm_install.call_args_list, [unittest.mock.call("jq"), unittest.mock.call("tree")])
        plan.download.assert_not_called()
        plan.run.assert_not_called()
        plan.test.assert_not_called()

        base.reset_mock()
        goal.reset_mock()
        with patch.dict(sys.modules, modules), patch.object(PLAN, "restrict_repos", return_value=[]), \
             patch.object(PLAN, "current_available", return_value=[repo]):
            self.assertEqual(PLAN.resolve(payload(), binding(), {}, requested=[]), [])
        base.lock_system_repo.assert_called_once_with(1, 2)
        base.get_repo_sack.return_value.load_repos.assert_not_called()
        goal.add_rpm_install.assert_not_called()
        goal.resolve.assert_not_called()
        base.unlock_system_repo.assert_called_once()

    def test_solver_same_base_witness_under_native_lock(self):
        class SwigPyObject:
            pass

        conf = SimpleNamespace(installroot="/", pkg_gpgcheck=True, localpkg_gpgcheck=True)
        base = Mock()
        base.get_config.return_value = conf
        base.get_vars.return_value.get_value.side_effect = {"releasever": "45", "arch": "x86_64"}.__getitem__
        base.lock_system_repo.return_value = True
        original_goal = Mock()
        original_goal.get_allow_erasing.return_value = False
        plan = transaction([item()])
        plan.get_transaction_modules = lambda: SwigPyObject()
        plan.empty = lambda: False
        original_goal.resolve.return_value = plan
        witness_goal = Mock()
        witness = transaction([])
        witness.empty = lambda: True

        def resolve_witness():
            base.lock_system_repo.assert_called_once()
            base.unlock_system_repo.assert_not_called()
            return witness

        witness_goal.resolve.side_effect = resolve_witness
        goal_factory = Mock(side_effect=[original_goal, witness_goal])
        base_api = SimpleNamespace(Base=lambda: base, Goal=goal_factory, GoalProblem_NO_PROBLEM=0)
        repo_api = SimpleNamespace()
        txn_api = SimpleNamespace(TransactionItemAction_INSTALL=1)
        utils_api = SimpleNamespace(LockAccess_READ=1, LockBlocking_NON_BLOCKING=2)
        package = SimpleNamespace(base=base_api, repo=repo_api, transaction=txn_api, utils=utils_api)
        modules = {"libdnf5": package, "libdnf5.base": base_api, "libdnf5.repo": repo_api,
                   "libdnf5.transaction": txn_api, "libdnf5.utils": utils_api}
        repo = Mock()
        repo.get_id.return_value = "fedora"
        repo.is_enabled.return_value = True
        report = {}
        with patch.dict(sys.modules, modules), patch.object(PLAN, "restrict_repos", return_value=[]), \
             patch.object(PLAN, "current_available", return_value=[repo]):
            answer = PLAN.resolve(payload(), binding(), report, module_witness_build=True)
        self.assertEqual(answer[0]["name"], "hello")
        self.assertEqual(goal_factory.call_args_list, [unittest.mock.call(base), unittest.mock.call(base)])
        self.assertEqual(witness_goal.method_calls, [unittest.mock.call.resolve()])
        self.assertEqual(report["module_action_evidence"], "same_base_native_empty")
        base.unlock_system_repo.assert_called_once()

    def test_artifact_keyring_import_is_bound_to_private_snapshot(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            key = root / "fedora.key"
            key.write_bytes(b"publisher")
            bindings = binding()
            bindings["fedora"].update(uri=key.as_uri(), key_sha256=hashlib.sha256(b"publisher").hexdigest())
            with patch.object(PLAN, "isolated_fingerprints", side_effect=[[], [], [FP]]), \
                 patch.object(PLAN, "inspect_native", return_value=SimpleNamespace(returncode=0)) as native:
                trusted, empty = PLAN.prepare_artifact_keyrings(root, bindings, 3)
            self.assertEqual(empty, root / "empty-keyring")
            native.assert_called_once_with(PLAN.isolated_key_args(trusted["fedora"]) +
                                           ["--import", str(key)], 3)
            self.assertEqual(trusted["fedora"].stat().st_mode & 0o777, 0o700)
        with tempfile.TemporaryDirectory() as directory, \
             patch.object(PLAN, "isolated_fingerprints", return_value=[]), \
             patch.object(PLAN, "inspect_native") as native:
            root = Path(directory)
            (root / "fedora.key").write_bytes(b"wrong")
            with self.assertRaises(PLAN.PlanError):
                PLAN.prepare_artifact_keyrings(root, binding(), 3)
            native.assert_not_called()

    def test_artifact_target_exactness_and_path_refusal(self):
        tx = transaction([item()])
        pkg = tx.get_transaction_packages()[0].get_package()
        pkg.get_location = lambda: "Packages/h/hello-1.2-3.fc45.x86_64.rpm"
        pkg.get_baseurl = lambda: ""
        plan = PLAN.records(tx, 1, 0, binding())
        with tempfile.TemporaryDirectory() as directory:
            target = PLAN.exact_artifact_targets(tx, plan, Path(directory), binding())[0]
            self.assertEqual(target[3].name, "hello-1.2-3.fc45.x86_64.rpm")
            self.assertEqual(target[2].stat().st_mode & 0o777, 0o700)
        for location, baseurl in (("../hello.rpm", ""), ("/hello.rpm", ""),
                                  ("https://example.test/hello.rpm", ""),
                                  ("Packages/hello.rpm", "https://example.test/")):
            pkg.get_location = lambda: location
            pkg.get_baseurl = lambda: baseurl
            with self.subTest(location=location, baseurl=baseurl), tempfile.TemporaryDirectory() as directory:
                with self.assertRaises(PLAN.PlanError):
                    PLAN.exact_artifact_targets(tx, plan, Path(directory), binding())

    def test_artifact_metadata_checksum_and_regular_file(self):
        data = b"candidate-rpm"
        record = {"download_size": len(data), "metadata_checksum_algorithm": "sha256",
                  "metadata_checksum": hashlib.sha256(data).hexdigest()}
        real_fstat = os.fstat
        def root_stat(fd):
            info = list(real_fstat(fd))
            info[4] = 0
            return os.stat_result(info)

        with tempfile.TemporaryDirectory() as directory, patch.object(PLAN.os, "fstat", side_effect=root_stat):
            file = Path(directory) / "candidate.rpm"
            file.write_bytes(data)
            self.assertEqual(PLAN.artifact_digests(file, record), record["metadata_checksum"])
            file.write_bytes(b"invalid-data!")
            with self.assertRaises(PLAN.PlanError):
                PLAN.artifact_digests(file, record)
            link = Path(directory) / "link.rpm"
            link.symlink_to(file)
            with self.assertRaises(OSError):
                PLAN.artifact_digests(link, record)

    def test_artifact_signature_controls_and_exact_signed_header(self):
        path = Path("/private/fixture.rpm")
        record = PLAN.records(transaction([item()]), 1, 0, binding())[0]
        good = SimpleNamespace(returncode=0, stdout=str(path) + ": digests signatures OK\n", stderr="")
        bad = SimpleNamespace(returncode=1, stdout=str(path) + ": digests SIGNATURES NOT OK\n", stderr="")
        verbose = SimpleNamespace(returncode=1, stdout="signature: NOKEY\n", stderr="")
        for controls, header, accepted in (
                ([good, bad, verbose], record["nevra"], True),
                ([bad, bad, verbose], record["nevra"], False),
                ([good, good, verbose], record["nevra"], False),
                ([good, bad, SimpleNamespace(returncode=1, stdout="generic error", stderr="")],
                 record["nevra"], False),
                ([good, bad, verbose], "wrong-0:1-2.x86_64", False)):
            with self.subTest(accepted=accepted, header=header), \
                 patch.object(PLAN, "artifact_digests", return_value=DIGEST), \
                 patch.object(PLAN, "isolated_check", side_effect=controls), \
                 patch.object(PLAN, "header_identity", return_value=header):
                if accepted:
                    answer = PLAN.verify_artifact(path, record, Path("/db"), Path("/empty"), 3)
                    self.assertTrue(answer["publisher_signature_verified"])
                    self.assertTrue(answer["signed_header_verified"])
                else:
                    with self.assertRaises(PLAN.PlanError):
                        PLAN.verify_artifact(path, record, Path("/db"), Path("/empty"), 3)

    def test_artifact_downloader_only_uses_existing_package_objects_and_private_paths(self):
        tx = transaction([item()])
        pkg = tx.get_transaction_packages()[0].get_package()
        pkg.get_location = lambda: "Packages/h/hello.rpm"
        pkg.get_baseurl = lambda: ""
        tx.download = Mock()
        tx.run = Mock()
        tx.test = Mock()
        plan = PLAN.records(tx, 1, 0, binding())
        base = Mock()
        conf = SimpleNamespace(cacheonly="all", plugins=False, pkg_gpgcheck=True,
                               localpkg_gpgcheck=True, auto_import_local_keys=False)
        base.get_config.return_value = conf
        downloader = Mock()
        downloader.get_failed_packages.return_value = []
        repo_api = SimpleNamespace(PackageDownloader=Mock(return_value=downloader),
                                   DownloadCallbacks=FakeDownloadCallbacks,
                                   DownloadCallbacksUniquePtr=lambda x: x)
        repo = Mock()
        repo.get_id.return_value = "fedora"
        repo.is_enabled.return_value = True
        rpm = SimpleNamespace(addMacro=lambda *args: None,
                              TransactionSet=SimpleNamespace(hdrFromFdno=lambda *args: None))
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            target = root / "artifact-0" / "hello.rpm"
            def download():
                self.assertEqual(conf.cacheonly, "metadata")
                callbacks = base.set_download_callbacks.call_args.args[0]
                self.assertEqual(callbacks.add_new_download(1, plan[0]["nevra"],
                                                            plan[0]["download_size"]), 1)
                target.write_bytes(b"fixture")
                callbacks.end(1, callbacks.TransferStatus_SUCCESSFUL, None)

            downloader.download.side_effect = download
            report = {}
            with patch.dict(sys.modules, {"rpm": rpm}), \
                 patch.object(PLAN, "prepare_artifact_keyrings", return_value=({"fedora": root / "db"}, root / "empty")), \
                 patch.object(PLAN, "current_available", return_value=[repo]), \
                 patch.object(PLAN, "isolated_fingerprints", side_effect=[[], [FP]]), \
                 patch.object(PLAN, "verify_artifact", return_value={"nevra": plan[0]["nevra"]}) as verified:
                PLAN.acquire_exact_artifacts(base, repo_api, tx, plan, binding(), root, 3, report)
            downloader.add.assert_called_once_with(pkg, str(target.parent), 1)
            downloader.force_keep_packages.assert_called_once_with(True)
            verified.assert_called_once_with(target, plan[0], root / "db", root / "empty", 3)
            self.assertTrue(report["artifacts_verified"])
            self.assertEqual(conf.cacheonly, "all")
            tx.download.assert_not_called()
            tx.run.assert_not_called()
            tx.test.assert_not_called()

    def test_download_callback_must_cover_exact_native_package(self):
        record = PLAN.records(transaction([item()]), 1, 0, binding())[0]
        api = SimpleNamespace(DownloadCallbacks=FakeDownloadCallbacks)
        targets = [(None, record, None, None)]
        for status, complete in ((0, True), (1, True), (2, False), (42, False), (None, False)):
            c = PLAN.artifact_download_callbacks(api, targets)
            c.add_new_download(1, record["nevra"], record["download_size"])
            if status is not None:
                c.end(1, status, "do not log this")
            self.assertIs(c.complete(), complete)
            self.assertNotIn("do not log this", str(c.report()))
        for bad_data, bad_description, bad_size in ((0, record["nevra"], record["download_size"]),
                                                      (1, "wrong", record["download_size"]),
                                                      (1, record["nevra"], 1)):
            c = PLAN.artifact_download_callbacks(api, targets)
            c.add_new_download(bad_data, bad_description, bad_size)
            self.assertFalse(c.complete())
        c = PLAN.artifact_download_callbacks(api, targets)
        c.add_new_download(1, record["nevra"], record["download_size"])
        c.end(1, 0, None)
        c.end(1, 0, None)
        self.assertFalse(c.complete())

    def test_opaque_failed_package_binding_needs_reviewed_build_and_full_callbacks(self):
        class SwigPyObject:
            pass

        downloader = Mock()
        callbacks = Mock()
        for failed, reviewed, complete, allowed in (
                ([], False, True, True), ([item()], True, True, False),
                (SwigPyObject(), True, True, True), (SwigPyObject(), False, True, False),
                (SwigPyObject(), True, False, False), (object(), True, True, False),
                ([], True, False, False)):
            downloader.get_failed_packages.return_value = failed
            callbacks.complete.return_value = complete
            report = {"module_witness_build_reviewed": reviewed}
            if allowed:
                PLAN.require_download_completion(downloader, callbacks, report)
                if isinstance(failed, SwigPyObject):
                    self.assertIsNone(report["native_failed_package_count"])
                    self.assertEqual(report["download_completion_evidence"], "native_per_package_callbacks")
            else:
                with self.assertRaises(PLAN.PlanError):
                    PLAN.require_download_completion(downloader, callbacks, report)

    def test_local_test_plan_exact_actions_reasons_paths_and_signature(self):
        tx = transaction([item()])
        plan = PLAN.records(tx, 1, 0, binding())
        record = plan[0]
        path = Path("/private/hello.rpm")
        action = tx.get_transaction_packages()[0]
        pkg = action.get_package()
        cfg = SimpleNamespace(gpgkey=[], auto_import_local_keys=False)
        repo = SimpleNamespace(get_type=lambda: 3, get_config=lambda: cfg)
        pkg.get_repo = lambda: repo
        pkg.get_package_path = lambda: str(path)
        action.get_reason = lambda: 7
        tx.empty = lambda: False
        base_api = SimpleNamespace(GoalProblem_NO_PROBLEM=0)
        repo_api = SimpleNamespace(Repo=SimpleNamespace(Type_COMMANDLINE=3))
        txn_api = SimpleNamespace(TransactionItemAction_INSTALL=1)
        with patch.object(PLAN, "artifact_digests", return_value=DIGEST):
            result = {}
            PLAN.validate_local_test_plan(tx, None, base_api, repo_api, txn_api,
                                          [(record, path, 7)], result)
            self.assertEqual(result["local_test_plan"][0]["sha256"], DIGEST)
            self.assertTrue(result["local_test_plan"][0]["reason_matches"])
            for reason, local_path, gpgkey, auto_import, action_value in (
                    (1, path, [], False, 1), (7, Path("/other.rpm"), [], False, 1),
                    (7, path, ["file:///key"], False, 1), (7, path, [], True, 1),
                    (7, path, [], False, 2)):
                with self.subTest(reason=reason, local_path=local_path, gpgkey=gpgkey,
                                  auto_import=auto_import, action=action_value):
                    action.get_reason = lambda: reason
                    pkg.get_package_path = lambda: str(local_path)
                    cfg.gpgkey = gpgkey
                    cfg.auto_import_local_keys = auto_import
                    action.get_action = lambda: action_value
                    with self.assertRaises(PLAN.PlanError):
                        PLAN.validate_local_test_plan(tx, None, base_api, repo_api, txn_api,
                                                      [(record, path, 7)], {})

    def test_live_test_requires_existing_key_and_strict_rpm_policy(self):
        record = PLAN.records(transaction([item()]), 1, 0, binding())[0]
        path = Path("/private/hello.rpm")
        good_policy = SimpleNamespace(returncode=0, stdout="all\\n0x20100\\n0xf0000\\n")
        # Use real lines in the mocked native result.
        good_policy.stdout = good_policy.stdout.replace("\\n", "\n")
        good_check = SimpleNamespace(returncode=0, stdout=str(path) + ": digests signatures OK\n")
        bad_check = SimpleNamespace(returncode=1, stdout=str(path) + ": digests SIGNATURES NOT OK\n")
        with patch.object(PLAN, "artifact_digests", return_value=DIGEST):
            with patch.object(PLAN, "inspect_native", side_effect=[good_policy, good_check]) as run:
                PLAN.require_live_artifacts([(record, path, 7)], 3)
                self.assertIn("--checksig", run.call_args.args[0])
                self.assertNotIn("--import", run.call_args.args[0])
            with patch.object(PLAN, "inspect_native", side_effect=[good_policy, bad_check]):
                with self.assertRaises(PLAN.PlanError):
                    PLAN.require_live_artifacts([(record, path, 7)], 3)
            with patch.object(PLAN, "inspect_native", return_value=SimpleNamespace(returncode=0, stdout="none\n")):
                with self.assertRaises(PLAN.PlanError):
                    PLAN.require_live_artifacts([(record, path, 7)], 3)

    def test_local_transaction_native_test_only_under_write_lock(self):
        record = PLAN.records(transaction([item()]), 1, 0, binding())[0]
        before = (["base-0:1-1.fc45.x86_64"], [FP + " public key"], [FP])
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            artifact = root / "artifact-0" / "hello.rpm"
            artifact.parent.mkdir()
            staged = [(record, artifact, 7)]
            for outcome, negative, problems, accepted, apply in (
                    (0, None, [], True, False), (4, None, [], False, False),
                    (6, "unsigned", ["exact"], True, False), (0, "unsigned", [], False, False),
                    (4, "unsigned", ["exact"], False, False),
                    (6, "unsigned", ["unrelated"], False, False),
                    (6, "unsigned", [], False, False), (0, None, [], True, True),
                    (4, None, [], False, True)):
                with self.subTest(outcome=outcome, negative=negative, problems=problems):
                    conf = SimpleNamespace(installroot="/", pkg_gpgcheck=True, localpkg_gpgcheck=True,
                                           tsflags=[], skip_system_repo_lock=False)
                    base = Mock()
                    base.get_config.return_value = conf
                    base.get_vars.return_value.get_value.side_effect = {"releasever": "45", "arch": "x86_64"}.__getitem__
                    base.lock_system_repo.return_value = True
                    sack = base.get_repo_sack.return_value
                    sack.has_cmdline_repo.return_value = True
                    goal = Mock()
                    goal.get_allow_erasing.return_value = False
                    local = goal.resolve.return_value
                    local.get_transaction_problems.return_value = []
                    local.get_gpg_signature_problems.return_value = [
                        "OpenPGP check for package hello (" + str(artifact) + ")" if v == "exact"
                        else v for v in problems]
                    def native_test():
                        base.lock_system_repo.assert_called_once_with(1, 2)
                        base.unlock_system_repo.assert_not_called()
                        self.assertEqual(conf.tsflags, ["test"])
                        self.assertFalse(conf.plugins)
                        return outcome

                    local.test.side_effect = native_test
                    base_api = SimpleNamespace(Base=lambda: base, Goal=lambda _: goal,
                                               Transaction=SimpleNamespace(TransactionRunResult_SUCCESS=0,
                                                                           TransactionRunResult_ERROR_GPG_CHECK=6))
                    repo_api = SimpleNamespace(Repo=SimpleNamespace(Type_SYSTEM=5))
                    txn_api = SimpleNamespace()
                    utils_api = SimpleNamespace(LockAccess_WRITE=1, LockBlocking_NON_BLOCKING=2)
                    package = SimpleNamespace(base=base_api, repo=repo_api, transaction=txn_api, utils=utils_api)
                    modules = {"libdnf5": package, "libdnf5.base": base_api, "libdnf5.repo": repo_api,
                               "libdnf5.transaction": txn_api, "libdnf5.utils": utils_api}
                    result = {"module_witness_build_reviewed": True,
                              "artifacts_verified": negative is None,
                              "original_artifacts_verified": negative is not None}
                    def handoff(p, b, txn, config, *args):
                        self.assertIs(b, base)
                        self.assertIs(txn, local)
                        self.assertIs(config, conf)
                        local.test.assert_called_once_with()
                        base.unlock_system_repo.assert_not_called()
                    with patch.dict(sys.modules, modules), \
                         patch.object(PLAN, "apply_exact_tested_specimen", side_effect=handoff) as consumer, \
                         patch.object(PLAN, "snapshot", return_value=before), \
                         patch.object(PLAN, "artifact_digests", return_value=DIGEST), \
                         patch.object(PLAN, "current_available", return_value=[]), \
                         patch.object(PLAN, "require_live_artifacts"), \
                         patch.object(PLAN, "validate_local_test_plan"):
                        verified = "negative_test_verified" if negative else "local_test_verified"
                        if accepted:
                            PLAN.qualify_local_transaction(payload(), root, staged, before, 3, result,
                                                           negative_case=negative, apply=apply)
                            self.assertTrue(result[verified])
                        else:
                            with self.assertRaises(PLAN.PlanError):
                                PLAN.qualify_local_transaction(payload(), root, staged, before, 3, result,
                                                               negative_case=negative, apply=apply)
                            self.assertNotIn(verified, result)
                        self.assertEqual(consumer.call_count, int(apply and accepted))
                    sack.create_repos_from_system_configuration.assert_not_called()
                    sack.load_repos.assert_called_once_with(5)
                    sack.add_cmdline_packages.assert_called_once_with([str(artifact)], True)
                    goal.add_rpm_install.assert_called_once_with("hello")
                    local.test.assert_called_once_with()
                    local.run.assert_not_called()
                    local.download.assert_not_called()
                    base.unlock_system_repo.assert_called_once_with()

    def test_pinned_apply_requires_explicit_digest_and_exact_absent_plan(self):
        records = [{"nevra": n} for n in PLAN.P6_NEVRAS]
        digest = PLAN.plan_digest(records)
        before = ([], [], [FP])
        data = dict(payload(), approved_plan_sha256=digest)
        with patch.object(PLAN, "P6_PLAN_SHA256", digest):
            PLAN.require_pinned_apply_plan(data, records, before)
            for bad_data, bad_records, bad_before in (
                    (payload(), records, before),
                    (dict(data, release="44"), records, before),
                    (data, records[:1], before),
                    (data, records, ([PLAN.P6_NEVRAS[0]], [], [FP])),
                    (data, [dict(records[0], action="remove"), records[1]], before)):
                with self.assertRaises(PLAN.PlanError):
                    PLAN.require_pinned_apply_plan(bad_data, bad_records, bad_before)
        with patch.object(PLAN.os, "open") as op:
            self.assertFalse(PLAN.probe(payload(), acquire=True, test=True, apply=True)["verified"])
            self.assertFalse(PLAN.probe(dict(payload(), approved_plan_sha256=PLAN.P6_PLAN_SHA256),
                                        acquire=True, test=True, negative=True, apply=True)["verified"])
            op.assert_not_called()

    def test_actual_apply_same_tested_transaction_and_exact_poststate(self):
        staged = [({"nevra": n}, Path("/private") / (n + ".rpm"), 7) for n in PLAN.P6_NEVRAS]
        before = (["base-0:1-1.fc45.x86_64"], ["key"], [FP])
        expected = PLAN.expected_apply_snapshot(before, staged)
        settings = {"cacheonly": "all", "plugins": False, "auto_import_local_keys": False}
        for case in ("success", "test_missing", "state_drift", "flags_changed",
                     "plan_changed", "run_failed", "extra_package", "key_changed"):
            with self.subTest(case=case):
                conf = SimpleNamespace(**settings, tsflags=["test"], installroot="/",
                                       pkg_gpgcheck=True, localpkg_gpgcheck=True)
                local = Mock()
                local.get_transaction_problems.return_value = []
                local.get_gpg_signature_problems.return_value = []
                result = {"local_test_verified": case != "test_missing",
                          "native_transaction_test_success": True, "artifacts_verified": True,
                          "module_witness_build_reviewed": True, "local_test_plan": ["exact"]}
                if case == "flags_changed":
                    conf.tsflags = ["test", "nocrypto"]
                after = (expected[0]+["unexpected"], expected[1], expected[2]) if case == "extra_package" else expected
                if case == "key_changed":
                    after = (expected[0], ["different"], expected[2])
                initial = ([], [], []) if case == "state_drift" else before
                def native_run():
                    self.assertEqual(conf.tsflags, [])
                    self.assertTrue(conf.pkg_gpgcheck)
                    self.assertTrue(conf.localpkg_gpgcheck)
                    self.assertFalse(conf.auto_import_local_keys)
                    return 5 if case == "run_failed" else 0
                local.run.side_effect = native_run
                def validate(tx, base, base_api, repo_api, txn_api, files, evidence):
                    self.assertIs(tx, local)
                    evidence["local_test_plan"] = ["different" if case == "plan_changed" else "exact"]
                with patch.object(PLAN, "require_pinned_apply_plan"), \
                     patch.object(PLAN, "snapshot", side_effect=[initial, after]), \
                     patch.object(PLAN, "validate_local_test_plan", side_effect=validate), \
                     patch.object(PLAN, "current_available", return_value=[]), \
                     patch.object(PLAN, "require_live_artifacts"):
                    args = (payload(), Mock(), local, conf, settings,
                            SimpleNamespace(Transaction=SimpleNamespace(TransactionRunResult_SUCCESS=0)),
                            Mock(), Mock(), staged, before, 3, result)
                    if case == "success":
                        PLAN.apply_exact_tested_specimen(*args)
                        self.assertTrue(result["specimen_apply_verified"])
                        self.assertTrue(result["installed_state_matches_plan"])
                    else:
                        with self.assertRaises(PLAN.PlanError):
                            PLAN.apply_exact_tested_specimen(*args)
                        self.assertNotIn("specimen_apply_verified", result)
                    if case in ("success", "run_failed", "extra_package", "key_changed"):
                        local.run.assert_called_once_with()
                        self.assertEqual(conf.tsflags, ["test"])
                    else:
                        local.run.assert_not_called()

    def test_negative_bundle_requires_exact_original_and_unapproved_signer(self):
        import base64
        import hashlib
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            path = root / "artifact-0" / "hello.rpm"
            path.parent.mkdir()
            path.write_bytes(b"original")
            def entry(value):
                return {"name": path.name, "sha256": hashlib.sha256(value).hexdigest(),
                        "data": base64.b64encode(value).decode()}
            bundle = {"positive": entry(b"original"), "unsigned": entry(b"unsigned"),
                      "unapproved": entry(b"unapproved"), "tampered": entry(b"origina" + bytes([ord("l") ^ 1]))}
            data = dict(payload(), negative_fixtures=bundle, unapproved_fingerprint="c" * 40)
            record = PLAN.records(transaction([item()]), 1, 0, binding())[0]
            staged = [(record, path, 7)]
            before = ([], [], [FP])
            result = {"artifacts_verified": True, "module_witness_build_reviewed": True}
            def qualify(p, r, files, b, fd, evidence, *, negative_case):
                self.assertEqual(files[0][1].read_bytes(), base64.b64decode(bundle[negative_case]["data"]))
                self.assertNotIn("artifacts_verified", evidence)
                evidence.update(negative_test_verified=True, native_signature_rejection_verified=True,
                                native_transaction_test_called=True, native_transaction_test_success=False,
                                native_transaction_test_result=6, native_signature_problem_count=1,
                                native_transaction_problem_count=0, native_test_write_lock_acquired=True,
                                local_test_available_repositories=[], local_test_flags=["test"])
            with patch.object(PLAN, "qualify_local_transaction", side_effect=qualify) as native, \
                 patch.object(PLAN, "require_live_artifacts"):
                PLAN.qualify_negative_transactions(data, root, staged, before, 3, result)
                self.assertTrue(result["negative_controls_verified"])
                self.assertEqual(native.call_count, 3)
                self.assertEqual(path.read_bytes(), b"original")
            for bad in (dict(data, unapproved_fingerprint=FP),
                        dict(data, negative_fixtures=dict(bundle, positive=entry(b"different"))),
                        dict(data, negative_fixtures=dict(bundle, tampered=entry(b"different"))),
                        dict(data, negative_fixtures=dict(bundle, unsigned=bundle["positive"]))):
                with patch.object(PLAN, "qualify_local_transaction") as native:
                    with self.assertRaises(PLAN.PlanError):
                        PLAN.qualify_negative_transactions(bad, root, staged, before, 3, {})
                    native.assert_not_called()

    def test_live_negative_requires_expected_signature_class(self):
        record = PLAN.records(transaction([item()]), 1, 0, binding())[0]
        path = Path("/private/hello.rpm")
        policy = SimpleNamespace(returncode=0, stdout="all\n0x20100\n0xf0000\n")
        neg = SimpleNamespace(returncode=1, stdout=str(path) + ": digests SIGNATURES NOT OK\n")
        for case, detail, accepted in (("unsigned", "RSA signature: NOTFOUND", True),
                                       ("unsigned", "signature: NOKEY", False),
                                       ("unapproved", "signature: NOKEY", True),
                                       ("unapproved", "network error", False)):
            verbose = SimpleNamespace(returncode=1, stdout=detail, stderr="")
            with patch.object(PLAN, "artifact_digests"), \
                 patch.object(PLAN, "inspect_native", side_effect=[policy, neg, verbose]):
                if accepted:
                    PLAN.require_live_artifacts([(record, path, 7)], 3, case)
                else:
                    with self.assertRaises(PLAN.PlanError):
                        PLAN.require_live_artifacts([(record, path, 7)], 3, case)

    def test_root_refusal_before_lock(self):
        with patch.object(PLAN.os, "geteuid", return_value=1000), patch.object(PLAN.os, "open") as op:
            answer = PLAN.probe(payload())
            self.assertFalse(answer["verified"])
            op.assert_not_called()

    def test_plan_state_and_lock_lifetime(self):
        before = (["base-0:1-1.fc45.x86_64"], [FP + " test public key"], [FP])
        with tempfile.TemporaryDirectory() as directory:
            path = str(Path(directory) / "shared.lock")
            def run_resolve(p, b, r, *, module_witness_build=False):
                with open(path, "r+") as handle:
                    with self.assertRaises(BlockingIOError):
                        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
                return PLAN.records(transaction([item()]), 1, 0, b)

            # The fixture uses the actual local non-root owner, simulate root stat only.
            real_fstat = os.fstat
            def root_stat(fd):
                info = list(real_fstat(fd))
                info[4] = 0
                return os.stat_result(info)

            with patch.object(PLAN, "LOCK", path), patch.object(PLAN.os, "geteuid", return_value=0), \
                 patch.object(PLAN.os, "fstat", side_effect=root_stat), \
                 patch.object(PLAN, "snapshot", side_effect=[before, before]), \
                 patch.object(PLAN, "resolve", side_effect=run_resolve):
                answer = PLAN.probe(payload())
            self.assertTrue(answer["verified"], answer)
            self.assertEqual(answer["authorization"], "closed")
            self.assertTrue(answer["installed_state_unchanged"])
            with open(path, "r+") as handle:
                fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)

            with patch.object(PLAN, "LOCK", path), patch.object(PLAN.os, "geteuid", return_value=0), \
                 patch.object(PLAN.os, "fstat", side_effect=root_stat), \
                 patch.object(PLAN, "snapshot", side_effect=[before, ([], [], []), ([], [], [])]), \
                 patch.object(PLAN, "resolve", side_effect=run_resolve):
                answer = PLAN.probe(payload())
            self.assertFalse(answer["verified"])
            self.assertFalse(answer["installed_state_unchanged"])

    def test_contention_stops_before_probing(self):
        with tempfile.TemporaryDirectory() as directory:
            path = str(Path(directory) / "shared.lock")
            with open(path, "w+") as handle:
                fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
                real_fstat = os.fstat
                def root_stat(fd):
                    info = list(real_fstat(fd))
                    info[4] = 0
                    return os.stat_result(info)
                with patch.object(PLAN, "LOCK", path), patch.object(PLAN.os, "geteuid", return_value=0), \
                     patch.object(PLAN.os, "fstat", side_effect=root_stat), \
                     patch.object(PLAN, "snapshot") as snapshot:
                    result = PLAN.probe(payload())
                self.assertFalse(result["verified"])
                self.assertFalse(result["lock_acquired"])
                snapshot.assert_not_called()


if __name__ == "__main__":
    unittest.main()
