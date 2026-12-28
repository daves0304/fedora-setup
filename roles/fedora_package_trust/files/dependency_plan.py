"""Explicit cache-only install-plan qualification; contains no execution path."""
import base64
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import sys
import tempfile

LOCK = "/run/lock/fedora-setup-maintenance.lock"
SPECIMEN = "hello"
REPOSITORIES = {"fedora", "updates"}
FINGERPRINT = re.compile(r"[0-9a-f]{40}")
CHECKSUM_LENGTHS = {"sha256": 64, "sha384": 96, "sha512": 128}


class PlanError(Exception):
    pass


def require(condition, message):
    if not condition:
        raise PlanError(message)


def inspect_native(args, fd):
    return subprocess.run(args, capture_output=True, text=True, timeout=30,
                          env={"PATH": "/usr/bin:/usr/sbin", "LC_ALL": "C"},
                          pass_fds=(fd,))


def snapshot(fd):
    packages = inspect_native(["/usr/bin/rpm", "-qa", "--qf",
                               "%{NAME}-%{EPOCHNUM}:%{VERSION}-%{RELEASE}.%{ARCH}\n"], fd)
    keys = inspect_native(["/usr/bin/rpmkeys", "--list"], fd)
    require(packages.returncode == 0 and packages.stdout.strip(),
            "Installed package inventory unavailable")
    require(keys.returncode == 0 and keys.stdout.strip(), "Installed key inventory unavailable")
    fingerprints = []
    for line in keys.stdout.splitlines():
        match = re.fullmatch(r"([0-9a-fA-F]{40}) .+ public key", line)
        require(match is not None, "Unexpected installed key listing")
        fingerprints.append(match.group(1).lower())
    return (sorted(packages.stdout.splitlines()), sorted(keys.stdout.splitlines()),
            sorted(fingerprints))


def validated_snapshots(payload, directory):
    snapshots = payload["snapshots"]
    expected = payload["release_fingerprints"]
    allowed = payload["allowed_fingerprints"]
    require(isinstance(expected, list) and expected and
            all(isinstance(x, str) and FINGERPRINT.fullmatch(x) for x in expected)
            and len(expected) == len(set(expected)), "Invalid release fingerprint policy")
    require(isinstance(allowed, list) and set(expected) <= set(allowed) and
            all(isinstance(x, str) and FINGERPRINT.fullmatch(x) for x in allowed),
            "Invalid installed key policy")
    require(isinstance(snapshots, dict) and "fedora" in snapshots,
            "Required independently verified Fedora repository unavailable")
    selected = set(snapshots) & REPOSITORIES
    bindings = {}
    for repo in sorted(selected):
        item = snapshots[repo]
        source = payload["sources"][repo]
        require(isinstance(source, str) and source.startswith("file:///"),
                "Non-local Fedora source")
        require(sorted(item["fingerprints"]) == sorted(expected),
                "Publisher policy mismatch")
        data = base64.b64decode(item["key_data"], validate=True)
        digest = hashlib.sha256(data).hexdigest()
        require(0 < len(data) <= 1048576 and digest == item["sha256"],
                "Publisher snapshot digest mismatch")
        path = Path(directory) / (repo + ".key")
        path.write_bytes(data)
        path.chmod(0o600)
        bindings[repo] = {"source": source, "uri": path.as_uri(),
                          "key_sha256": digest, "fingerprints": sorted(expected)}
    return bindings


def action_count(items):
    """SWIG objects need not implement Python truthiness as container emptiness."""
    try:
        count = len(items)
    except TypeError:
        size = getattr(items, "size", None)
        if not callable(size):
            return None
        count = size()
    return count if type(count) is int and count >= 0 else None


