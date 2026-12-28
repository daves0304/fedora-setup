"""Read-only capability discovery for the candidate Fedora RPM provider.

No repository loading, package download, key import or transaction API call.
Private temporary GnuPG inspection state is removed on normal completion.
"""
import importlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile

DNF = "/usr/bin/dnf5"
RPM = "/usr/bin/rpm"
RPMKEYS = "/usr/bin/rpmkeys"
GPG = "/usr/bin/gpg"
FINGERPRINT = re.compile(r"[0-9a-f]{40}")
SURFACE = {
    "libdnf5.base": {
        "Base": ("load_config", "setup", "get_config", "get_repo_sack", "lock_system_repo",
                 "unlock_system_repo"),
        "Goal": ("add_rpm_install", "resolve", "set_allow_erasing"),
        "Transaction": ("get_problems", "get_transaction_packages", "download",
                        "check_gpg_signatures", "test", "run"),
    },
    "libdnf5.repo": {
        "RepoSack": ("create_repos_from_system_configuration", "load_repos"),
        "Repo": ("get_id", "is_enabled", "disable", "get_config"),
    },
    "libdnf5.rpm": {
        "Package": ("get_full_nevra", "get_repo_id", "get_checksum", "get_package_path",
                    "is_pkg_gpgcheck_enabled"),
    },
}


def run(args, data=None):
    return subprocess.run(args, input=data, capture_output=True, text=True,
                          timeout=30, env={"PATH": "/usr/bin:/usr/sbin", "LC_ALL": "C"})


def read_version(tool, pattern):
    result = run([tool, "--version"])
    if result.returncode != 0:
        raise ValueError("version query failed")
    matches = re.findall(pattern, result.stdout, re.MULTILINE)
    if len(matches) != 1:
        raise ValueError("unrecognised version output")
    return matches[0]


def fingerprints_from_gpg(output):
    result = []
    primary = False
    for line in output.splitlines():
        fields = line.split(":")
        if fields[0] in ("pub", "sub"):
            if primary:
                raise ValueError("missing primary fingerprint")
            primary = fields[0] == "pub"
        elif fields[0] == "fpr" and primary:
            if len(fields) < 10 or not FINGERPRINT.fullmatch(fields[9].lower()):
                raise ValueError("invalid primary fingerprint")
            result.append(fields[9].lower())
            primary = False
    if primary or not result or len(set(result)) != len(result):
        raise ValueError("missing or ambiguous primary fingerprint")
    return set(result)


def inspect_release_key(source):
    if not isinstance(source, str) or not source.startswith("file:///"):
        raise ValueError("bootstrap release key must be local")
    path = Path(source[7:])
    if not path.is_file():
        raise ValueError("local release key unavailable")
    with path.open("rb") as handle:
        data = handle.read(1048577)
    if not data or len(data) > 1048576:
        raise ValueError("invalid key size")
    with tempfile.TemporaryDirectory(prefix="fedora-provider-") as home:
        result = subprocess.run(
            [GPG, "--homedir", home, "--no-options", "--batch", "--no-tty",
             "--with-colons", "--show-keys"],
            input=data, capture_output=True, timeout=30,
            env={"PATH": "/usr/bin:/usr/sbin", "LC_ALL": "C"})
    if result.returncode:
        raise ValueError("release key inspection failed")
    return fingerprints_from_gpg(result.stdout.decode("utf-8"))


def installed_keys():
    # Avoid querying rpmkeys against an empty/uninitialised keyring.
    query = run([RPM, "-q", "gpg-pubkey"])
    if query.returncode != 0:
        raise ValueError("installed RPM public keys unavailable")
    listing = run([RPMKEYS, "--list"])
    if listing.returncode:
        raise ValueError("RPM key list unavailable")
    keys = set()
    for line in listing.stdout.splitlines():
        if not line.strip():
            continue
        first = line.split()[0].lower()
        if not FINGERPRINT.fullmatch(first):
            raise ValueError("unsupported RPM key listing")
        keys.add(first)
    if not keys:
        raise ValueError("no installed RPM public keys")
    return keys


def check_bindings(errors, qualification):
    for module, classes in SURFACE.items():
        try:
            loaded = importlib.import_module(module)
        except (ImportError, OSError):
            errors.append("missing or unloadable " + module)
            continue
        for name, methods in classes.items():
            cls = getattr(loaded, name, None)
            missing = [method for method in methods if not callable(getattr(cls, method, None))]
            if missing:
                errors.append("incompatible " + module + "." + name + ": " + ", ".join(missing))
    try:
        rpm = importlib.import_module("rpm")
        required = ["TransactionSet"] + (["addSign", "delSign", "addMacro"] if qualification else [])
        missing = [name for name in required if not callable(getattr(rpm, name, None))]
        if missing:
            errors.append("incompatible rpm bindings: " + ", ".join(missing))
    except (ImportError, OSError):
        errors.append("missing or unloadable rpm bindings")


