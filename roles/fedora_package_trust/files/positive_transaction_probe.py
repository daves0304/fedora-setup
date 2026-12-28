"""Root-only, positive and negative local-RPM transaction TESTS; no installation mode."""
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
DNF_TOOLS = ("/usr/bin/dnf", "/usr/bin/yum")
NEGATIVE_CASES = ("unsigned", "unapproved", "tampered")


class ProbeError(Exception):
    pass


def require(condition, message):
    if not condition:
        raise ProbeError(message)


def run(args, fd, timeout=120):
    # The native command inherits the held lock's open file description.
    return subprocess.run(args, capture_output=True, text=True, timeout=timeout,
                          env=dict(os.environ, LC_ALL="C"), pass_fds=(fd,))


def key_listing(result):
    require(result.returncode == 0, "Live key listing failed")
    fingerprints = []
    for line in result.stdout.splitlines():
        match = re.fullmatch(r"([0-9a-fA-F]{40}) .+ public key", line)
        require(match is not None, "Unexpected live key listing format")
        fingerprints.append(match.group(1).lower())
    return sorted(fingerprints)


def snapshot(fd):
    packages = run(["/usr/bin/rpm", "-qa"], fd)
    require(packages.returncode == 0 and bool(packages.stdout.strip()),
            "Installed package inventory unavailable")
    keys = run(["/usr/bin/rpmkeys", "--list"], fd)
    fingerprints = key_listing(keys)
    return sorted(packages.stdout.splitlines()), sorted(keys.stdout.splitlines()), fingerprints


def fixture_bytes(fixture):
    require(re.fullmatch(r"hello-[A-Za-z0-9_.+-]+\.rpm", fixture["name"]) is not None,
            "Unexpected specimen name")
    data = base64.b64decode(fixture["data"], validate=True)
    require(0 < len(data) <= 32 * 1024 * 1024 and
            hashlib.sha256(data).hexdigest() == fixture["sha256"],
            "Specimen digest or length mismatch")
    return data


def dnf_args(executable):
    require(executable in DNF_TOOLS, "Unsupported DNF entry point")
    return [executable, "--disable-repo=*", "--setopt=tsflags=test", "--assumeyes"]


def rpm_test_args(path):
    return ["/usr/bin/rpm", "--test", "--install", "--verbose", str(path)]


def no_enabled_repositories(result):
    if result.returncode != 0:
        return False
    lines = [" ".join(line.split()) for line in result.stdout.splitlines() if line.strip()]
    return lines in ([], ["No repositories available"], ["repo id repo name"])


def native_policy(fd):
    result = run(["/usr/bin/rpm", "--eval",
                  "%{_pkgverify_level}\n%{_pkgverify_flags}\n%{_vsflags_install}"], fd)
    require(result.returncode == 0 and result.stdout.splitlines() ==
            ["all", "0x20100", "0xf0000"],
            "Native RPM verification policy differs from discovered baseline")



def negative_verdict(outcome):
    """A failure code alone is not cryptographic rejection evidence."""
    if not 0 < outcome.returncode < 255:
        return "unrecognised"
    detail = outcome.stdout + "\n" + outcome.stderr
    if re.search(r"(?i)\b(?:digest|checksum)\b[^\n]*(?:\bBAD\b|mismatch|fail|invalid|not match)", detail):
        return "digest_rejected"
    if re.search(r"(?i)\b(?:NOKEY|NOTTRUSTED)\b|\b(?:no|missing) (?:gpg |pgp |openpgp )?signature\b|"
                 r"\bnot signed\b|\b(?:gpg|pgp) check (?:failed|failure)\b|"
                 r"\bsignature\b[^\n]*(?:\bBAD\b|\bNOTFOUND\b|fail|invalid|not trusted|not found|not present|missing|not verified)|"
                 r"\bpublic key\b[^\n]*(?:not installed|not found|not available|missing)", detail):
        return "signature_rejected"
    return "unrecognised"


def root_negative_check(path, case, fd):
    """Crosscheck the exact root-owned specimen with native verification first."""
    checked = run(["/usr/bin/rpmkeys", "--checksig", str(path)], fd)
    prefix = str(path) + ": "
    value = checked.stdout.strip()
    if checked.returncode != 1 or not value.startswith(prefix):
        return False
    verdict = value[len(prefix):]
    if case in ("unsigned", "unapproved"):
        return verdict == "digests SIGNATURES NOT OK"
    return verdict in ("DIGESTS signatures NOT OK", "DIGESTS SIGNATURES NOT OK", "DIGESTS NOT OK",
                       "digests SIGNATURES NOT OK")


def verify_dnf_boundary(args, fd):
    config = run(args + ["--dump-main-config"], fd)
    lines = config.stdout.splitlines()
    require(config.returncode == 0 and all(line in lines for line in
            ("pkg_gpgcheck = 1", "localpkg_gpgcheck = 1", "tsflags = test")),
            "Effective DNF test/signature settings not verified")
    require(no_enabled_repositories(run(args + ["repolist", "--enabled"], fd)),
            "Enabled repository set not empty")