def reviewed_module_witness_build(packages, release, architecture):
    """The same-Base witness is qualified only for the observed Fedora build.

    Both library and binding identities must be present in the in-lock RPM
    inventory. Adding a provider version to inventory alone cannot extend
    this source-reviewed compatibility exception.
    """
    if release != "45" or architecture != "x86_64":
        return False
    for name in ("libdnf5", "python3-libdnf5"):
        expected = f"{name}-0:5.4.10.0-1.fc45.x86_64"
        installed = [p for p in packages if re.match(rf"^{name}-[0-9]+:", p)]
        if installed != [expected]:
            return False
    return True


def verify_module_witness(base, base_api, report):
    """Use the native all-action predicate with no new jobs on the SAME Base.

    libdnf5 5.4.10.0 Goal::resolve retains module DB original/changed state.
    No-job resolution cannot discard enabling actions from the RPM-only goal;
    it may add more actions, which also cause this conservative witness to fail.
    Never load repositories again, add jobs, save module state or run a transaction.
    """
    witness_goal = base_api.Goal(base)
    witness = witness_goal.resolve()
    counts = {
        "packages": witness.get_transaction_packages_count(),
        "enumerated_packages": action_count(witness.get_transaction_packages()),
        "groups": action_count(witness.get_transaction_groups()),
        "environments": action_count(witness.get_transaction_environments()),
    }
    empty = witness.empty()
    report["module_witness"] = {
        "counts": counts,
        "native_transaction_empty": empty if type(empty) is bool else None,
        "no_solver_problems": witness.get_problems() == base_api.GoalProblem_NO_PROBLEM,
    }
    require(report["module_witness"]["no_solver_problems"] is True,
            "Same-Base module witness reported solver problems")
    require(all(type(count) is int and count == 0 for count in counts.values()),
            "Same-Base module witness has unexpected or uninspectable actions")
    require(empty is True, "Same-Base module witness not empty")


def records(transaction, expected_action, no_problem, bindings, report=None, module_witness=None):
    require(transaction.get_problems() == no_problem, "Dependency resolution reported problems")
    counts = {}
    binding_types = {}
    for name, getter in (("groups", transaction.get_transaction_groups),
                         ("environments", transaction.get_transaction_environments),
                         ("modules", transaction.get_transaction_modules)):
        items = getter()
        counts[name] = action_count(items)
        binding_types[name] = type(items).__name__
    if report is not None:
        report["non_rpm_action_counts"] = counts
        report["non_rpm_binding_types"] = binding_types
    require(all(counts[name] is not None for name in ("groups", "environments")),
            "Non-RPM action container not inspectable")
    require(all(counts[name] == 0 for name in ("groups", "environments")),
            "Non-RPM actions in plan")
    if counts["modules"] is None:
        require(binding_types["modules"] == "SwigPyObject" and callable(module_witness),
                "Non-RPM action container not inspectable on this provider build")
    else:
        require(counts["modules"] == 0, "Non-RPM actions in plan")
    result = []
    names = []
    seen = set()
    for item in transaction.get_transaction_packages():
        require(item.get_action() == expected_action, "Non-install action in plan")
        pkg = item.get_package()
        name, nevra, repo = pkg.get_name(), pkg.get_full_nevra(), pkg.get_repo_id()
        require(isinstance(name, str) and re.fullmatch(r"[A-Za-z0-9_.+-]+", name)
                and isinstance(nevra, str) and nevra.startswith(name + "-")
                and re.fullmatch(r"[A-Za-z0-9_.+~^:-]+", nevra)
                and re.match(r"[0-9]+:", nevra[len(name) + 1:]),
                "Unrecognised full package identity")
        require(repo in bindings and pkg.is_pkg_gpgcheck_enabled() and not pkg.is_installed(),
                "Package outside verified repository/signature boundary")
        require(nevra not in seen, "Duplicate package identity")
        checksum = pkg.get_checksum()
        algorithm = checksum.get_type_str().lower()
        value = checksum.get_checksum().lower()
        require(algorithm in CHECKSUM_LENGTHS and
                len(value) == CHECKSUM_LENGTHS[algorithm] and
                re.fullmatch(r"[0-9a-f]+", value), "Missing or unsupported metadata checksum")
        size = pkg.get_download_size()
        require(type(size) is int and size > 0, "Invalid metadata package size")
        seen.add(nevra)
        names.append(name)
        result.append({"action": "install", "name": name, "nevra": nevra, "repository": repo,
                       "metadata_checksum_algorithm": algorithm, "metadata_checksum": value,
                       "download_size": size, "publisher_key_sha256": bindings[repo]["key_sha256"],
                       "publisher_fingerprints": bindings[repo]["fingerprints"]})
    require(len(result) == transaction.get_transaction_packages_count() and
            0 < len(result) <= 100 and names.count(SPECIMEN) == 1,
            "Missing specimen or unexpected plan size")
    if counts["modules"] is None:
        # Keep the actual count unknown in the report. Do not infer zero from
        # the Python proxy or serialization; record independent native evidence.
        require(transaction.empty() is False, "Original native transaction unexpectedly empty")
        module_witness()
        if report is not None:
            report["module_action_evidence"] = "same_base_native_empty"
    elif report is not None:
        report["module_action_evidence"] = "direct_module_count"
    return sorted(result, key=lambda x: x["nevra"])


