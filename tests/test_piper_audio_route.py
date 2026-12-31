"""Offline review of P21's explicit, read-only local audio route."""
import copy
import json
from pathlib import Path
import stat
from types import SimpleNamespace
import tempfile
import unittest
from unittest.mock import patch

from test_piper_dispatcher_handshake import PROBE

ROUTE = PROBE.AUDIO_ROUTE
SINK = "alsa_output.pci-0000_00_1f.3.analog-stereo"
SERVER = {"is_local": "yes", "server_name": "PulseAudio (on PipeWire 1.4.0)",
          "default_sink_name": SINK}
SINK_INFO = {"name": SINK, "index": 42, "mute": False,
             "volume": {"front-left": {"value": 32768}, "front-right": {"value": 32768}},
             "properties": {"device.api": "alsa"}}
ENV = {"PULSE_SERVER": "unix:/run/user/1000/pulse/native"}
STREAM = {"index": 8, "sink": 42, "mute": False, "corked": False,
          "sample_specification": "s16le 1ch 22050Hz", "volume": {"mono": {"value": 65536}},
          "properties": {"application.process.id": "1234",
                         "application.name": "speech-dispatcher-qualification-piper"}}


class RouteTests(unittest.TestCase):
    def test_only_existing_owned_session_socket(self):
        def info(path):
            return SimpleNamespace(st_uid=1000, st_mode=stat.S_IFSOCK | 0o777
                                   if path.name in ("native", "bus") else stat.S_IFDIR | 0o700)

        with patch.object(ROUTE.os, "getuid", return_value=1000), patch.object(ROUTE.os, "geteuid", return_value=1000), \
                patch.dict(ROUTE.os.environ, {"XDG_RUNTIME_DIR": "/run/user/1000"}, clear=True), \
                patch.object(Path, "lstat", autospec=True, side_effect=info), \
                patch.object(ROUTE, "require_running_server") as active:
            self.assertEqual(ROUTE.session_socket(), Path("/run/user/1000/pulse/native"))
            active.assert_called_once_with(Path("/run/user/1000"), Path("/run/user/1000/bus"))
            for mode, owner in ((stat.S_IFLNK | 0o777, 1000), (stat.S_IFDIR | 0o777, 1000),
                                (stat.S_IFDIR | 0o700, 0)):
                with patch.object(Path, "lstat", return_value=SimpleNamespace(st_uid=owner, st_mode=mode)):
                    with self.assertRaises(ValueError):
                        ROUTE.session_socket()
            with patch.dict(ROUTE.os.environ, {"XDG_RUNTIME_DIR": "/tmp/other"}):
                with self.assertRaises(ValueError):
                    ROUTE.session_socket()
            with patch.object(ROUTE.os, "geteuid", return_value=0):
                with self.assertRaises(ValueError):
                    ROUTE.session_socket()

    def test_require_existing_active_service_read_only(self):
        with tempfile.TemporaryDirectory() as temp:
            command = Path(temp) / "systemctl"
            command.touch()
            runtime = Path("/run/user/1000")
            with patch.object(ROUTE, "SYSTEMCTL", command), patch.object(
                    ROUTE.subprocess, "run", return_value=SimpleNamespace(returncode=0)) as run:
                ROUTE.require_running_server(runtime, runtime / "bus")
                self.assertEqual(run.call_args.args[0],
                                 [str(command), "--user", "is-active", "--quiet", "pipewire-pulse.service"])
                self.assertEqual(run.call_args.kwargs["env"]["DBUS_SESSION_BUS_ADDRESS"],
                                 "unix:path=/run/user/1000/bus")
                run.return_value = SimpleNamespace(returncode=3)
                with self.assertRaisesRegex(ValueError, "not already active"):
                    ROUTE.require_running_server(runtime, runtime / "bus")
    def test_sanitized_pulse_environment(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            env = ROUTE.private_pulse_environment(root, Path("/run/user/1000/pulse/native"))
            self.assertEqual(env["PULSE_SERVER"], "unix:/run/user/1000/pulse/native")
            self.assertEqual(Path(env["PULSE_CLIENTCONFIG"]).read_text(), "autospawn = no\n")
            self.assertEqual(env["XDG_RUNTIME_DIR"], str(root / "runtime"))
            self.assertNotIn("PULSE_SINK", env)
            self.assertNotIn("SPEECHD_ADDRESS", env)

    def test_pactl_only_read_only_commands(self):
        with tempfile.TemporaryDirectory() as temp:
            script = Path(temp) / "pactl"
            script.touch()
            with patch.object(ROUTE, "PACTL", script), patch.object(
                    ROUTE.subprocess, "run", return_value=SimpleNamespace(returncode=0, stdout=b'{}')) as run:
                self.assertEqual(ROUTE.pactl_json(ENV, "info"), {})
                self.assertEqual(run.call_args.args[0], [str(script), "--format=json", "info"])
                self.assertEqual(run.call_args.kwargs["env"], ENV)
                self.assertEqual(run.call_args.kwargs["timeout"], 3)
                with self.assertRaises(ValueError):
                    ROUTE.pactl_json(ENV, "set-default-sink", SINK)
                self.assertEqual(run.call_count, 1)
                run.return_value = SimpleNamespace(returncode=1, stdout=b"{}")
                with self.assertRaises(ValueError):
                    ROUTE.pactl_json(ENV, "list", "sinks")
                run.return_value = SimpleNamespace(returncode=0, stdout=b"x" * (ROUTE.MAX_JSON + 1))
                with self.assertRaises(ValueError):
                    ROUTE.pactl_json(ENV, "list", "sinks")

    def snapshot(self, info=SERVER, sinks=None, expected=SINK):
        with patch.object(ROUTE, "pactl_json", side_effect=[info, [SINK_INFO] if sinks is None else sinks]):
            return ROUTE.route_snapshot(ENV, expected)

    def test_exact_local_alsa_route(self):
        result = self.snapshot()
        self.assertEqual(result["sink_name"], SINK)
        self.assertEqual(result["sink_index"], 42)
        self.assertEqual(result["sink_volume_raw"], {"front-left": 32768, "front-right": 32768})
        self.assertEqual(result["sink_volume_percent"], {"front-left": 50.0, "front-right": 50.0})
        self.assertFalse(result["sink_muted"])
        self.assertEqual(self.snapshot(expected=None), result)

    def test_refuse_unknown_malformed_muted_or_changed_route(self):
        for info in ({**SERVER, "is_local": "no"}, {**SERVER, "server_name": "PulseAudio"},
                     {**SERVER, "default_sink_name": "null"}, {**SERVER, "default_sink_name": SINK + '"\n'}):
            with self.assertRaises(ValueError):
                self.snapshot(info)
        for sinks in ([], [SINK_INFO, SINK_INFO], [{**SINK_INFO, "mute": True}],
                      [{**SINK_INFO, "properties": {"device.api": "bluez5"}}],
                      [{**SINK_INFO, "volume": {"mono": {"value": 65537}}}],
                      [{**SINK_INFO, "volume": {"mono": {"value": 0}}}],
                      [{**SINK_INFO, "index": True}]):
            with self.assertRaises(ValueError):
                self.snapshot(sinks=sinks)
        with self.assertRaises(ValueError):
            self.snapshot(expected="alsa_output.other")

    def test_private_stream_pid_sink_format_and_mute(self):
        route = self.snapshot()

        def read(items):
            with patch.object(ROUTE, "pactl_json", return_value=items):
                return ROUTE.require_stream(ENV, route, 1234)

        self.assertEqual(read([STREAM]), 8)
        self.assertIsNone(read([]))
        other = copy.deepcopy(STREAM)
        other["properties"]["application.process.id"] = "999"
        self.assertIsNone(read([other]))
        self.assertIsNone(read([{**STREAM, "sample_specification": "s16le 1ch 44100Hz"}]))
        self.assertIsNone(read([{**STREAM, "corked": True}]))
        for items in ([{**STREAM, "sink": 43}], [{**STREAM, "mute": True}],
                      [{**STREAM, "volume": {"mono": {"value": 65537}}}], [STREAM, STREAM]):
            with self.assertRaises(ValueError):
                read(items)

    def test_post_cleanup_only_private_stream_absence(self):
        with patch.object(ROUTE, "private_streams", side_effect=[[STREAM], []]) as streams, \
                patch.object(ROUTE.time, "sleep"):
            ROUTE.require_stream_gone(ENV, 1234)
            self.assertEqual(streams.call_count, 2)
        with patch.object(ROUTE, "private_streams", return_value=[STREAM]), \
                patch.object(ROUTE.time, "monotonic", side_effect=[0, 0, 3]), \
                patch.object(ROUTE.time, "sleep"):
            with self.assertRaises(ValueError):
                ROUTE.require_stream_gone(ENV, 1234)