def probe(payload):
    result = {"verified": False, "stage": "initialisation", "tools": {}}
    fd = None
    before = None
    try:
        require(os.geteuid() == 0, "Root required for native transaction tests")
        fixture = payload["fixture"]
        data = fixture_bytes(fixture)
        negatives = payload.get("negatives")
        negative_data = {}
        if negatives is not None:
            require(set(negatives) == set(NEGATIVE_CASES), "Incomplete negative specimen set")
            for case in NEGATIVE_CASES:
                require(negatives[case]["name"] == fixture["name"], "Specimen name mismatch")
                negative_data[case] = fixture_bytes(negatives[case])
            require(len({fixture["sha256"], *(item["sha256"] for item in negatives.values())}) == 4,
                    "Negative specimens not distinct")
        require(Path("/usr/bin/dnf").resolve() == Path("/usr/bin/dnf5") and
                Path("/usr/bin/yum").resolve() == Path("/usr/bin/dnf5"),
                "DNF/YUM entry points differ from qualified discovery")
        result["stage"] = "maintenance lock"
        fd = os.open(LOCK, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
        info = os.fstat(fd)
        require(stat.S_ISREG(info.st_mode) and info.st_uid == 0 and
                not info.st_mode & 0o022 and info.st_nlink == 1,
                "Unsafe shared lock")
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise ProbeError("Shared maintenance lock busy")
        result["lock_acquired"] = True

        result["stage"] = "pre-transaction live policy"
        before = snapshot(fd)
        require(before[2] and set(before[2]).issubset(payload["allowed_fingerprints"]) and
                set(payload["specimen_fingerprints"]).issubset(before[2]) and
                len(payload["specimen_fingerprints"]) == 1,
                "Live key inventory does not match approved policy")
        if negatives is not None:
            unapproved = payload["unapproved_fingerprint"]
            require(re.fullmatch(r"[0-9a-f]{40}", unapproved) is not None and
                    unapproved not in before[2] and unapproved not in payload["allowed_fingerprints"],
                    "Test signer is not demonstrably unapproved")
        native_policy(fd)
        absent = run(["/usr/bin/rpm", "-q", "hello"], fd)
        require(absent.returncode == 1 and absent.stdout.strip() ==
                "package hello is not installed", "Test specimen must be absent")
        with tempfile.TemporaryDirectory(dir="/var/tmp", prefix="fedora-transaction-test-") as directory:
            path = Path(directory) / fixture["name"]
            path.write_bytes(data)
            path.chmod(0o600)
            verified = run(["/usr/bin/rpmkeys", "--checksig", "--define",
                            "_pkgverify_level all", str(path)], fd)
            require(verified.returncode == 0 and verified.stdout.strip() ==
                    str(path) + ": digests signatures OK", "Root specimen re-verification failed")

            for executable in DNF_TOOLS:
                name = Path(executable).name
                result["stage"] = name + " positive transaction test"
                native_policy(fd)
                args = dnf_args(executable)
                verify_dnf_boundary(args, fd)
                outcome = run(args + ["install", str(path)], fd, 300)
                combined = (outcome.stdout + "\n" + outcome.stderr).lower()
                nonempty = "transaction summary" in combined and "hello" in combined
                result["tools"][name] = {"exit": outcome.returncode,
                                         "nonempty_transaction": nonempty}
                require(outcome.returncode == 0 and nonempty,
                        "Positive DNF transaction test not established")
                require(snapshot(fd) == before, "Live package or signing-key state changed")

            result["stage"] = "direct RPM positive transaction test"
            native_policy(fd)
            outcome = run(rpm_test_args(path), fd)
            result["tools"]["rpm"] = {"exit": outcome.returncode}
            require(outcome.returncode == 0, "Direct RPM transaction test failed")
            require(snapshot(fd) == before, "Live package or signing-key state changed")
            if negatives is not None:
                result["negative_results"] = {}
                for case in NEGATIVE_CASES:
                    result["stage"] = "root " + case + " specimen re-verification"
                    case_dir = Path(directory) / case
                    case_dir.mkdir(mode=0o700)
                    negative_path = case_dir / fixture["name"]
                    negative_path.write_bytes(negative_data[case])
                    negative_path.chmod(0o600)
                    require(root_negative_check(negative_path, case, fd),
                            "Negative specimen not independently rejected by live RPM policy")
                    result["negative_results"][case] = {}
                    for executable in (*DNF_TOOLS, "/usr/bin/rpm"):
                        name = Path(executable).name
                        result["stage"] = name + " " + case + " transaction test"
                        native_policy(fd)
                        if executable in DNF_TOOLS:
                            args = dnf_args(executable)
                            verify_dnf_boundary(args, fd)
                            outcome = run(args + ["install", str(negative_path)], fd, 300)
                        else:
                            outcome = run(rpm_test_args(negative_path), fd)
                        verdict = negative_verdict(outcome)
                        result["negative_results"][case][name] = {
                            "exit": outcome.returncode, "verdict": verdict}
                        require(snapshot(fd) == before, "Live package or signing-key state changed")
                        require(verdict == "signature_rejected" or
                                (case == "tampered" and verdict == "digest_rejected"),
                                "Native negative transaction rejection not proven")
                        require(hashlib.sha256(negative_path.read_bytes()).hexdigest() ==
                                negatives[case]["sha256"], "Root negative specimen changed")
                result["negative_controls_verified"] = True
            require(hashlib.sha256(path.read_bytes()).hexdigest() == fixture["sha256"],
                    "Root specimen changed")
        result.update(stage="complete", verified=True, package=fixture["name"])
    except Exception as exc:
        result.update(verified=False,
                      error=str(exc) if isinstance(exc, ProbeError) else type(exc).__name__)
    finally:
        try:
            if before is not None:
                try:
                    after = snapshot(fd)
                    result["installed_packages_unchanged"] = after[0] == before[0]
                    result["system_keyring_unchanged"] = after[1:] == before[1:]
                except Exception:
                    result.update(installed_packages_unchanged=False,
                                  system_keyring_unchanged=False)
                if not (result["installed_packages_unchanged"] and result["system_keyring_unchanged"]):
                    result.update(verified=False, error="Live state comparison failed")
        finally:
            if fd is not None:
                # Closing, rather than explicit unlock, preserves a lock
                # held by an inheriting native command if the parent dies.
                os.close(fd)
    return result


if __name__ == "__main__":
    print(json.dumps(probe(json.load(sys.stdin))))