def current_available(base, repo_api):
    return [repo for repo in repo_api.RepoQuery(base)
            if repo.get_type() == repo_api.Repo.Type_AVAILABLE]


def restrict_repos(base, repo_api, bindings):
    available = current_available(base, repo_api)
    ids = [repo.get_id() for repo in available]
    require(len(ids) == len(set(ids)) and set(bindings) <= set(ids),
            "Configured repository identities differ")
    callbacks = []
    for repo in available:
        ident = repo.get_id()
        if ident not in bindings:
            repo.disable()
            continue
        require(repo.is_enabled(), "Verified repository no longer enabled")
        conf = repo.get_config()
        require(conf.pkg_gpgcheck and list(conf.gpgkey) == [bindings[ident]["source"]],
                "Repository key source or signature policy changed")
        # Refuse any metadata key import even if cached metadata requires a key.
        class RefuseKeys(repo_api.RepoCallbacks):
            def repokey_import(self, key_info):
                return False

        callback = RefuseKeys()
        repo.set_callbacks(repo_api.RepoCallbacksUniquePtr(callback))
        callbacks.append(callback)
        conf.auto_import_local_keys = False
        conf.skip_if_unavailable = False
        conf.gpgkey = [bindings[ident]["uri"]]
        repo.set_sync_strategy(repo_api.Repo.SyncStrategy_ONLY_CACHE)
        require(not conf.auto_import_local_keys and not conf.skip_if_unavailable and
                list(conf.gpgkey) == [bindings[ident]["uri"]] and conf.pkg_gpgcheck and
                repo.get_sync_strategy() == repo_api.Repo.SyncStrategy_ONLY_CACHE,
                "Effective repository restriction differs")
    require({r.get_id() for r in available if r.is_enabled()} == set(bindings),
            "Effective repository set differs")
    return callbacks


