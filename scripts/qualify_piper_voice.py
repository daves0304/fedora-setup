#!/usr/bin/env python3
"""Stage one reviewed voice candidate without invoking inference or installing it."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import sys
import tempfile
from urllib.parse import urlsplit
from urllib.request import HTTPSHandler, HTTPRedirectHandler, Request, build_opener

ROOT = Path(__file__).resolve().parents[1]
MAX_ARTIFACT_BYTES = 100 * 1024 * 1024


class QualificationError(Exception):
    pass


def require(value, message):
    if not value:
        raise QualificationError(message)


def validate_manifest(manifest):
    require(type(manifest) is dict and set(manifest) == {
        "schema", "voice", "repository", "revision", "directory", "status", "artifacts"
    } and manifest["schema"] == 1 and
        manifest["status"] == "candidate_not_approved_for_loading" and
        manifest["repository"] == "rhasspy/piper-voices" and
        re.fullmatch(r"[0-9a-f]{40}", manifest["revision"]) and
        manifest["voice"] == "en_GB-cori-medium" and
        manifest["directory"] == "en/en_GB/cori/medium", "Unsupported voice policy")
    artifacts = manifest["artifacts"]
    expected = {"MODEL_CARD": "git_blob_sha1",
                manifest["voice"] + ".onnx.json": "git_blob_sha1",
                manifest["voice"] + ".onnx": "sha256"}
    require(type(artifacts) is list and len(artifacts) == len(expected) and
            all(type(artifact) is dict for artifact in artifacts), "Unexpected voice artifact list")
    require({a.get("name") for a in artifacts} == set(expected), "Artifact names differ")
    for artifact in artifacts:
        name = artifact["name"]
        algorithm = expected[name]
        require(set(artifact) == {"name", "bytes", algorithm} and
                type(artifact["bytes"]) is int and 0 < artifact["bytes"] <= MAX_ARTIFACT_BYTES and
                (name.endswith(".onnx") or artifact["bytes"] <= 64 * 1024) and
                re.fullmatch(r"[0-9a-f]{64}" if algorithm == "sha256" else r"[0-9a-f]{40}",
                             artifact[algorithm]), "Invalid artifact policy")
    return artifacts


def verify_stream(source, destination, artifact):
    """Verify length and published digest while writing; return independent local SHA256."""
    sha256 = hashlib.sha256()
    git_blob = hashlib.sha1(usedforsecurity=False)
    git_blob.update(f"blob {artifact['bytes']}\0".encode("ascii"))
    total = 0
    while True:
        chunk = source.read(min(65536, artifact["bytes"] - total + 1))
        if not chunk:
            break
        total += len(chunk)
        require(total <= artifact["bytes"], "Artifact exceeds published size")
        sha256.update(chunk)
        git_blob.update(chunk)
        destination.write(chunk)
    require(total == artifact["bytes"], "Artifact size mismatch")
    if "sha256" in artifact:
        require(sha256.hexdigest() == artifact["sha256"], "Artifact SHA256 mismatch")
    else:
        require(git_blob.hexdigest() == artifact["git_blob_sha1"], "Artifact Git blob identity mismatch")
    return {"name": artifact["name"], "bytes": total, "sha256": sha256.hexdigest()}


def require_https(url):
    parsed = urlsplit(url)
    require(parsed.scheme == "https" and parsed.hostname and not parsed.username and
            not parsed.password and parsed.port in (None, 443), "Unsafe artifact URL")


class HTTPSOnlyRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        require_https(newurl)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def fetch(opener, manifest, artifact, directory):
    url = (f"https://huggingface.co/{manifest['repository']}/resolve/"
           f"{manifest['revision']}/{manifest['directory']}/{artifact['name']}")
    require_https(url)
    path = directory / artifact["name"]
    # Only a new private candidate file; no overwrite, no executable permission.
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "wb") as destination:
        with opener.open(Request(url, headers={"Accept-Encoding": "identity"}), timeout=30) as source:
            require_https(source.geturl())
            return verify_stream(source, destination, artifact)


def stage(manifest):
    artifacts = validate_manifest(manifest)
    require(os.geteuid() != 0, "Run voice staging as an ordinary user, not root")
    directory = Path(tempfile.mkdtemp(prefix=".fedora-piper-cori-", dir=Path.home()))
    try:
        opener = build_opener(HTTPSHandler(), HTTPSOnlyRedirect())
        reports = [fetch(opener, manifest, artifact, directory) for artifact in artifacts]
        # Parse the bounded, verified metadata only; never load the ONNX model here.
        card = (directory / "MODEL_CARD").read_text(encoding="utf-8")
        config = json.loads((directory / (manifest["voice"] + ".onnx.json")).read_text())
        require(config["audio"]["sample_rate"] == 22050 and config["num_speakers"] == 1,
                "Unexpected candidate configuration")
        return {"stage": "verified_candidate_only", "voice": manifest["voice"],
                "revision": manifest["revision"], "directory": str(directory),
                "artifacts": reports, "model_card": card, "sample_rate": 22050,
                "model_loaded": False, "activation_authorized": False}
    except BaseException:
        shutil.rmtree(directory)
        raise


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=["stage"])
    parser.parse_args()
    try:
        manifest = json.loads((ROOT / "policy/piper_voice_candidate.json").read_text())
        print(json.dumps(stage(manifest), indent=2))
    except (OSError, ValueError, TypeError, KeyError, QualificationError) as exc:
        # Avoid dumping remote headers, redirect URLs or HTTP body into logs.
        print("BLOCKED: " + (str(exc) if isinstance(exc, QualificationError) else type(exc).__name__),
              file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