def preflight(policy):
    errors = []
    observed = {}
    profile = policy.get("profile")
    result = {"profile": profile, "ready": False, "observed": observed,
              "blockers": errors, "authorization": "closed"}
    if profile not in ("runtime", "qualification"):
        errors.append("unsupported capability profile")
        return result
    if policy.get("distribution") != "Fedora":
        errors.append("unsupported distribution")
        return result
    versions = policy.get("versions")
    architecture = policy.get("architecture")
    if (not isinstance(versions, dict)
            or not isinstance(versions.get("architectures"), list)
            or architecture not in versions["architectures"]
            or not all(isinstance(versions.get(k), list) and versions[k]
                       and all(isinstance(v, str) and re.fullmatch(r"[0-9]+(?:\.[0-9]+)+", v)
                               for v in versions[k])
                       for k in ("dnf", "rpm"))):
        errors.append("release/architecture has no reviewed provider version policy")
        return result
    try:
        if not os.path.samefile(policy.get("interpreter", ""), "/usr/bin/python3"):
            errors.append("target Ansible interpreter is not the system Python")
    except (OSError, TypeError):
        errors.append("target system Python unavailable or unidentified")
    observed["python"] = ".".join(str(x) for x in sys.version_info[:3])
    if sys.version_info.major != 3:
        errors.append("unsupported system Python")

    tools = [DNF, "/usr/bin/dnf", RPM, RPMKEYS, GPG]
    if profile == "qualification":
        tools.append("/usr/bin/yum")
    available = {p for p in tools if os.path.isfile(p) and os.access(p, os.X_OK)}
    for path in sorted(set(tools) - available):
        errors.append("missing executable " + path)
    for alias in ("/usr/bin/dnf", "/usr/bin/yum"):
        if alias in available and DNF in available:
            try:
                if not os.path.samefile(alias, DNF):
                    errors.append("unreviewed native frontend " + alias)
            except OSError:
                errors.append("cannot identify native frontend " + alias)
    for label, tool, regex, allowed in (
        ("dnf", DNF, r"^dnf5 version ([0-9.]+)$", versions["dnf"]),
        ("libdnf5", DNF, r"^libdnf5 version ([0-9.]+)$", versions["dnf"]),
        ("rpm", RPM, r"^RPM version ([0-9.]+)$", versions["rpm"]),
        ("rpmkeys", RPMKEYS, r"^RPM version ([0-9.]+)$", versions["rpm"]),
        ("gpg", GPG, r"^gpg \(GnuPG\) ([0-9.]+)$", None),
    ):
        if tool not in available:
            continue
        try:
            value = read_version(tool, regex)
            observed[label] = value
            if allowed is not None and value not in allowed:
                errors.append("unreviewed " + label + " version " + value)
        except (OSError, ValueError, subprocess.SubprocessError):
            errors.append("cannot establish " + label + " version")
    if observed.get("dnf") != observed.get("libdnf5"):
        errors.append("DNF and libdnf5 version mismatch")

    check_bindings(errors, profile == "qualification")
    fingerprints = policy.get("release_fingerprints")
    if (not isinstance(fingerprints, list) or not fingerprints
            or any(not isinstance(f, str) or not FINGERPRINT.fullmatch(f)
                   for f in fingerprints) or len(set(fingerprints)) != len(fingerprints)):
        errors.append("missing or invalid independent release fingerprint policy")
    else:
        expected = set(fingerprints)
        if GPG in available:
            try:
                if inspect_release_key(policy.get("release_key_source")) != expected:
                    errors.append("local release key does not match fingerprint policy")
            except (OSError, ValueError, subprocess.SubprocessError):
                errors.append("local release key could not be inspected")
        if RPM in available and RPMKEYS in available:
            try:
                if not expected.intersection(installed_keys()):
                    errors.append("no installed approved release key")
            except (OSError, ValueError, subprocess.SubprocessError):
                errors.append("installed RPM release key unavailable")
    result["ready"] = not errors
    return result


if __name__ == "__main__":
    try:
        answer = preflight(json.load(sys.stdin))
    except Exception:
        # Do not expose raw config, paths from input, or key material on failure.
        answer = {"ready": False, "authorization": "closed",
                  "blockers": ["capability discovery failed unexpectedly"]}
    print(json.dumps(answer))
