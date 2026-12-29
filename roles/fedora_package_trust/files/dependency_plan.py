"""Explicit package qualification, with one separately pinned specimen apply mode."""
import base64
from datetime import datetime, timezone
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import stat
import subprocess
import sys
import tempfile

LOCK = "/run/lock/fedora-setup-maintenance.lock"
RECEIPT_ANCHOR = "/var/lib"
RECEIPT_COMPONENTS = ("fedora-setup", "package-trust", "receipts")
MAX_RECEIPT_BYTES = 1024 * 1024
SPECIMEN = "hello"
NEGATIVE_CASES = ("unsigned", "unapproved", "tampered")
# One-time physical acceptance profile, not an arbitrary package install interface.
P6_PLAN_SHA256 = "31daea6f1eb6598a358b63f9a2c2e7359b320da363d538a91ef5d6929cd30e8a"
P6_NEVRAS = ("hello-0:2.12.3-2.fc45.x86_64", "info-0:7.3-3.fc45.x86_64")
REPOSITORIES = {"fedora", "updates"}
FINGERPRINT = re.compile(r"[0-9a-f]{40}")
CHECKSUM_LENGTHS = {"sha256": 64, "sha384": 96, "sha512": 128}


class PlanError(Exception):
    pass


def require(condition, message):
    if not condition:
        raise PlanError(message)


def validate_request(request):
    """Versioned caller intent, no caller-selected repositories, paths or flags."""
    require(type(request) is dict and set(request) == {"schema", "operation", "packages"} and
            type(request["schema"]) is int and request["schema"] == 1 and
            request["operation"] == "ensure_present", "Unsupported package request schema or operation")
    names = request["packages"]
    require(type(names) is list and 0 < len(names) <= 32 and
            all(type(name) is str and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.+-]{0,127}", name)
                and not name.lower().endswith(".rpm") and name != "gpg-pubkey" for name in names),
            "Require bounded literal RPM package names only")
    require(len(names) == len(set(names)), "Duplicate requested package name")
    return sorted(names)


def requested_state(names, packages, architecture):
    """Identify exact installed names; reject unsupported foreign-only architectures."""
    present, missing = [], []
    for name in names:
        matches = [p for p in packages if re.match(re.escape(name) + r"-[0-9]+:", p)]
        if matches:
            require(any(p.endswith("." + architecture) or p.endswith(".noarch") for p in matches),
                    "Requested package present only in unsupported architecture")
            present.append(name)
        else:
            missing.append(name)
    return present, missing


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


def records(transaction, expected_action, no_problem, bindings, report=None, module_witness=None,
            requested=(SPECIMEN,), architecture=None):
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
        require(name != "gpg-pubkey", "Package request cannot change the signing-key inventory")
        require(architecture is None or name not in requested or
                nevra.endswith("." + architecture) or nevra.endswith(".noarch"),
                "Requested package has unsupported architecture")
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
            0 < len(result) <= 100 and all(names.count(name) == 1 for name in requested),
            "Missing exact requested package or unexpected plan size")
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


MAX_ARTIFACT_SIZE = 32 * 1024 * 1024
MAX_ARTIFACT_TOTAL = 64 * 1024 * 1024


def isolated_key_args(db):
    return ["/usr/bin/rpmkeys", "--dbpath", str(db), "--define", "_keyring rpmdb",
            "--define", "_db_backend sqlite"]


def isolated_fingerprints(db, fd):
    listed = inspect_native(isolated_key_args(db) + ["--list"], fd)
    require(listed.returncode == 0, "Isolated keyring listing failed")
    fingerprints = []
    for line in listed.stdout.splitlines():
        match = re.fullmatch(r"([0-9a-fA-F]{40}) .+ public key", line)
        require(match is not None, "Unexpected isolated key listing")
        fingerprints.append(match.group(1).lower())
    return sorted(fingerprints)


def isolated_check(db, path, fd, *, verbose=False):
    return inspect_native(isolated_key_args(db) + ["--define", "_pkgverify_level all",
                          "--define", "_pkgverify_flags 0x0", "--checksig"]
                          + (["--verbose"] if verbose else []) + [str(path)], fd)


def prepare_artifact_keyrings(root, bindings, fd):
    empty = root / "empty-keyring"
    empty.mkdir(mode=0o700)
    require(isolated_fingerprints(empty, fd) == [], "Negative-control keyring not empty")
    trusted = {}
    for repo, bound in bindings.items():
        db = root / (repo + "-keyring")
        db.mkdir(mode=0o700)
        key = root / (repo + ".key")
        require(key.as_uri() == bound["uri"] and
                hashlib.sha256(key.read_bytes()).hexdigest() == bound["key_sha256"],
                "Publisher key snapshot changed before import")
        require(isolated_fingerprints(db, fd) == [], "New publisher keyring not empty")
        imported = inspect_native(isolated_key_args(db) + ["--import", str(key)], fd)
        require(imported.returncode == 0 and
                isolated_fingerprints(db, fd) == bound["fingerprints"],
                "Isolated publisher keyring mismatch")
        trusted[repo] = db
    return trusted, empty


def exact_artifact_targets(transaction, plan, root, bindings):
    """Map each validated transaction package to a new private destination."""
    require(0 < len(plan) <= 100 and
            sum(record["download_size"] for record in plan) <= MAX_ARTIFACT_TOTAL,
            "Artifact transaction exceeds qualification size limit")
    expected = {record["nevra"]: record for record in plan}
    require(len(expected) == len(plan), "Duplicate expected artifact")
    targets = []
    seen = set()
    for item in transaction.get_transaction_packages():
        pkg = item.get_package()
        nevra = pkg.get_full_nevra()
        require(nevra in expected and nevra not in seen, "Artifact package not in exact plan")
        record = expected[nevra]
        checksum = pkg.get_checksum()
        require(pkg.get_repo_id() == record["repository"] and
                pkg.get_repo_id() in bindings and pkg.is_pkg_gpgcheck_enabled() and
                not pkg.is_installed() and pkg.get_name() == record["name"] and
                checksum.get_type_str().lower() == record["metadata_checksum_algorithm"] and
                checksum.get_checksum().lower() == record["metadata_checksum"] and
                pkg.get_download_size() == record["download_size"] and
                0 < record["download_size"] <= MAX_ARTIFACT_SIZE,
                "Artifact metadata differs from validated plan")
        location = pkg.get_location()
        require(isinstance(location, str) and 0 < len(location) <= 1024 and
                all(part not in (".", "..") and re.fullmatch(r"[A-Za-z0-9_.+~^-]+", part)
                    for part in location.split("/")) and
                location.endswith(".rpm") and pkg.get_baseurl() == "",
                "Unsupported package location or per-package base URL override")
        directory = root / ("artifact-" + str(len(targets)))
        directory.mkdir(mode=0o700)
        targets.append((pkg, record, directory, directory / location.split("/")[-1]))
        seen.add(nevra)
    require(seen == set(expected), "Incomplete artifact target coverage")
    return targets


