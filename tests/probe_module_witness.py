#!/usr/bin/python3
"""Explicit native libdnf5 experiment; no host repos, RPMs, keys or transaction execution."""
import hashlib
import json
import os
from pathlib import Path
import tempfile


def require(condition, message):
    if not condition:
        raise RuntimeError(message)


MODULE = """---
document: modulemd
version: 2
data:
  name: {name}
  stream: stable
  version: 1
  context: "00000001"
  static_context: true
  arch: x86_64
  summary: Synthetic test module
  description: Synthetic test module, no packages
  license:
    module: [MIT]
{dependencies}...
"""
PRIMARY = """<?xml version="1.0" encoding="UTF-8"?>
<metadata xmlns="http://linux.duke.edu/metadata/common"
          xmlns:rpm="http://linux.duke.edu/metadata/rpm" packages="0"/>
"""


def make_repo(root):
    repo = root / "repo"
    repodata = repo / "repodata"
    repodata.mkdir(parents=True)
    modules = MODULE.format(name="proof-child", dependencies="") + MODULE.format(
        name="proof-parent", dependencies="  dependencies:\n    - requires:\n        proof-child: [stable]\n")
    records = []
    for kind, name, body in (("primary", "primary.xml", PRIMARY),
                             ("modules", "modules.yaml", modules)):
        data = body.encode()
        (repodata / name).write_bytes(data)
        digest = hashlib.sha256(data).hexdigest()
        records.append(
            f'<data type="{kind}"><checksum type="sha256">{digest}</checksum>'
            f'<open-checksum type="sha256">{digest}</open-checksum>'
            f'<location href="repodata/{name}"/><timestamp>1</timestamp>'
            f'<size>{len(data)}</size><open-size>{len(data)}</open-size></data>')
    (repodata / "repomd.xml").write_text(
        '<repomd xmlns="http://linux.duke.edu/metadata/repo">'
        '<revision>1</revision>' + "".join(records) + '</repomd>\n')
    return repo


def check_transaction(transaction, base_api, expected_empty):
    require(transaction.get_problems() == base_api.GoalProblem_NO_PROBLEM,
            "Unexpected solver problem")
    require(transaction.get_transaction_packages_count() == 0
            and len(transaction.get_transaction_packages()) == 0
            and len(transaction.get_transaction_groups()) == 0
            and len(transaction.get_transaction_environments()) == 0,
            "Unexpected RPM/group/environment action in metadata-only fixture")
    empty = transaction.empty()
    require(type(empty) is bool and empty is expected_empty,
            "Native transaction emptiness differs from expected result")
    return empty


def request_fixture_module(base_api, goal):
    # Unlike add_rpm_install(), the 5.4.10.0 module API has no default settings.
    goal.add_module_enable("proof-parent:stable", base_api.GoalJobSettings())


def exercise(root, report):
    import libdnf5.base as base_api
    import libdnf5.repo as repo_api

    repo_path = make_repo(root)
    installroot = root / "installroot"
    installroot.mkdir()
    base = base_api.Base()
    conf = base.get_config()
    # No load_config(), host repo creation, or system-repo loading.
    conf.installroot = str(installroot)
    conf.cachedir = str(root / "cache")
    conf.persistdir = str(root / "persist")
    conf.logdir = str(root / "logs")
    conf.plugins = False
    conf.assumeno = True
    conf.assumeyes = False
    conf.pkg_gpgcheck = True
    conf.localpkg_gpgcheck = True
    conf.module_platform_id = "platform:f45"
    variables = base.get_vars().get()
    variables.set("arch", "x86_64")
    variables.set("releasever", "45")
    base.setup()
    require(conf.installroot == str(installroot) and not conf.plugins
            and conf.assumeno and not conf.assumeyes
            and conf.pkg_gpgcheck and conf.localpkg_gpgcheck, "Fixture isolation differs")
    sack = base.get_repo_sack()
    repo = sack.create_repo("module-witness-fixture")
    repo.get_config().baseurl = [repo_path.as_uri()]
    repo.get_config().auto_import_local_keys = False
    repo.get_config().skip_if_unavailable = False
    repo.get_config().pkg_gpgcheck = True
    require({r.get_id() for r in repo_api.RepoQuery(base) if r.is_enabled()}
            == {"module-witness-fixture"}, "Unexpected enabled repository")
    report["stage"] = "load local synthetic repo"
    sack.load_repos(repo_api.Repo.Type_AVAILABLE)

    report["stage"] = "empty native transaction"
    first = base_api.Goal(base)
    report["empty_control"] = check_transaction(first.resolve(), base_api, True)

    # This changes only the fixture Base's in-memory module state, not the host.
    report["stage"] = "module-only goal creation"
    goal = base_api.Goal(base)
    report["stage"] = "module-only request"
    request_fixture_module(base_api, goal)
    report["stage"] = "module-only resolve"
    transaction = goal.resolve()
    report["stage"] = "module-only inspect"
    report["module_only_empty"] = check_transaction(transaction, base_api, False)

    report["stage"] = "same-Base empty-request witness"
    witness_goal = base_api.Goal(base)
    witness = witness_goal.resolve()
    report["retained_module_actions_empty"] = check_transaction(witness, base_api, False)
    report["stage"] = "complete"


def main():
    report = {"passed": False, "authorization": "closed", "stage": "initialisation"}
    try:
        require(os.geteuid() != 0, "Run this experiment without sudo")
        with tempfile.TemporaryDirectory(prefix="fedora-module-witness-") as directory:
            exercise(Path(directory), report)
        report["passed"] = True
    except Exception as exc:
        # Do not log raw native configuration or exceptions.
        report["error"] = (str(exc) if type(exc) is RuntimeError
                           and exc.args and str(exc) in {
                               "Run this experiment without sudo", "Fixture isolation differs",
                               "Unexpected enabled repository", "Unexpected solver problem",
                               "Unexpected RPM/group/environment action in metadata-only fixture",
                               "Native transaction emptiness differs from expected result"}
                           else type(exc).__name__)
    print(json.dumps(report, sort_keys=True))
    return 0 if report["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
