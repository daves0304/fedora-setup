"""Explicit, unprivileged RPM specimen qualification; never installs a package."""
import base64
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile


class ProbeError(Exception):
    """Safe, deliberately authored diagnostic."""


def classify(result, path):
    """Require RPM's case-sensitive, package-level verdict, not an individual OK."""
    prefix = str(path) + ": "
    lines = result.stdout.splitlines()
    if len(lines) != 1 or not lines[0].startswith(prefix):
        return "unrecognised"
    verdict = lines[0][len(prefix):].strip()
    if verdict == "digests signatures OK" and result.returncode == 0:
        return "accepted"
    if (result.returncode == 1 and
            verdict == "digests SIGNATURES NOT OK"):
        return "signature_rejected"
    if (result.returncode == 1 and verdict in
            ("DIGESTS signatures NOT OK", "DIGESTS SIGNATURES NOT OK",
             "DIGESTS NOT OK")):
        return "digest_rejected"
    return "unrecognised"


def fingerprints(result):
    if result.returncode != 0:
        raise ProbeError("Keyring listing failed")
    values = []
    for line in result.stdout.splitlines():
        match = re.match(r"^([0-9a-fA-F]{40}) .+ public key$", line)
        if not match:
            raise ProbeError("Unexpected keyring listing format")
        values.append(match.group(1).lower())
    return sorted(values)


def run(args, timeout=60):
    return subprocess.run(args, capture_output=True, text=True,
                          timeout=timeout, env=dict(os.environ, LC_ALL="C"))


def require(condition, message):
    if not condition:
        raise ProbeError(message)


def key_args(db):
    return ["/usr/bin/rpmkeys", "--dbpath", str(db),
            "--define", "_keyring rpmdb", "--define", "_db_backend sqlite"]


def check(db, path, verbose=False):
    return run(key_args(db) + ["--define", "_pkgverify_level all",
                              "--define", "_pkgverify_flags 0x0",
                              "--checksig"] + (["--verbose"] if verbose else []) +
               [str(path)])


