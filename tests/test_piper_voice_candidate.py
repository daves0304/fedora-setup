"""Offline tests: no model downloads or inference."""
import hashlib
import importlib.util
import io
import json
from pathlib import Path
import unittest

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location("candidate", ROOT / "scripts/qualify_piper_voice.py")
VOICE = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(VOICE)


class VoiceCandidateTests(unittest.TestCase):
    def test_manifest_and_traversal(self):
        manifest = json.loads((ROOT / "policy/piper_voice_candidate.json").read_text())
        self.assertEqual(len(VOICE.validate_manifest(manifest)), 3)
        manifest["artifacts"][0]["name"] = "../MODEL_CARD"
        with self.assertRaises(VOICE.QualificationError):
            VOICE.validate_manifest(manifest)

    def test_sha256_and_git_blob(self):
        data = b"test voice"
        sha = hashlib.sha256(data).hexdigest()
        git = hashlib.sha1(b"blob 10\0" + data, usedforsecurity=False).hexdigest()
        for alg, value in (("sha256", sha), ("git_blob_sha1", git)):
            artifact = {"name": "fixture", "bytes": len(data), alg: value}
            target = io.BytesIO()
            result = VOICE.verify_stream(io.BytesIO(data), target, artifact)
            self.assertEqual(result["sha256"], sha)
            self.assertEqual(target.getvalue(), data)
            for wrong in (data[:-1], data + b"x", b"x" + data[1:]):
                with self.assertRaises(VOICE.QualificationError):
                    VOICE.verify_stream(io.BytesIO(wrong), io.BytesIO(), artifact)

    def test_non_https_and_credentials_rejected(self):
        VOICE.require_https("https://huggingface.co/voice")
        for url in ("http://huggingface.co/voice", "file:///etc/passwd",
                    "https://alice:secret@huggingface.co/voice", "https://example.org:8080/voice"):
            with self.assertRaises(VOICE.QualificationError):
                VOICE.require_https(url)


if __name__ == "__main__":
    unittest.main()