def resolve(payload, bindings, result, *, module_witness_build=False):
    import libdnf5.base as base_api
    import libdnf5.repo as repo_api
    import libdnf5.transaction as transaction_api
    import libdnf5.utils as utils_api

    base = base_api.Base()
    result["stage"] = "configure cache-only solver"
    base.load_config()
    conf = base.get_config()
    require(conf.installroot == "/" and conf.pkg_gpgcheck and conf.localpkg_gpgcheck,
            "Global package signature policy or installroot differs")
    settings = {"plugins": False, "cacheonly": "all", "assumeyes": False, "assumeno": True,
                "auto_import_local_keys": False, "skip_unavailable": False,
                "skip_broken": False, "allow_downgrade": False}
    for name, value in settings.items():
        setattr(conf, name, value)
    base.setup()
    require(all(getattr(conf, name) == value for name, value in settings.items()) and
            conf.pkg_gpgcheck and conf.localpkg_gpgcheck and conf.installroot == "/" and
            base.get_vars().get_value("releasever") == payload["release"] and
            base.get_vars().get_value("arch") == payload["architecture"],
            "Effective solver settings or platform differ")
    result["stage"] = "restrict repository configuration"
    sack = base.get_repo_sack()
    sack.create_repos_from_system_configuration()
    callbacks = restrict_repos(base, repo_api, bindings)
    result["stage"] = "native system repository lock"
    require(base.lock_system_repo(utils_api.LockAccess_READ, utils_api.LockBlocking_NON_BLOCKING),
            "Native system repository lock unavailable")
    try:
        result["native_lock_acquired"] = True
        result["stage"] = "load cached metadata"
        sack.load_repos()
        require({r.get_id() for r in current_available(base, repo_api) if r.is_enabled()}
                == set(bindings), "Repository set changed after loading cache")
        result["stage"] = "resolve install-only plan"
        goal = base_api.Goal(base)
        goal.set_allow_erasing(False)
        require(not goal.get_allow_erasing(), "Solver allows erasing")
        goal.add_rpm_install(SPECIMEN)
        transaction = goal.resolve()
        result["stage"] = "validate package identities"
        def witness():
            result["stage"] = "same-Base native module witness"
            verify_module_witness(base, base_api, result)

        plan = records(transaction, transaction_api.TransactionItemAction_INSTALL,
                       base_api.GoalProblem_NO_PROBLEM, bindings, result,
                       module_witness=witness if module_witness_build else None)
        result["repositories"] = sorted(bindings)
        return plan
    finally:
        base.unlock_system_repo()


def probe(payload):
    result = {"verified": False, "authorization": "closed", "stage": "initialisation",
              "specimen": SPECIMEN, "metadata_only": True, "lock_acquired": False,
              "native_lock_acquired": False, "installed_state_unchanged": False}
    fd = None
    before = None
    try:
        require(os.geteuid() == 0, "Root required for protected plan")
        result["stage"] = "shared maintenance lock"
        fd = os.open(LOCK, os.O_RDWR | os.O_CREAT | os.O_CLOEXEC | os.O_NOFOLLOW, 0o600)
        info = os.fstat(fd)
        require(stat.S_ISREG(info.st_mode) and info.st_uid == 0 and info.st_nlink == 1
                and not info.st_mode & 0o022, "Unsafe maintenance lock")
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise PlanError("Shared maintenance lock busy")
        result["lock_acquired"] = True
        result["stage"] = "live installed state and publisher snapshots"
        before = snapshot(fd)
        require(not any(re.fullmatch(r"hello-[0-9]+:.*", p) for p in before[0]),
                "Qualification specimen already installed")
        require(set(before[2]) <= set(payload["allowed_fingerprints"]) and
                set(before[2]) & set(payload["release_fingerprints"]),
                "Installed RPM keys not approved")
        with tempfile.TemporaryDirectory(prefix="fedora-plan-") as directory:
            bindings = validated_snapshots(payload, directory)
            witness_build = reviewed_module_witness_build(before[0], payload["release"],
                                                           payload["architecture"])
            result["module_witness_build_reviewed"] = witness_build
            plan = resolve(payload, bindings, result, module_witness_build=witness_build)
        result["plan"] = plan
        result["plan_sha256"] = hashlib.sha256(
            json.dumps(plan, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
        result["stage"] = "compare live state"
        require(snapshot(fd) == before, "Installed package or key listing changed")
        result["installed_state_unchanged"] = True
        result["verified"] = True
        result["stage"] = "complete"
    except PlanError as exc:
        result["error"] = str(exc)
    except Exception as exc:
        # Native errors may contain repository URLs or config. Keep the stage and type.
        result["error"] = "Provider error: " + type(exc).__name__
    finally:
        if before is not None and not result["verified"]:
            try:
                result["installed_state_unchanged"] = snapshot(fd) == before
            except Exception:
                pass
        if fd is not None:
            os.close(fd)
    return result


if __name__ == "__main__":
    print(json.dumps(probe(json.load(sys.stdin))))
