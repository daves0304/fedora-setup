"""Offline qualification fixtures: never imports real Piper or plays audio."""
import hashlib
import importlib.util
import os
from pathlib import Path
import tempfile
import unittest
import wave

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location("piper_inference", ROOT / "scripts/qualify_piper_inference.py")
TEST = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(TEST)


class PiperInferenceTests(unittest.TestCase):
    def test_policy_uses_all_three_pinned_files(self):
        policy = TEST.load_policy()
        self.assertEqual(policy["runtime_version"], "1.4.2")
        self.assertEqual(len(policy["artifacts"]), 3)

    def test_verified_copy_and_mismatch(self):
        with tempfile.TemporaryDirectory() as src, tempfile.TemporaryDirectory() as dst:
            path = Path(src) / "sample"
            payload = b"test"
            path.write_bytes(payload)
            path.chmod(0o600)
            artifact = {"name": "sample", "bytes": len(payload), "sha256": hashlib.sha256(payload).hexdigest()}
            fd = TEST.private_candidate(src)
            try:
                TEST.verified_copy(fd, Path(dst), artifact)
                self.assertEqual((Path(dst) / "sample").read_bytes(), payload)
                (Path(dst) / "sample").unlink()
                path.write_bytes(b"faux")
                with self.assertRaises(TEST.InferenceError):
                    TEST.verified_copy(fd, Path(dst), artifact)
                (Path(dst) / "sample").unlink()
                path.unlink()
                path.symlink_to("/etc/passwd")
                with self.assertRaises(OSError):
                    TEST.verified_copy(fd, Path(dst), artifact)
            finally:
                os.close(fd)

    def test_wave_format_and_silence(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "sample.wav"
            for audio in (b"\x01\x00" * 2205, b"\x00\x00" * 2205):
                with wave.open(str(path), "wb") as wav:
                    wav.setparams((1, 2, 22050, 0, "NONE", "not compressed"))
                    wav.writeframes(audio)
                if any(audio):
                    report = TEST.wav_result(path, 0.05)
                    self.assertEqual(report["real_time_factor"], 0.5)
                else:
                    with self.assertRaises(TEST.InferenceError):
                        TEST.wav_result(path, 0.05)


if __name__ == "__main__":
    unittest.main()
