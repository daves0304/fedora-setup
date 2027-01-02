"""P29 independent eSpeak NG instructions: exact route, drain and cleanup."""
import contextlib
import os
from pathlib import Path
import subprocess
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch
import wave

from test_piper_dispatcher_handshake import PROBE
import test_piper_dispatcher_reliability as reliability
from test_piper_audio_route import ROUTE, STREAM

PROMPTS = PROBE.MANUAL_PROMPTS
SINK = reliability.EXPECTED_ROUTE


def make_wav(path, channels=1, rate=22050, frames=22050):
    with wave.open(str(path), "wb") as wav:
        wav.setparams((channels, 2, rate, 0, "NONE", "not compressed"))
        wav.writeframes(b"\x01\x00" * channels * frames)


class PrerequisiteTests(unittest.TestCase):
    def test_exact_installed_rpm_identity_and_no_installation(self):
        expected = list(PROMPTS.PACKAGES.values())
        with patch.object(Path, "is_file", return_value=True), \
                patch.object(PROMPTS.os, "access", return_value=True), \
                patch.object(PROMPTS.subprocess, "run", side_effect=[
                    SimpleNamespace(returncode=0, stdout=(p + "\n").encode()) for p in expected]) as run:
            PROMPTS.require_prerequisites()
        self.assertEqual([c.args[0] for c in run.call_args_list],
                         [[str(PROMPTS.RPM), "-qf", str(path)] for path in PROMPTS.PACKAGES])
        with patch.object(Path, "is_file", return_value=True), \
                patch.object(PROMPTS.os, "access", return_value=True), \
                patch.object(PROMPTS.subprocess, "run", return_value=SimpleNamespace(returncode=0, stdout=b"other")):
            with self.assertRaisesRegex(ValueError, "identity not reviewed"):
                PROMPTS.require_prerequisites()
        with patch.object(Path, "is_file", return_value=False), \
                patch.object(PROMPTS.subprocess, "run") as run:
            with self.assertRaisesRegex(ValueError, "unavailable"):
                PROMPTS.require_prerequisites()
            run.assert_not_called()

    def test_wav_format_duration_and_truncated_payload(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "prompt.wav"
            make_wav(path)
            self.assertEqual(PROMPTS.wav_duration(path), 1.0)
            for options in ({"channels": 2}, {"rate": 16000},
                            {"frames": 0}, {"frames": PROMPTS.RATE * PROMPTS.MAX_SECONDS + 1}):
                make_wav(path, **options)
                with self.assertRaises(ValueError):
                    PROMPTS.wav_duration(path)
            make_wav(path)
            path.write_bytes(path.read_bytes()[:-10])
            with self.assertRaises(ValueError):
                PROMPTS.wav_duration(path)


class SpokenPromptTests(unittest.TestCase):
    def setup_channel(self, root):
        audio = Mock()
        audio.route_snapshot.return_value = SINK
        audio.require_stream.return_value = 123
        audio.PendingPlaybackLink = ROUTE.PendingPlaybackLink
        proc = Mock(pid=3456)
        proc.poll.return_value = None
        proc.wait.return_value = 0

        def render(argv, **kw):
            make_wav(Path(argv[argv.index("-w") + 1]))
            return SimpleNamespace(returncode=0)

        stack = contextlib.ExitStack()
        run = stack.enter_context(patch.object(PROMPTS.subprocess, "run", side_effect=render))
        spawn = stack.enter_context(patch.object(PROMPTS.subprocess, "Popen", return_value=proc))
        channel = PROMPTS.ManualPrompts(root, {"PULSE_SERVER": "private"}, SINK, audio)
        return stack, channel, audio, proc, run, spawn

    def test_render_then_play_verified_sink_and_drain_no_gain_or_default_change(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            stack, channel, audio, proc, run, spawn = self.setup_channel(root)
            with stack:
                channel.speak("Press Enter when ready.", "pronunciation-1")
            self.assertFalse((root / "instruction.wav").exists())
            self.assertEqual(run.call_args.args[0], [str(PROMPTS.ESPEAK), "-v", "en-gb", "-w",
                                                   str(root / "instruction.wav"), "--stdin"])
            self.assertEqual(run.call_args.kwargs["input"], b"Press Enter when ready.")
            args = spawn.call_args.args[0]
            self.assertIn("--device=" + SINK["sink_name"], args)
            self.assertIn("--client-name=" + PROMPTS.APPLICATION, args)
            self.assertFalse(any(arg.startswith("--volume") for arg in args))
            self.assertEqual(spawn.call_args.kwargs["env"], {"PULSE_SERVER": "private"})
            self.assertEqual(audio.require_stream.call_args.kwargs["application_name"], PROMPTS.APPLICATION)
            self.assertEqual(audio.require_stream.call_args.args[2], 3456)
            proc.wait.assert_called_once()
            self.assertGreater(proc.wait.call_args.kwargs["timeout"], 1)
            audio.require_stream_gone.assert_called_once_with({"PULSE_SERVER": "private"}, 3456,
                                                              application_name=PROMPTS.APPLICATION)
            self.assertEqual(audio.route_snapshot.call_count, 3)
            evidence = channel.evidence()
            self.assertEqual(evidence["completed_prompts"], 1)
            self.assertTrue(evidence["records"][0]["drained"])
            self.assertTrue(evidence["records"][0]["stream_removed"])
            self.assertNotIn("Press Enter", str(evidence))

    def test_route_change_before_playback_refuses(self):
        with tempfile.TemporaryDirectory() as tmp:
            stack, channel, audio, proc, run, spawn = self.setup_channel(Path(tmp))
            audio.route_snapshot.side_effect = [SINK, {**SINK, "sink_muted": True}]
            with stack, self.assertRaisesRegex(ValueError, "route changed"):
                channel.speak("Prompt.", "one")
            spawn.assert_not_called()
            self.assertTrue(channel.failed)
            self.assertEqual(channel.evidence()["completed_prompts"], 0)

    def test_drain_timeout_kills_only_prompt_and_removes_private_stream(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            stack, channel, audio, proc, run, spawn = self.setup_channel(root)
            proc.wait.side_effect = [subprocess.TimeoutExpired("paplay", 6),
                                     subprocess.TimeoutExpired("paplay", 2), 0]
            with stack, self.assertRaises(subprocess.TimeoutExpired):
                channel.speak("Prompt.", "one")
            proc.terminate.assert_called_once()
            proc.kill.assert_called_once()
            audio.require_stream_gone.assert_called_once_with({"PULSE_SERVER": "private"}, 3456,
                                                              application_name=PROMPTS.APPLICATION)
            self.assertFalse((root / "instruction.wav").exists())
            self.assertTrue(channel.failed)

    def test_pending_link_must_resolve_to_same_stream_or_fail_closed(self):
        with tempfile.TemporaryDirectory() as tmp:
            stack, channel, audio, proc, run, spawn = self.setup_channel(Path(tmp))
            audio.require_stream.side_effect = [ROUTE.PendingPlaybackLink(123), 124]
            with stack, self.assertRaisesRegex(ValueError, "identity changed"):
                channel.speak("Prompt.", "one")
            proc.terminate.assert_called_once()
            self.assertTrue(channel.failed)

    def test_ctrl_c_during_prompt_terminates_prompt_and_verifies_stream_cleanup(self):
        with tempfile.TemporaryDirectory() as tmp:
            stack, channel, audio, proc, run, spawn = self.setup_channel(Path(tmp))
            proc.wait.side_effect = [KeyboardInterrupt(), 0]
            with stack, self.assertRaises(KeyboardInterrupt):
                channel.speak("Prompt.", "one")
            proc.terminate.assert_called_once()
            audio.require_stream_gone.assert_called_once()
            self.assertTrue(channel.failed)

    def test_prompt_identity_separate_from_private_dispatcher_and_other_streams(self):
        prompt = {**STREAM, "properties": {**STREAM["properties"], "application.name": PROMPTS.APPLICATION}}
        with patch.object(ROUTE, "pactl_json", return_value=[STREAM, prompt]):
            self.assertEqual(ROUTE.private_streams({}, 1234), [STREAM])
            self.assertEqual(ROUTE.private_streams({}, 1234, application_name=PROMPTS.APPLICATION), [prompt])
            self.assertEqual(ROUTE.require_stream({}, SINK, 1234, application_name=PROMPTS.APPLICATION),
                             prompt["index"])
            with self.assertRaises(ValueError):
                ROUTE.private_streams({}, 1234, application_name="unreviewed")


if __name__ == "__main__":
    unittest.main()
