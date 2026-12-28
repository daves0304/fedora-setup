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



def gpg_primary_fingerprints(result):
    require(result.returncode == 0, "Test signer listing failed")
    primary = False
    values = []
    for line in result.stdout.splitlines():
        fields = line.split(":")
        if fields[0] in ("pub", "sub"):
            primary = fields[0] == "pub"
        elif fields[0] == "fpr" and primary:
            require(len(fields) > 9 and re.fullmatch(r"[0-9a-fA-F]{40}", fields[9]),
                    "Invalid test signer fingerprint")
            values.append(fields[9].lower())
            primary = False
    return values


def edit_test_signature(mode, path, db, home, fingerprint=""):
    """Use installed native RPM bindings; modify only a disposable specimen."""
    require(mode in ("remove", "sign"), "Unsupported test signature operation")
    code = """
import os, sys
mode, path, db, home, fingerprint = sys.argv[1:]
os.environ["GNUPGHOME"] = home
import rpm
rpm.addMacro("_dbpath", db)
rpm.addMacro("_keyring", "rpmdb")
rpm.addMacro("_db_backend", "sqlite")
rpm.addMacro("_gpg_path", home)
rpm.addMacro("_openpgp_sign", "gpg")
if mode == "remove":
    ok = rpm.delSign(path)
elif mode == "sign":
    rpm.addMacro("_openpgp_sign_id", fingerprint)
    ok = rpm.addSign(path, keyid=fingerprint)
else:
    ok = False
sys.exit(0 if ok is True else 1)
"""
    return run(["/usr/bin/python3", "-I", "-B", "-c", code, mode, str(path),
                str(db), str(home), fingerprint], 120)