def artifact_digests(path, record):
    """Read a single bounded root-owned regular file, never follow a symlink."""
    fd = os.open(path, os.O_RDONLY | os.O_CLOEXEC | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as handle:
        info = os.fstat(handle.fileno())
        require(stat.S_ISREG(info.st_mode) and info.st_uid == 0 and info.st_nlink == 1 and
                not info.st_mode & 0o022 and
                info.st_size == record["download_size"] and 0 < info.st_size <= MAX_ARTIFACT_SIZE,
                "Unsafe artifact ownership, mode or size")
        data = handle.read(MAX_ARTIFACT_SIZE + 1)
        require(len(data) == info.st_size, "Artifact size changed during read")
    expected = hashlib.new(record["metadata_checksum_algorithm"], data).hexdigest()
    require(expected == record["metadata_checksum"], "Artifact metadata checksum mismatch")
    return hashlib.sha256(data).hexdigest()


def header_identity(db, path, fd):
    # Use the RPM Python binding rather than rpm(8)'s SELinux domain transition.
    # Only query a previously verified header using the same isolated keyring.
    code = """
import rpm, sys
db, path = sys.argv[1:]
for key, value in (("_dbpath", db), ("_keyring", "rpmdb"), ("_db_backend", "sqlite"),
                   ("_pkgverify_level", "all"), ("_pkgverify_flags", "0x0")):
    rpm.addMacro(key, value)
ts = rpm.TransactionSet()
with open(path, "rb") as handle:
    header = ts.hdrFromFdno(handle.fileno())
print(f"{header['name']}-{header['epoch'] or 0}:{header['version']}-{header['release']}.{header['arch']}")
"""
    queried = inspect_native(["/usr/bin/python3", "-I", "-B", "-c", code,
                              str(db), str(path)], fd)
    require(queried.returncode == 0 and len(queried.stdout.splitlines()) == 1,
            "RPM header identity unavailable")
    return queried.stdout.splitlines()[0]


def verify_artifact(path, record, trusted, empty, fd):
    first_digest = artifact_digests(path, record)
    good = isolated_check(trusted, path, fd)
    require(good.returncode == 0 and good.stdout.splitlines() ==
            [str(path) + ": digests signatures OK"], "Pinned publisher signature not verified")
    bad = isolated_check(empty, path, fd)
    verbose = isolated_check(empty, path, fd, verbose=True)
    require(bad.returncode == 1 and bad.stdout.splitlines() ==
            [str(path) + ": digests SIGNATURES NOT OK"] and verbose.returncode == 1 and
            re.search(r": NOKEY\s*$", verbose.stdout + "\n" + verbose.stderr, re.MULTILINE),
            "Empty-keyring signature rejection not verified")
    require(header_identity(trusted, path, fd) == record["nevra"],
            "Signed RPM header differs from planned NEVRA")
    require(artifact_digests(path, record) == first_digest,
            "Artifact changed during verification")
    return {"nevra": record["nevra"], "repository": record["repository"],
            "sha256": first_digest, "metadata_checksum_verified": True,
            "publisher_signature_verified": True, "empty_keyring_rejection_verified": True,
            "signed_header_verified": True, "size": record["download_size"]}


def artifact_download_callbacks(repo_api, targets):
    """Track native terminal status for every planned package, without logging URLs."""
    class Callbacks(repo_api.DownloadCallbacks):
        def __init__(self):
            super().__init__()
            self.expected = {i: record for i, (_, record, _, _) in enumerate(targets, 1)}
            self.started = set()
            self.terminal = {}
            self.invalid = False
            self.mirror_failures = 0

        def add_new_download(self, user_data, description, total_to_download):
            record = self.expected.get(user_data) if type(user_data) is int else None
            if (record is None or user_data in self.started or description != record["nevra"]
                    or total_to_download != record["download_size"]):
                self.invalid = True
                return 0
            self.started.add(user_data)
            return user_data

        def end(self, user_cb_data, status, msg):
            if (type(user_cb_data) is not int or user_cb_data not in self.started
                    or user_cb_data in self.terminal):
                self.invalid = True
                return 0
            labels = {
                self.TransferStatus_SUCCESSFUL: "successful",
                self.TransferStatus_ALREADYEXISTS: "already_exists",
                self.TransferStatus_ERROR: "error",
            }
            self.terminal[user_cb_data] = labels.get(status, "unknown")
            return 0

        def progress(self, user_cb_data, total_to_download, downloaded):
            return 0

        def mirror_failure(self, user_cb_data, msg, url):
            self.mirror_failures += 1
            return 0

        def report(self):
            return {"expected_count": len(self.expected), "started_count": len(self.started),
                    "terminal_count": len(self.terminal), "invalid_callback": self.invalid,
                    "mirror_failure_count": self.mirror_failures,
                    "statuses": [
                        {"nevra": record["nevra"], "status": self.terminal.get(i, "missing")}
                        for i, record in self.expected.items()]}

        def complete(self):
            return (not self.invalid and set(self.expected) == self.started == set(self.terminal)
                    and all(status in ("successful", "already_exists")
                            for status in self.terminal.values()))

    return Callbacks()


def require_download_completion(downloader, callbacks, result):
    failed = downloader.get_failed_packages()
    count = action_count(failed)
    binding = type(failed).__name__
    result["native_failed_package_count"] = count
    result["native_failed_package_binding"] = binding
    require(callbacks.complete(), "Native download completion not verified for every package")
    if count is None:
        # Some SWIG return types are opaque. Only the explicitly reviewed
        # build may use complete native callbacks plus subsequent exact files,
        # checksums and signatures instead of asserting a fictional count.
        require(binding == "SwigPyObject" and result.get("module_witness_build_reviewed") is True,
                "Native failed-package container not inspectable")
        result["download_completion_evidence"] = "native_per_package_callbacks"
    else:
        require(count == 0, "Native package downloader reported failed packages")
        result["download_completion_evidence"] = "native_callbacks_and_failed_count"


def acquire_exact_artifacts(base, repo_api, transaction, plan, bindings, root, fd, result):
    import rpm
    require(callable(getattr(rpm, "addMacro", None)) and
            callable(getattr(rpm.TransactionSet, "hdrFromFdno", None)) and
            callable(getattr(repo_api, "PackageDownloader", None)) and
            callable(getattr(repo_api, "DownloadCallbacks", None)) and
            callable(getattr(repo_api, "DownloadCallbacksUniquePtr", None)),
            "Artifact provider capabilities unavailable")
    result["stage"] = "isolated publisher keyrings"
    trusted, empty = prepare_artifact_keyrings(root, bindings, fd)
    result["stage"] = "exact artifact targets"
    targets = exact_artifact_targets(transaction, plan, root, bindings)
    callbacks = artifact_download_callbacks(repo_api, targets)
    base.set_download_callbacks(repo_api.DownloadCallbacksUniquePtr(callbacks))
    downloader = repo_api.PackageDownloader(base)
    downloader.set_fail_fast(True)
    downloader.set_resume(False)
    # Avoid registering the private destinations in the package cache's
    # future-transaction cleanup list. Our TemporaryDirectory owns cleanup.
    downloader.force_keep_packages(True)
    for index, (pkg, _, directory, _) in enumerate(targets, 1):
        downloader.add(pkg, str(directory), index)

    result["stage"] = "download exact resolved artifacts"
    conf = base.get_config()
    require(conf.cacheonly == "all" and not conf.plugins and conf.pkg_gpgcheck and
            conf.localpkg_gpgcheck and not conf.auto_import_local_keys,
            "Effective artifact download boundary differs")
    try:
        # Metadata is already loaded. No further repository load or resolve.
        # PackageDownloader checks cacheonly=all; allow package fetch only now.
        conf.cacheonly = "metadata"
        require(conf.cacheonly == "metadata" and
                {r.get_id() for r in current_available(base, repo_api) if r.is_enabled()}
                == set(bindings), "Artifact download repository restriction differs")
        result["native_download_returned"] = False
        downloader.download()
        result["native_download_returned"] = True
        require_download_completion(downloader, callbacks, result)
    finally:
        conf.cacheonly = "all"
        result["native_download_callbacks"] = callbacks.report()
        result["staged_file_coverage"] = [
            {"nevra": record["nevra"], "exact_filename_present": list(directory.iterdir()) == [path]}
            for _, record, directory, path in targets]

    result["stage"] = "verify exact artifact checksum and publisher"
    reports = []
    for _, record, directory, path in targets:
        require(list(directory.iterdir()) == [path], "Unexpected staged artifact files")
        reports.append(verify_artifact(path, record, trusted[record["repository"]], empty, fd))
    require(isolated_fingerprints(empty, fd) == [] and
            all(isolated_fingerprints(db, fd) == bindings[repo]["fingerprints"]
                for repo, db in trusted.items()), "Isolated keyring changed")
    result["artifacts"] = sorted(reports, key=lambda record: record["nevra"])
    result["artifact_count"] = len(reports)
    result["artifacts_verified"] = True
    return [(record, path) for _, record, _, path in targets]


def validate_local_test_plan(transaction, base, base_api, repo_api, transaction_api, staged, result):
    """Prove the test consumes the exact original signed local files and reasons."""
    require(transaction.get_problems() == base_api.GoalProblem_NO_PROBLEM,
            "Local test resolution reported problems")
    require(action_count(transaction.get_transaction_groups()) == 0 and
            action_count(transaction.get_transaction_environments()) == 0,
            "Local test has group or environment actions")
    modules = transaction.get_transaction_modules()
    count = action_count(modules)
    result["local_test_module_count"] = count
    result["local_test_module_binding"] = type(modules).__name__
    if count is None:
        require(type(modules).__name__ == "SwigPyObject" and
                result.get("module_witness_build_reviewed") is True,
                "Local test module actions not inspectable")
        verify_module_witness(base, base_api, result.setdefault("local_test_witness", {}))
    else:
        require(count == 0, "Local test has module actions")

    expected = {record["nevra"]: (record, path, reason) for record, path, reason in staged}
    require(len(expected) == len(staged) > 0, "Invalid exact local artifact set")
    entries = []
    seen = set()
    for item in transaction.get_transaction_packages():
        pkg = item.get_package()
        ident = pkg.get_full_nevra()
        require(ident in expected and ident not in seen and
                item.get_action() == transaction_api.TransactionItemAction_INSTALL,
                "Unexpected local transaction package or action")
        record, path, reason = expected[ident]
        require(item.get_reason() == reason and isinstance(reason, int) and type(reason) is not bool,
                "Local transaction install reason differs or is not inspectable")
        repo = pkg.get_repo()
        conf = repo.get_config()
        require(repo.get_type() == repo_api.Repo.Type_COMMANDLINE and
                not list(conf.gpgkey) and not conf.auto_import_local_keys and
                pkg.is_pkg_gpgcheck_enabled() and not pkg.is_installed() and
                pkg.get_name() == record["name"] and pkg.get_package_path() == str(path),
                "Local transaction does not use the exact signature-checked file")
        checksum = pkg.get_checksum()
        require(checksum.get_type_str().lower() == "sha256" and
                checksum.get_checksum().lower() == artifact_digests(path, record),
                "Local solver checksum differs from staged artifact")
        entries.append({"nevra": ident, "action": "install", "reason_matches": True,
                        "reason": int(reason), "exact_local_file": True, "sha256": checksum.get_checksum().lower()})
        seen.add(ident)
    require(seen == set(expected) and len(entries) == transaction.get_transaction_packages_count()
            and transaction.empty() is False, "Local transaction coverage differs")
    result["local_test_plan"] = sorted(entries, key=lambda x: x["nevra"])


def require_live_artifacts(staged, fd, negative_case=None):
    native = inspect_native(["/usr/bin/rpm", "--eval",
                             "%{_pkgverify_level}\n%{_pkgverify_flags}\n%{_vsflags_install}"], fd)
    require(native.returncode == 0 and native.stdout.splitlines() ==
            ["all", "0x20100", "0xf0000"], "Native RPM verification policy differs")
    for record, path, _ in staged:
        artifact_digests(path, record)
        checked = inspect_native(["/usr/bin/rpmkeys", "--define", "_pkgverify_level all",
                                  "--define", "_pkgverify_flags 0x0", "--checksig", str(path)], fd)
        if negative_case is not None and record["name"] == SPECIMEN:
            verdicts = ["digests SIGNATURES NOT OK"]
            if negative_case == "tampered":
                verdicts += ["DIGESTS signatures NOT OK", "DIGESTS SIGNATURES NOT OK",
                             "DIGESTS NOT OK"]
            require(negative_case in NEGATIVE_CASES and checked.returncode == 1 and
                    checked.stdout.splitlines() in [[str(path) + ": " + v] for v in verdicts],
                    "Expected negative fixture not rejected by live RPM keyring")
            if negative_case != "tampered":
                verbose = inspect_native(["/usr/bin/rpmkeys", "--define", "_pkgverify_level all",
                                          "--define", "_pkgverify_flags 0x0", "--verbose",
                                          "--checksig", str(path)], fd)
                detail = verbose.stdout + "\n" + verbose.stderr
                missing = bool(re.search(r": NOKEY\s*$", detail, re.MULTILINE))
                unsigned = bool(re.search(r"signature:\s*NOTFOUND\s*$", detail,
                                          re.MULTILINE | re.IGNORECASE))
                require(verbose.returncode == 1 and
                        (missing if negative_case == "unapproved" else unsigned and not missing),
                        "Negative fixture signer classification differs")
        else:
            require(checked.returncode == 0 and checked.stdout.splitlines() ==
                    [str(path) + ": digests signatures OK"],
                    "Exact local RPM not verified by existing live keyring")


def plan_digest(plan):
    return hashlib.sha256(json.dumps(plan, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def require_pinned_apply_plan(payload, plan, before):
    require(payload.get("approved_plan_sha256") == P6_PLAN_SHA256 and
            payload["release"] == "45" and payload["architecture"] == "x86_64" and
            tuple(sorted(r["nevra"] for r in plan)) == P6_NEVRAS and
            plan_digest(plan) == P6_PLAN_SHA256 and
            not any(r["nevra"] in before[0] for r in plan),
            "Specimen apply is not the explicitly approved absent two-package plan")


def request_approval_document(payload, staged, before, result):
    """Bind explicit approval to normalized intent, exact verified bytes/reasons and pre-state."""
    names = validate_request(payload.get("request"))
    present, missing = requested_state(names, before[0], payload["architecture"])
    require(missing and result.get("request") == {
                "schema": 1, "operation": "ensure_present", "packages": names} and
            result.get("already_present") == present and result.get("missing") == missing and
            result.get("local_test_verified") is True and result.get("artifacts_verified") is True,
            "Request approval requires exact nonempty verified preview")
    plan = sorted((r for r, _, _ in staged), key=lambda r: r["nevra"])
    local_plan = result["local_test_plan"]
    require(result.get("plan") == plan and len(plan) == len(local_plan) > 0 and
            sorted(r["nevra"] for r in plan) == sorted(r["nevra"] for r in local_plan) and
            all(r["reason_matches"] is True and r["exact_local_file"] is True and
                type(r["reason"]) is int and re.fullmatch(r"[0-9a-f]{64}", r["sha256"])
                for r in local_plan), "Request approval exact artifact or reason coverage differs")
    return {"approval_schema": 1, "request": result["request"],
            "release": payload["release"], "architecture": payload["architecture"],
            "already_present": present, "missing": missing,
            "installed_state_sha256": plan_digest(before),
            "plan": plan, "local_test_plan": local_plan}


def request_approval_digest(payload, staged, before, result):
    return plan_digest(request_approval_document(payload, staged, before, result))


def require_request_approval(payload, staged, before, result):
    digest = request_approval_digest(payload, staged, before, result)
    result["approval_sha256"] = digest
    result["approval_required"] = True
    require(payload.get("approved_request_sha256") == digest,
            "Explicit approval does not match fresh verified request; preview again")


def expected_apply_snapshot(before, staged):
    return (sorted(before[0] + [record["nevra"] for record, _, _ in staged]),
            before[1], before[2])


def open_receipt_directory(*, create=False):
    """Walk only protected directories, using dirfds and never following symlinks."""
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC
    fd = os.open(RECEIPT_ANCHOR, flags)
    try:
        info = os.fstat(fd)
        require(info.st_uid == 0 and info.st_gid == 0 and not info.st_mode & 0o022,
                "Unsafe receipt storage anchor")
        for name in RECEIPT_COMPONENTS:
            try:
                child = os.open(name, flags, dir_fd=fd)
            except FileNotFoundError:
                if not create:
                    return None
                os.mkdir(name, mode=0o700, dir_fd=fd)
                os.fsync(fd)
                child = os.open(name, flags, dir_fd=fd)
            try:
                info = os.fstat(child)
                require(info.st_uid == 0 and info.st_gid == 0 and
                        stat.S_IMODE(info.st_mode) == 0o700, "Unsafe receipt directory ownership or mode")
            except BaseException:
                os.close(child)
                raise
            os.close(fd)
            fd = child
        answer, fd = fd, None
        return answer
    finally:
        if fd is not None:
            os.close(fd)


def receipt_write(fd, ident, phase, record):
    """Publish one immutable-by-convention file, with no overwrite and durable fsync."""
    require(re.fullmatch(r"[0-9a-f]{32}", ident) and phase in ("started", "finished"),
            "Invalid receipt identity")
    data = (json.dumps(record, sort_keys=True, separators=(",", ":")) + "\n").encode()
    require(len(data) <= MAX_RECEIPT_BYTES, "Receipt exceeds size boundary")
    final = ident + "." + phase + ".json"
    temporary = "." + ident + "." + phase + ".tmp"
    handle = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC,
                     0o600, dir_fd=fd)
    try:
        with os.fdopen(handle, "wb") as output:
            info = os.fstat(output.fileno())
            require(stat.S_ISREG(info.st_mode) and info.st_uid == 0 and info.st_gid == 0 and
                    stat.S_IMODE(info.st_mode) == 0o600 and info.st_nlink == 1,
                    "Unsafe receipt writer ownership or mode")
            output.write(data)
            output.flush()
            os.fsync(output.fileno())
        os.link(temporary, final, src_dir_fd=fd, dst_dir_fd=fd, follow_symlinks=False)
        os.unlink(temporary, dir_fd=fd)
        os.fsync(fd)
    finally:
        try:
            os.unlink(temporary, dir_fd=fd)
        except FileNotFoundError:
            pass
    return hashlib.sha256(data).hexdigest()


def receipt_read(fd, name):
    handle = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC | os.O_NONBLOCK, dir_fd=fd)
    with os.fdopen(handle, "rb") as source:
        info = os.fstat(source.fileno())
        require(stat.S_ISREG(info.st_mode) and info.st_uid == 0 and info.st_gid == 0 and
                stat.S_IMODE(info.st_mode) == 0o600 and info.st_nlink == 1 and
                0 < info.st_size <= MAX_RECEIPT_BYTES, "Unsafe receipt file")
        data = source.read(MAX_RECEIPT_BYTES + 1)
        require(len(data) == info.st_size, "Receipt size changed")
    return json.loads(data), hashlib.sha256(data).hexdigest()


def validate_receipt_document(document):
    require(type(document) is dict and set(document) == {
                "approval_schema", "request", "release", "architecture", "already_present",
                "missing", "installed_state_sha256", "plan", "local_test_plan"} and
            type(document["approval_schema"]) is int and document["approval_schema"] == 1,
            "Receipt approval document schema differs")
    names = validate_request(document["request"])
    present, missing = document["already_present"], document["missing"]
    require(type(present) is list and type(missing) is list and missing and
            sorted(present + missing) == names and
            re.fullmatch(r"[0-9a-f]{64}", document["installed_state_sha256"]),
            "Receipt requested root coverage differs")
    plan, local = document["plan"], document["local_test_plan"]
    require(type(plan) is list and type(local) is list and 0 < len(plan) == len(local) <= 100 and
            len({r["nevra"] for r in plan}) == len(plan) and
            sorted(r["nevra"] for r in plan) == sorted(r["nevra"] for r in local) and
            all(sum(r["name"] == name for r in plan) == 1 for name in missing) and
            all(r["action"] == "install" and r["repository"] in REPOSITORIES and
                r["publisher_fingerprints"] and
                all(FINGERPRINT.fullmatch(fp) for fp in r["publisher_fingerprints"]) and
                re.fullmatch(r"[0-9a-f]{64}", r["publisher_key_sha256"]) for r in plan) and
            all(r["action"] == "install" and r["reason_matches"] is True and
                r["exact_local_file"] is True and type(r["reason"]) is int and
                re.fullmatch(r"[0-9a-f]{64}", r["sha256"]) for r in local),
            "Receipt exact transaction evidence differs")


def receipt_inventory(fd, *, include_state_digests=False):
    """Structural local evidence audit, not tamper-proof logging or package adoption."""
    answer = {"storage_present": fd is not None, "completed": [], "unfinished": [],
              "failed": [], "invalid_count": 0}
    if fd is None:
        return answer
    entries = os.listdir(fd)
    require(len(entries) <= 10000, "Receipt inventory exceeds reviewed bound")
    pairs = {}
    for name in entries:
        match = re.fullmatch(r"([0-9a-f]{32})\.(started|finished)\.json", name)
        if match is None:
            answer["invalid_count"] += 1
            continue
        ident, phase = match.groups()
        try:
            value, digest = receipt_read(fd, name)
            require(type(value) is dict and value.get("schema") == 1 and
                    value.get("id") == ident and value.get("phase") == phase,
                    "Receipt envelope mismatch")
            pairs.setdefault(ident, {})[phase] = (value, digest)
        except (OSError, ValueError, PlanError, TypeError):
            answer["invalid_count"] += 1
    for ident, pair in sorted(pairs.items()):
        try:
            require("started" in pair, "Completion has no matching start")
            start, start_hash = pair["started"]
            document = start["approval_document"]
            validate_receipt_document(document)
            require(start["approval_sha256"] == plan_digest(document) and
                    re.fullmatch(r"[0-9a-f]{64}", start["expected_post_state_sha256"]),
                    "Receipt approval or expected state differs")
            if "finished" not in pair:
                answer["unfinished"].append(ident)
                continue
            finish, _ = pair["finished"]
            require(finish["started_sha256"] == start_hash, "Receipt start link differs")
            if finish["outcome"] == "not_verified":
                answer["failed"].append(ident)
                continue
            require(finish["outcome"] == "verified" and finish["native_apply_called"] is True and
                    finish["native_apply_success"] is True and finish["native_apply_result"] == 0 and
                    finish["installed_keys_unchanged"] is True and
                    finish["native_apply_transaction_problem_count"] == 0 and
                    finish["native_apply_signature_problem_count"] == 0 and
                    finish["installed_state_matches_plan"] is True and
                    finish["actual_state_sha256"] == start["expected_post_state_sha256"],
                    "Receipt completion evidence differs")
            answer["completed"].append({"id": ident, "approval_sha256": start["approval_sha256"],
                                        "installed_nevras": sorted(r["nevra"] for r in document["plan"])})
            if include_state_digests:
                answer["completed"][-1].update(
                    pre_state_sha256=document["installed_state_sha256"],
                    post_state_sha256=finish["actual_state_sha256"])
        except (KeyError, TypeError, ValueError, PlanError):
            answer["invalid_count"] += 1
    return answer


def receipt_time():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def audit_loginuid():
    try:
        value = Path("/proc/self/loginuid").read_text().strip()
        return int(value) if value.isdecimal() and int(value) < 4294967295 else None
    except OSError:
        return None


def begin_request_receipt(fd, payload, staged, before, result):
    audit = receipt_inventory(fd)
    require(not audit["invalid_count"] and not audit["unfinished"] and not audit["failed"],
            "Unresolved prior receipt evidence; investigate before any new apply")
    ident = secrets.token_hex(16)
    document = request_approval_document(payload, staged, before, result)
    start = {"schema": 1, "id": ident, "phase": "started", "time_utc": receipt_time(),
             "channel": "ansible_request_qualification", "audit_loginuid": audit_loginuid(),
             "effective_uid": os.geteuid(), "approval_document": document,
             "approval_sha256": result["approval_sha256"],
             "expected_post_state_sha256": plan_digest(expected_apply_snapshot(before, staged))}
    require(plan_digest(document) == result["approval_sha256"], "Receipt approval binding differs")
    digest = receipt_write(fd, ident, "started", start)
    result.update(receipt_id=ident, receipt_started=True)
    return ident, digest


def finish_request_receipt(fd, receipt, outcome, actual, result):
    ident, start_hash = receipt
    record = {"schema": 1, "id": ident, "phase": "finished", "time_utc": receipt_time(),
              "started_sha256": start_hash, "outcome": outcome,
              "actual_state_sha256": plan_digest(actual) if actual is not None else None}
    for field in ("native_apply_called", "native_apply_success", "native_apply_result",
                  "native_apply_transaction_problem_count", "native_apply_signature_problem_count",
                  "installed_state_matches_plan", "installed_keys_unchanged"):
        record[field] = result.get(field)
    receipt_write(fd, ident, "finished", record)
    result["receipt_completed"] = True


def reconcile_receipt_snapshot(completed, current):
    """Compare exact installed identities and recorded whole-state digests, not file integrity."""
    installed = set(current[0])
    recorded = {nevra for receipt in completed for nevra in receipt["installed_nevras"]}
    present = sorted(installed & recorded)
    absent = sorted(recorded - installed)
    digest = plan_digest(current)
    matching = sorted(r["id"] for r in completed if r["post_state_sha256"] == digest)
    post_digests = {r["post_state_sha256"] for r in completed}
    roots = sorted(r["id"] for r in completed if r["pre_state_sha256"] not in post_digests)
    warnings = []
    if not completed:
        warnings.append("No completed receipts; installed package provenance is unassessed.")
    elif not matching:
        warnings.append("Current package/key inventory differs from every completed receipt post-state; investigate out-of-band changes.")
    if absent:
        warnings.append("Previously recorded exact RPM identities are absent; removal or version change possible.")
    if len(roots) > 1:
        warnings.append("Receipt history has multiple unlinked starting states; investigate historical inventory changes.")
    return {"installed_identity_count": len(installed), "recorded_present": present,
            "recorded_absent": absent, "unattributed_identity_count": len(installed - recorded),
            "current_state_sha256": digest, "matching_receipt_ids": matching,
            "receipt_history_root_ids": roots, "warnings": warnings,
            "baseline_adopted": False, "installed_file_integrity_verified": False,
            "manual_installation_attributed": False}


def audit_receipts(*, reconcile=False):
    report = {"verified": False, "authorization": "closed", "stage": "receipt inventory"}
    lock = directory = None
    try:
        require(os.geteuid() == 0, "Root required for protected receipt inspection")
        # Read only: if lock is absent, no writer can be assumed; refuse rather
        # than create it in an inventory command.
        lock = os.open(LOCK, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC)
        info = os.fstat(lock)
        require(stat.S_ISREG(info.st_mode) and info.st_uid == 0 and info.st_nlink == 1 and
                not info.st_mode & 0o022, "Unsafe maintenance lock")
        fcntl.flock(lock, fcntl.LOCK_SH | fcntl.LOCK_NB)
        directory = open_receipt_directory()
        report.update(receipt_inventory(directory, include_state_digests=reconcile))
        structurally_valid = not (report["invalid_count"] or report["unfinished"] or report["failed"])
        if reconcile and structurally_valid:
            report["stage"] = "reconcile installed inventory"
            before = snapshot(lock)
            comparison = reconcile_receipt_snapshot(report["completed"], before)
            require(snapshot(lock) == before, "Installed state changed during reconciliation; retry inspection")
            report["reconciliation"] = comparison
        report["verified"] = structurally_valid
        report["stage"] = "complete"
    except (OSError, PlanError, ValueError) as exc:
        report["error"] = str(exc) if isinstance(exc, PlanError) else type(exc).__name__
    finally:
        if directory is not None:
            os.close(directory)
        if lock is not None:
            os.close(lock)
    return report


def apply_exact_tested_specimen(payload, base, local, conf, settings, base_api, repo_api,
                                transaction_api, staged, before, fd, result):
    """Consume the narrow pinned specimen permission while still under both locks."""
    plan = sorted((r for r, _, _ in staged), key=lambda r: r["nevra"])
    require_pinned_apply_plan(payload, plan, before)
    apply_tested_transaction(payload, base, local, conf, settings, base_api, repo_api,
                             transaction_api, staged, before, fd, result, scope="specimen")


def apply_tested_transaction(payload, base, local, conf, settings, base_api, repo_api,
                             transaction_api, staged, before, fd, result, *, scope):
    """Shared exact-tested native run; callers must satisfy their own explicit scope."""
    require(scope in ("specimen", "request"), "Unknown apply scope")
    if scope == "request":
        require(result.get("request_mode") == "apply", "Request preview may not apply")
        require_request_approval(payload, staged, before, result)
    else:
        require_pinned_apply_plan(payload, sorted((r for r, _, _ in staged), key=lambda r: r["nevra"]), before)
    require(result.get("local_test_verified") is True and
            result.get("native_transaction_test_success") is True and
            result.get("artifacts_verified") is True and
            result.get("module_witness_build_reviewed") is True and
            not result.get("native_apply_called"), "Positive local test not established")
    result["stage"] = "revalidate exact tested transaction immediately before apply"
    require(snapshot(fd) == before, "Installed state changed before apply")
    previous = result["local_test_plan"]
    validate_local_test_plan(local, base, base_api, repo_api, transaction_api, staged, result)
    require(result["local_test_plan"] == previous, "Exact tested transaction plan changed")
    if scope == "request":
        require_request_approval(payload, staged, before, result)
    require_live_artifacts(staged, fd)
    require(list(conf.tsflags) == ["test"] and
            all(getattr(conf, name) == value for name, value in settings.items()) and
            conf.pkg_gpgcheck and conf.localpkg_gpgcheck and conf.installroot == "/" and
            not current_available(base, repo_api), "Tested settings changed before apply")
    # The only intentional change to the tested native Base: remove test-only
    # flags for this one explicit invocation. Never set a signature bypass.
    receipt_fd = receipt = None
    try:
        conf.tsflags = []
        require(not list(conf.tsflags) and
                all(getattr(conf, name) == value for name, value in settings.items()) and
                conf.pkg_gpgcheck and conf.localpkg_gpgcheck and conf.installroot == "/" and
                not current_available(base, repo_api), "Effective specimen apply policy differs")
        result["apply_flags"] = list(conf.tsflags)
        result["apply_available_repositories"] = []
        if scope == "request":
            result["stage"] = "persist protected approved request receipt before native apply"
            result["receipt_storage_touched"] = True
            receipt_fd = open_receipt_directory(create=True)
            receipt = begin_request_receipt(receipt_fd, payload, staged, before, result)
        result["stage"] = "execute exact authorised " + scope + " transaction"
        result["native_apply_called"] = True
        outcome = local.run()
        result["native_apply_result"] = outcome if type(outcome) is int else None
        result["native_apply_success"] = outcome == base_api.Transaction.TransactionRunResult_SUCCESS
        result["native_apply_transaction_problem_count"] = action_count(local.get_transaction_problems())
        result["native_apply_signature_problem_count"] = action_count(local.get_gpg_signature_problems())
        result["stage"] = "verify actual installed state against approved plan"
        after = snapshot(fd)
        expected = expected_apply_snapshot(before, staged)
        result["installed_state_unchanged"] = after == before
        result["installed_state_matches_plan"] = after == expected
        result["installed_keys_unchanged"] = after[1:] == before[1:]
        result["installed_" + scope + "_nevras"] = sorted(r["nevra"] for r, _, _ in staged
                                                    if r["nevra"] in after[0])
        require(result["native_apply_success"] is True and
                result["native_apply_transaction_problem_count"] == 0 and
                result["native_apply_signature_problem_count"] == 0 and
                result["installed_state_matches_plan"] is True,
                "Actual transaction outcome differs; inspect state before any retry")
        require_live_artifacts(staged, fd)
        if receipt is not None:
            result["stage"] = "persist verified request completion"
            finish_request_receipt(receipt_fd, receipt, "verified", after, result)
        result[scope + "_apply_verified"] = True
    except BaseException:
        if receipt is not None and not result.get("receipt_completed"):
            try:
                try:
                    actual = snapshot(fd)
                except Exception:
                    actual = None
                finish_request_receipt(receipt_fd, receipt, "not_verified", actual, result)
            except Exception:
                result["receipt_completion_failed"] = True
        raise
    finally:
        if receipt_fd is not None:
            os.close(receipt_fd)
        conf.tsflags = ["test"]


def qualify_local_transaction(payload, root, staged, before, fd, result, *, negative_case=None, apply=False,
                              requested=(SPECIMEN,), request_mode=None):
    """Fresh local-only Base and write lock; explicit separate apply scopes only."""
    import libdnf5.base as base_api
    import libdnf5.repo as repo_api
    import libdnf5.transaction as transaction_api
    import libdnf5.utils as utils_api

    require(negative_case is None or negative_case in NEGATIVE_CASES, "Unknown negative case")
    require(not apply or (negative_case is None and tuple(requested) == (SPECIMEN,)),
            "Only pinned positive specimen may enter apply path")
    require(negative_case is None or tuple(requested) == (SPECIMEN,), "Negative control requires specimen")
    require(request_mode in (None, "preview", "apply") and
            (request_mode is None or (negative_case is None and not apply)),
            "Generic request cannot combine with specimen qualification")
    require(result.get("module_witness_build_reviewed") is True and
            (result.get("artifacts_verified") is True if negative_case is None else
             result.get("original_artifacts_verified") is True) and staged,
            "Local transaction test requires reviewed build and verified staged artifacts")
    result["stage"] = "compare live state before native local test"
    require(snapshot(fd) == before, "Installed state changed between plan and local test")
    paths = []
    for record, path, _ in staged:
        require(path.is_absolute() and path.parent.parent == root and path.suffix == ".rpm",
                "Invalid local test artifact path")
        artifact_digests(path, record)
        paths.append(str(path))
    require(len(set(paths)) == len(paths), "Duplicate local test artifact path")

    result["stage"] = "configure local-only native test"
    base = base_api.Base()
    base.load_config()
    conf = base.get_config()
    require(conf.installroot == "/" and conf.pkg_gpgcheck and conf.localpkg_gpgcheck and
            not list(conf.tsflags) and not conf.skip_system_repo_lock,
            "Existing global signature or transaction policy differs")
    settings = {"plugins": False, "cacheonly": "all", "assumeyes": False, "assumeno": True,
                "auto_import_local_keys": False, "skip_unavailable": False, "skip_broken": False,
                "allow_downgrade": False, "skip_system_repo_lock": False,
                "cachedir": str(root / "local-test-cache")}
    for name, value in settings.items():
        setattr(conf, name, value)
    conf.tsflags = ["test"]
    base.setup()
    require(all(getattr(conf, name) == value for name, value in settings.items()) and
            list(conf.tsflags) == ["test"] and conf.pkg_gpgcheck and conf.localpkg_gpgcheck and
            conf.installroot == "/" and base.get_vars().get_value("releasever") == payload["release"] and
            base.get_vars().get_value("arch") == payload["architecture"],
            "Effective local test configuration differs")
    sack = base.get_repo_sack()
    # Deliberately do not create any configured/remote repos.
    require(not current_available(base, repo_api), "Available repositories present in local test")
    result["stage"] = "native system repository write lock for test"
    require(base.lock_system_repo(utils_api.LockAccess_WRITE, utils_api.LockBlocking_NON_BLOCKING),
            "Native write lock unavailable for local transaction test")
    try:
        result["native_test_write_lock_acquired"] = True
        require(snapshot(fd) == before, "Installed state changed before locked local test")
        require_live_artifacts(staged, fd, negative_case)
        result["stage"] = "load installed state and exact local RPMs"
        sack.load_repos(repo_api.Repo.Type_SYSTEM)
        # Paths are absolute private files, never URLs. Ignore the binding's
        # map response; validate exact package objects in the resolved goal.
        sack.add_cmdline_packages(paths, True)
        require(sack.has_cmdline_repo() and not current_available(base, repo_api),
                "Unexpected local test repository state")
        goal = base_api.Goal(base)
        goal.set_allow_erasing(False)
        require(not goal.get_allow_erasing(), "Local solver allows erasing")
        # Request only original missing roots, never promote dependencies.
        for name in requested:
            goal.add_rpm_install(name)
        local = goal.resolve()
        result["stage"] = "validate exact local transaction"
        validate_local_test_plan(local, base, base_api, repo_api, transaction_api, staged, result)
        require(not current_available(base, repo_api) and list(conf.tsflags) == ["test"] and
                conf.pkg_gpgcheck and conf.localpkg_gpgcheck and not conf.auto_import_local_keys and
                not conf.plugins and conf.cacheonly == "all",
                "Local test signature or test-only configuration changed")
        result["local_test_available_repositories"] = []
        result["local_test_flags"] = list(conf.tsflags)
        require(snapshot(fd) == before, "Installed state changed before transaction test")
        require_live_artifacts(staged, fd, negative_case)
        result["stage"] = "execute native RPM transaction TEST ONLY"
        result["native_transaction_test_called"] = True
        outcome = local.test()
        result["native_transaction_test_success"] = (
            outcome == base_api.Transaction.TransactionRunResult_SUCCESS)
        result["native_transaction_test_result"] = outcome if type(outcome) is int else None
        result["native_transaction_problem_count"] = action_count(local.get_transaction_problems())
        signature_problems = local.get_gpg_signature_problems()
        result["native_signature_problem_count"] = action_count(signature_problems)
        if negative_case is None:
            require(result["native_transaction_test_success"] is True and
                    result["native_transaction_problem_count"] == 0 and
                    result["native_signature_problem_count"] == 0,
                    "Native transaction test did not establish success without signature problems")
        else:
            rejected_paths = [str(path) for record, path, _ in staged if record["name"] == SPECIMEN]
            require(len(rejected_paths) == 1 and
                    outcome == base_api.Transaction.TransactionRunResult_ERROR_GPG_CHECK and
                    result["native_transaction_test_success"] is False and
                    result["native_transaction_problem_count"] == 0 and
                    result["native_signature_problem_count"] == 1 and
                    all("OpenPGP check for package " in problem and
                        ("(" + rejected_paths[0] + ")") in problem for problem in signature_problems),
                    "Native test did not establish exact negative signature rejection")
            result["native_signature_rejection_verified"] = True
        result["stage"] = "verify unchanged live state after transaction test"
        require(snapshot(fd) == before, "Installed package or key identity changed in local test")
        require_live_artifacts(staged, fd, negative_case)
        result["local_test_verified" if negative_case is None else "negative_test_verified"] = True
        if apply:
            apply_exact_tested_specimen(payload, base, local, conf, settings, base_api, repo_api,
                                        transaction_api, staged, before, fd, result)
        if request_mode is not None:
            result["approval_sha256"] = request_approval_digest(payload, staged, before, result)
            result["approval_required"] = True
            if request_mode == "apply":
                apply_tested_transaction(payload, base, local, conf, settings, base_api, repo_api,
                                         transaction_api, staged, before, fd, result, scope="request")
    finally:
        base.unlock_system_repo()


def qualify_negative_transactions(payload, root, staged, before, fd, result):
    """Test deliberate invalid copies only; never mark them trusted artifacts."""
    result["stage"] = "bind negative fixtures to original verified specimen"
    bundle = payload["negative_fixtures"]
    require(set(bundle) == {"positive", *NEGATIVE_CASES}, "Incomplete negative specimen bundle")
    signer = payload["unapproved_fingerprint"]
    require(isinstance(signer, str) and FINGERPRINT.fullmatch(signer) and
            signer not in before[2] and signer not in payload["allowed_fingerprints"],
            "Negative control signer not demonstrably unapproved")
    specimens = [(record, path, reason) for record, path, reason in staged
                 if record["name"] == SPECIMEN]
    require(len(specimens) == 1, "Expected exactly one original specimen")
    record, path, reason = specimens[0]
    data = {}
    for case, entry in bundle.items():
        require(entry["name"] == path.name, "Negative bundle filename differs")
        value = base64.b64decode(entry["data"], validate=True)
        require(0 < len(value) <= 32 * 1024 * 1024 and
                hashlib.sha256(value).hexdigest() == entry["sha256"],
                "Negative specimen digest or size differs")
        data[case] = value
    require(data["positive"] == path.read_bytes() and
            len({entry["sha256"] for entry in bundle.values()}) == 4,
            "Negative controls do not match exact original or are not distinct")
    require(data["tampered"] == data["positive"][:-1] +
            bytes([data["positive"][-1] ^ 1]), "Tampered control not exact payload change")
    result["negative_results"] = {}
    for case in NEGATIVE_CASES:
        result["stage"] = "native negative test: " + case
        directory = root / ("negative-" + case)
        directory.mkdir(mode=0o700)
        candidate = directory / path.name
        candidate.write_bytes(data[case])
        candidate.chmod(0o600)
        modified = dict(record, metadata_checksum_algorithm="sha256",
                        metadata_checksum=bundle[case]["sha256"], download_size=len(data[case]))
        # This checksum describes intentionally invalid bytes, NOT repository trust.
        case_staged = [(modified, candidate, reason) if r["name"] == SPECIMEN
                       else (r, p, why) for r, p, why in staged]
        evidence = {"original_artifacts_verified": result["artifacts_verified"],
                    "module_witness_build_reviewed": result["module_witness_build_reviewed"]}
        result["negative_results"][case] = evidence
        qualify_local_transaction(payload, root, case_staged, before, fd, evidence, negative_case=case)
        require(evidence.get("negative_test_verified") is True and
                evidence.get("native_signature_rejection_verified") is True,
                "Negative native test incomplete")
        # Compact successful case reports. Keep detailed safe evidence on failure.
        result["negative_results"][case] = {
            key: evidence[key] for key in ("negative_test_verified",
                "native_signature_rejection_verified", "native_transaction_test_called",
                "native_transaction_test_success", "native_transaction_test_result",
                "native_signature_problem_count", "native_transaction_problem_count",
                "native_test_write_lock_acquired", "local_test_available_repositories", "local_test_flags")
        }
    require_live_artifacts(staged, fd)
    result["negative_controls_verified"] = True


def resolve(payload, bindings, result, *, module_witness_build=False, artifact_context=None,
            requested=(SPECIMEN,)):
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
        if not requested:
            # Ensure-present no-op: no repository metadata load, solver job,
            # acquisition or transaction call. Still validate config and lock.
            result["repositories"] = sorted(bindings)
            return []
        result["stage"] = "load cached metadata"
        sack.load_repos()
        require({r.get_id() for r in current_available(base, repo_api) if r.is_enabled()}
                == set(bindings), "Repository set changed after loading cache")
        result["stage"] = "resolve install-only plan"
        goal = base_api.Goal(base)
        goal.set_allow_erasing(False)
        require(not goal.get_allow_erasing(), "Solver allows erasing")
        for name in requested:
            goal.add_rpm_install(name)
        transaction = goal.resolve()
        result["stage"] = "validate package identities"
        def witness():
            result["stage"] = "same-Base native module witness"
            verify_module_witness(base, base_api, result)

        plan = records(transaction, transaction_api.TransactionItemAction_INSTALL,
                       base_api.GoalProblem_NO_PROBLEM, bindings, result,
                       module_witness=witness if module_witness_build else None, requested=requested,
                       architecture=payload["architecture"])
        result["repositories"] = sorted(bindings)
        if artifact_context is not None:
            root, fd, staged = artifact_context
            # In this candidate path, keep the exact native transaction in
            # scope until every private artifact has been verified.
            artifacts = acquire_exact_artifacts(base, repo_api, transaction, plan, bindings, root, fd, result)
            if staged is not None:
                reasons = {item.get_package().get_full_nevra(): item.get_reason()
                           for item in transaction.get_transaction_packages()}
                staged.extend((record, path, reasons[record["nevra"]]) for record, path in artifacts)
        return plan
    finally:
        base.unlock_system_repo()


def probe(payload, *, acquire=False, test=False, negative=False, apply=False, preview=False,
          request_apply=False):
    result = {"verified": False, "authorization": "closed", "stage": "initialisation",
              "specimen": SPECIMEN, "metadata_only": not acquire, "lock_acquired": False,
              "native_lock_acquired": False, "installed_state_unchanged": False}
    fd = None
    before = None
    try:
        general = preview or request_apply
        require(not general or (acquire and test and not apply and not negative and
                                not (preview and request_apply)),
                "General request requires separate preview or approved apply")
        if general:
            requested = validate_request(payload.get("request"))
            result.pop("specimen")
            result.update(request={"schema": 1, "operation": "ensure_present", "packages": requested},
                          request_mode="apply" if request_apply else "preview", native_transaction_test_called=False,
                          native_apply_called=False, no_op=False)
        require(not apply or (test and acquire and not negative and
                payload.get("approved_plan_sha256") == P6_PLAN_SHA256),
                "Explicit pinned specimen apply approval required")
        require(not negative or (test and acquire), "Negative qualification requires positive test")
        require(not test or acquire, "Local transaction test requires artifact qualification")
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
        if general:
            present, missing = requested_state(requested, before[0], payload["architecture"])
            result.update(already_present=present, missing=missing, no_op=not missing,
                          existing_package_provenance_assessed=False)
        else:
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
            options = {"module_witness_build": witness_build}
            staged = [] if test else None
            if general:
                options["requested"] = missing
            no_op = general and not missing
            if acquire and not no_op:
                options["artifact_context"] = (Path(directory), fd, staged)
            plan = resolve(payload, bindings, result, **options)
            require(not acquire or no_op or result.get("artifacts_verified") is True,
                    "Artifact verification not complete")
            if no_op:
                require(plan == [], "No-op unexpectedly produced a package plan")
                result.update(metadata_only=True, artifact_count=0, artifacts=[], artifacts_verified=False,
                              local_test_verified=False, approval_required=False, approval_sha256=None)
            result["plan"] = plan
            result["plan_sha256"] = plan_digest(plan)
            if apply:
                require_pinned_apply_plan(payload, plan, before)
            if test and not no_op:
                test_options = {"apply": apply}
                if general:
                    test_options.update(requested=missing, request_mode=result["request_mode"])
                qualify_local_transaction(payload, Path(directory), staged, before, fd, result, **test_options)
                require(result.get("local_test_verified") is True, "Local transaction test incomplete")
                if negative:
                    qualify_negative_transactions(payload, Path(directory), staged, before, fd, result)
        result["stage"] = "compare live state"
        if apply or (request_apply and not no_op):
            scope = "specimen" if apply else "request"
            require(result.get(scope + "_apply_verified") is True and
                    snapshot(fd) == expected_apply_snapshot(before, staged),
                    "Post-apply state differs; inspect before retry")
        else:
            require(snapshot(fd) == before, "Installed package or key listing changed")
            result["installed_state_unchanged"] = True
            if general and no_op:
                result.update(installed_keys_unchanged=True, installed_state_matches_plan=True)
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
    args = sys.argv[1:]
    if args == ["--audit-receipts"]:
        print(json.dumps(audit_receipts()))
    elif args == ["--reconcile-receipts"]:
        print(json.dumps(audit_receipts(reconcile=True)))
    elif args == ["--validate-request"]:
        try:
            print(json.dumps({"valid": True, "packages": validate_request(json.load(sys.stdin))}))
        except (PlanError, ValueError):
            print(json.dumps({"valid": False, "error": "Invalid package intent; literal names and schema 1 required"}))
    else:
        if args not in ([], ["--plan-only"], ["--qualify-artifacts"], ["--qualify-install-test"],
                        ["--qualify-negative-test"], ["--apply-specimen"], ["--preview-request"], ["--apply-request"]):
            sys.exit("Unsupported qualification mode")
        print(json.dumps(probe(json.load(sys.stdin),
                               acquire=args in (["--qualify-artifacts"], ["--qualify-install-test"],
                                                ["--qualify-negative-test"], ["--apply-specimen"], ["--preview-request"], ["--apply-request"]),
                               test=args in (["--qualify-install-test"], ["--qualify-negative-test"],
                                             ["--apply-specimen"], ["--preview-request"], ["--apply-request"]),
                               negative=args == ["--qualify-negative-test"],
                               apply=args == ["--apply-specimen"],
                               preview=args == ["--preview-request"],
                               request_apply=args == ["--apply-request"])))