def probe(snapshot):
    report = {"verified": False, "stage": "initialisation"}
    host_before = None
    package_before = None
    try:
        require(os.geteuid() != 0, "Run probe as normal user")
        host_listing = run(["/usr/bin/rpmkeys", "--list"])
        fingerprints(host_listing)
        host_before = host_listing.stdout
        package_before = run(["/usr/bin/rpm", "-q", "hello"])
        require(package_before.returncode == 0 or
                (package_before.returncode == 1 and
                 package_before.stdout.strip() == "package hello is not installed"),
                "Cannot establish installed specimen baseline")
        expected = snapshot["fingerprints"]
        require(len(expected) == 1 and re.fullmatch(r"[0-9a-f]{40}", expected[0]),
                "Expected one approved primary fingerprint")
        data = base64.b64decode(snapshot["key_data"], validate=True)
        require(hashlib.sha256(data).hexdigest() == snapshot["sha256"],
                "Snapshot digest mismatch")
        with tempfile.TemporaryDirectory(prefix="fedora-rpm-probe-",
                                         dir=Path.home()) as directory:
            root = Path(directory)
            trusted, empty, cache, packages = (root / name for name in
                                              ("trusted", "empty", "cache", "packages"))
            for path in (trusted, empty, cache, packages):
                path.mkdir(mode=0o700)
            key = root / "fedora.key"
            key.write_bytes(data)
            key.chmod(0o600)

            report["stage"] = "isolated keyring import"
            for db in (trusted, empty):
                require(fingerprints(run(key_args(db) + ["--list"])) == [],
                        "New keyring not empty")
            require(run(key_args(trusted) + ["--import", str(key)]).returncode == 0,
                    "Isolated key import failed")
            require(fingerprints(run(key_args(trusted) + ["--list"])) == expected,
                    "Isolated trusted keyring mismatch")
            require(fingerprints(run(key_args(empty) + ["--list"])) == [],
                    "Negative control not empty")
            report["keyring_isolation"] = True

            report["stage"] = "restricted specimen download"
            args = ["/usr/bin/dnf", "--disable-repo=*", "--enable-repo=fedora",
                    "--setopt=fedora.gpgkey=" + key.as_uri(),
                    "--setopt=skip_if_unavailable=False",
                    "--setopt=cachedir=" + str(cache), "--assumeno",
                    "--setopt=assumeyes=False"]
            repos = run(args + ["repolist", "--enabled"])
            require(repos.returncode == 0 and
                    [line.split()[0] for line in repos.stdout.splitlines()[1:]
                     if line.strip()] == ["fedora"], "Repository restriction mismatch")
            config = run(args + ["--dump-repo-config=fedora"])
            lines = config.stdout.splitlines()
            require(config.returncode == 0 and "pkg_gpgcheck = 1" in lines and
                    [line for line in lines if line.startswith("gpgkey = ")] ==
                    ["gpgkey = " + key.as_uri()], "Effective publisher binding mismatch")
            result = run(args + ["download", "--destdir=" + str(packages), "hello"], 300)
            report["download_exit"] = result.returncode
            files = list(packages.iterdir())
            require(result.returncode == 0 and len(files) == 1 and
                    files[0].is_file() and not files[0].is_symlink() and
                    re.fullmatch(r"hello-[A-Za-z0-9_.+-]+\.rpm", files[0].name),
                    "Expected exactly one Fedora hello RPM specimen")
            specimen = files[0]
            require(0 < specimen.stat().st_size <= 32 * 1024 * 1024,
                    "Specimen size outside test boundary")
            specimen_data = specimen.read_bytes()
            report.update(package=specimen.name,
                          sha256=hashlib.sha256(specimen_data).hexdigest())

            report["stage"] = "signature and digest verification"
            good = check(trusted, specimen)
            missing = check(empty, specimen)
            verbose = check(empty, specimen, verbose=True)
            report.update(trusted_exit=good.returncode, untrusted_exit=missing.returncode,
                          trusted_verdict=classify(good, specimen),
                          untrusted_verdict=classify(missing, specimen),
                          missing_key=bool(re.search(r": NOKEY\s*$",
                                                   verbose.stdout + "\n" + verbose.stderr,
                                                   re.MULTILINE)))
            require(report["trusted_verdict"] == "accepted" and
                    report["untrusted_verdict"] == "signature_rejected" and
                    report["missing_key"], "Signature acceptance/rejection not proven")

            report["stage"] = "tampered specimen verification"
            require(len(specimen_data) > 0, "Empty specimen")
            damaged = root / "tampered.rpm"
            damaged.write_bytes(specimen_data[:-1] + bytes([specimen_data[-1] ^ 1]))
            bad = check(trusted, damaged)
            report.update(tampered_exit=bad.returncode,
                          tampered_verdict=classify(bad, damaged))
            require(report["tampered_verdict"] in ("digest_rejected", "signature_rejected"),
                    "Tampered specimen rejection not proven")

            report["stage"] = "final isolation verification"
            require(fingerprints(run(key_args(trusted) + ["--list"])) == expected and
                    fingerprints(run(key_args(empty) + ["--list"])) == [],
                    "Isolated keyring changed unexpectedly")
        report["verified"] = True
        report["stage"] = "complete"
    except Exception as exc:
        report["verified"] = False
        report["error"] = str(exc) if isinstance(exc, ProbeError) else type(exc).__name__
    finally:
        if host_before is not None:
            try:
                after = run(["/usr/bin/rpmkeys", "--list"])
                fingerprints(after)
                report["system_keyring_unchanged"] = after.stdout == host_before
            except Exception:
                report["system_keyring_unchanged"] = False
            if not report["system_keyring_unchanged"]:
                report.update(verified=False, error="Live keyring comparison failed")
        if package_before is not None:
            try:
                after = run(["/usr/bin/rpm", "-q", "hello"])
                report["installed_package_unchanged"] = (
                    (after.returncode, after.stdout, after.stderr) ==
                    (package_before.returncode, package_before.stdout, package_before.stderr))
            except Exception:
                report["installed_package_unchanged"] = False
            if not report["installed_package_unchanged"]:
                report.update(verified=False, error="Installed specimen comparison failed")
    return report


if __name__ == "__main__":
    print(json.dumps(probe(json.load(sys.stdin))))