def qualify_negative_signatures(root, trusted, empty, expected, specimen_data, report):
    # The host keyring is never a destination for imports or signing operations.
    gnupg = root / "gnupg"
    gnupg.mkdir(mode=0o700)
    signer_db = root / "test-signer"
    signer_db.mkdir(mode=0o700)
    gpg = ["/usr/bin/gpg", "--no-options", "--homedir", str(gnupg),
           "--batch", "--no-tty"]
    try:
        report["stage"] = "unsigned specimen creation"
        unsigned = root / "unsigned.rpm"
        unsigned.write_bytes(specimen_data)
        result = edit_test_signature("remove", unsigned, trusted, gnupg)
        report["remove_signature_exit"] = result.returncode
        require(result.returncode == 0 and unsigned.read_bytes() != specimen_data,
                "Native signature removal did not produce a new specimen")

        report["stage"] = "unsigned specimen verification"
        bad = check(trusted, unsigned)
        verbose = check(trusted, unsigned, verbose=True)
        detail = verbose.stdout + "\n" + verbose.stderr
        report.update(unsigned_exit=bad.returncode,
                      unsigned_verdict=classify(bad, unsigned),
                      unsigned_missing_signature=bool(re.search(
                          r"signature:\s*NOTFOUND\s*$", detail, re.MULTILINE | re.IGNORECASE)),
                      unsigned_missing_key=bool(re.search(r": NOKEY\s*$", detail, re.MULTILINE)))
        require(report["unsigned_verdict"] == "signature_rejected" and
                report["unsigned_missing_signature"] and not report["unsigned_missing_key"],
                "Unsigned intact specimen rejection not proven")

        report["stage"] = "temporary unapproved test signer"
        generated = run(gpg + ["--pinentry-mode", "loopback", "--passphrase", "",
                               "--quick-generate-key",
                               "Fedora setup disposable test signer <rpm-probe@example.invalid>",
                               "rsa3072", "sign", "1d"], 180)
        report["test_key_generation_exit"] = generated.returncode
        require(generated.returncode == 0, "Disposable signing key generation failed")
        keys = gpg_primary_fingerprints(run(gpg + ["--with-colons", "--list-keys"]))
        require(len(keys) == 1 and keys[0] not in expected,
                "Test signer not distinct from approved key")
        fp = keys[0]
        report["unapproved_fingerprint"] = fp
        exported = run(gpg + ["--armor", "--export", fp])
        require(exported.returncode == 0 and exported.stdout.startswith(
                    "-----BEGIN PGP PUBLIC KEY BLOCK-----"), "Test public key export failed")
        key_path = root / "test-signer.key"
        key_path.write_text(exported.stdout)
        key_path.chmod(0o600)
        require(fingerprints(run(key_args(signer_db) + ["--list"])) == [],
                "New test signer keyring not empty")
        require(run(key_args(signer_db) + ["--import", str(key_path)]).returncode == 0 and
                fingerprints(run(key_args(signer_db) + ["--list"])) == [fp],
                "Test signer keyring mismatch")

        report["stage"] = "unapproved signer specimen creation"
        resigned = root / "unapproved.rpm"
        resigned.write_bytes(unsigned.read_bytes())
        signed = edit_test_signature("sign", resigned, signer_db, gnupg, fp)
        report["test_sign_exit"] = signed.returncode
        require(signed.returncode == 0 and resigned.read_bytes() != unsigned.read_bytes(),
                "Native test signing did not produce a new specimen")

        report["stage"] = "unapproved signer specimen verification"
        positive = check(signer_db, resigned)
        negative = check(trusted, resigned)
        verbose = check(trusted, resigned, verbose=True)
        report.update(test_signer_exit=positive.returncode,
                      test_signer_verdict=classify(positive, resigned),
                      unapproved_exit=negative.returncode,
                      unapproved_verdict=classify(negative, resigned),
                      unapproved_missing_key=bool(re.search(r": NOKEY\s*$",
                          verbose.stdout + "\n" + verbose.stderr, re.MULTILINE)))
        require(report["test_signer_verdict"] == "accepted" and
                report["unapproved_verdict"] == "signature_rejected" and
                report["unapproved_missing_key"],
                "Valid but unapproved signer rejection not proven")
        require(fingerprints(run(key_args(signer_db) + ["--list"])) == [fp] and
                fingerprints(run(key_args(trusted) + ["--list"])) == expected and
                fingerprints(run(key_args(empty) + ["--list"])) == [],
                "Independent keyrings changed")
        return {"unsigned": unsigned.read_bytes(), "unapproved": resigned.read_bytes()}
    finally:
        # Kill only the agent(s) associated with the explicitly temporary home.
        cleaned = run(["/usr/bin/gpgconf", "--homedir", str(gnupg), "--kill", "all"])
        report["test_agent_stopped"] = cleaned.returncode == 0
        require(report["test_agent_stopped"], "Temporary GnuPG agent cleanup failed")


def probe(snapshot, export_positive=False, export_all=False):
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

            negative_data = qualify_negative_signatures(root, trusted, empty, expected, specimen_data, report)
            negative_data["tampered"] = damaged.read_bytes()

            report["stage"] = "final isolation verification"
            require(specimen.read_bytes() == specimen_data, "Original specimen changed")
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
    if export_positive and report["verified"]:
        report["transaction_fixture"] = {
            "name": report["package"], "sha256": report["sha256"],
            "data": base64.b64encode(specimen_data).decode("ascii")}
    if export_all and report["verified"]:
        report["transaction_fixtures"] = {
            name: {"name": report["package"], "sha256": hashlib.sha256(data).hexdigest(),
                   "data": base64.b64encode(data).decode("ascii")}
            for name, data in {"positive": specimen_data, **negative_data}.items()}
    return report


if __name__ == "__main__":
    if sys.argv[1:] not in ([], ["--positive-transaction-fixture"], ["--transaction-fixtures"]):
        sys.exit("Unsupported qualification mode")
    print(json.dumps(probe(json.load(sys.stdin),
                           export_positive=sys.argv[1:] == ["--positive-transaction-fixture"],
                           export_all=sys.argv[1:] == ["--transaction-fixtures"])))
