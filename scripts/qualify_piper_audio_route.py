#!/usr/bin/env python3
"""Read-only discovery of the one reviewed local Fedora audio route for P21."""
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import tempfile
import time
from typing import NamedTuple

PACTL = Path("/usr/bin/pactl")
SYSTEMCTL = Path("/usr/bin/systemctl")
MAX_VOLUME = 65536  # PulseAudio 100%, never increase a user's volume.
MAX_JSON = 1024 * 1024
INVALID_PULSE_INDEX = 0xffffffff  # SPA_ID_INVALID / PA_INVALID_INDEX
SINK_NAME = re.compile(r"alsa_output\.[A-Za-z0-9_.:-]{1,200}\Z")


def require(condition, message):
    if not condition:
        raise ValueError(message)


def session_socket():
    uid = os.getuid()
    require(uid != 0 and uid == os.geteuid(), "Run as the ordinary desktop user")
    runtime = Path("/run/user") / str(uid)
    require(os.environ.get("XDG_RUNTIME_DIR") == str(runtime),
            "Expected local systemd desktop runtime directory")
    for directory in (runtime, runtime / "pulse"):
        info = directory.lstat()
        require(stat.S_ISDIR(info.st_mode) and info.st_uid == uid and not info.st_mode & 0o022,
                "Unsafe or unexpected PulseAudio runtime directory")
    endpoint = runtime / "pulse/native"
    info = endpoint.lstat()
    require(stat.S_ISSOCK(info.st_mode) and info.st_uid == uid,
            "Expected existing user-owned PulseAudio-compatible Unix socket")
    bus = runtime / "bus"
    bus_info = bus.lstat()
    require(stat.S_ISSOCK(bus_info.st_mode) and bus_info.st_uid == uid,
            "Expected existing local user session bus")
    require_running_server(runtime, bus)
    return endpoint


def require_running_server(runtime, bus):
    # Do not deliberately connect to a dormant socket-activated audio service.
    # Query the existing user manager only; never issue start/restart commands.
    require(SYSTEMCTL.is_file(), "systemctl unavailable for read-only audio service check")
    env = {"PATH": "/usr/bin:/usr/sbin", "LANG": "C.UTF-8",
           "XDG_RUNTIME_DIR": str(runtime), "DBUS_SESSION_BUS_ADDRESS": "unix:path=" + str(bus)}
    result = subprocess.run([str(SYSTEMCTL), "--user", "is-active", "--quiet", "pipewire-pulse.service"],
                            env=env, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                            stderr=subprocess.DEVNULL, timeout=3)
    require(result.returncode == 0, "PipeWire PulseAudio service is not already active")


def private_pulse_environment(root, endpoint):
    # Explicit Unix server, no autospawn, no live client configuration.
    config = root / "pulse-client.conf"
    config.write_text("autospawn = no\n", encoding="ascii")
    return {"PATH": "/usr/bin:/usr/sbin", "LANG": "C.UTF-8",
            "HOME": str(root / "home"), "XDG_CONFIG_HOME": str(root / "config"),
            "XDG_CACHE_HOME": str(root / "cache"), "XDG_DATA_HOME": str(root / "data"),
            "XDG_RUNTIME_DIR": str(root / "runtime"),
            "PULSE_SERVER": "unix:" + str(endpoint), "PULSE_CLIENTCONFIG": str(config)}


def pactl_json(env, *command, timeout=3):
    require(command in (("info",), ("list", "sinks"), ("list", "sink-inputs")),
            "Only reviewed read-only pactl commands permitted")
    require(PACTL.is_file(), "pactl unavailable; no package changes authorized")
    result = subprocess.run([str(PACTL), "--format=json", *command], env=env,
                            stdin=subprocess.DEVNULL, capture_output=True, timeout=timeout)
    require(result.returncode == 0, "Read-only PulseAudio query refused or unavailable")
    require(len(result.stdout) <= MAX_JSON, "PulseAudio response exceeds diagnostic bound")
    return json.loads(result.stdout)


def volume_values(volume):
    require(isinstance(volume, dict) and 0 < len(volume) <= 32, "Invalid audio volume readback")
    values = {}
    for channel, record in volume.items():
        require(isinstance(record, dict) and type(record.get("value")) is int
                and 0 <= record["value"] <= MAX_VOLUME,
                "Audio volume unreadable or above 100%; do not change it for this test")
        values[channel] = record["value"]
    require(any(values.values()), "Audio volume is zero")
    return values


def route_snapshot(env, expected_sink=None):
    info = pactl_json(env, "info")
    require(isinstance(info, dict) and info.get("is_local") == "yes"
            and isinstance(info.get("server_name"), str)
            and info["server_name"].startswith("PulseAudio (on PipeWire ")
            and len(info["server_name"]) <= 128,
            "Only the local PipeWire PulseAudio-compatible server is reviewed")
    name = info.get("default_sink_name")
    require(isinstance(name, str) and SINK_NAME.fullmatch(name),
            "Default sink is not a reviewed ALSA-backed output")
    require(expected_sink is None or name == expected_sink,
            "Default audio sink no longer matches the explicitly selected sink")
    sinks = pactl_json(env, "list", "sinks")
    require(isinstance(sinks, list) and all(isinstance(s, dict) for s in sinks),
            "Invalid PulseAudio sink readback")
    matches = [s for s in sinks if s.get("name") == name]
    require(len(matches) == 1, "Default output sink unavailable or ambiguous")
    sink = matches[0]
    properties = sink.get("properties")
    require(isinstance(properties, dict) and properties.get("device.api") == "alsa",
            "Default sink is not a verified ALSA-backed PipeWire output")
    require(type(sink.get("index")) is int and 0 <= sink["index"] < INVALID_PULSE_INDEX
            and sink.get("mute") is False,
            "Sink index unavailable or output muted; do not change it for this test")
    volume = volume_values(sink.get("volume"))
    return {"server_name": info["server_name"], "sink_name": name, "sink_index": sink["index"],
            "sink_muted": False, "sink_volume_raw": volume,
            "sink_volume_percent": {channel: round(value * 100 / MAX_VOLUME, 1)
                                    for channel, value in volume.items()}}


QUALIFICATION_APP = "speech-dispatcher-qualification-piper"
INSTRUCTION_APP = "fedora-setup-manual-instructions"


def private_streams(env, pid, timeout=3, *, application_name=QUALIFICATION_APP):
    require(application_name in (QUALIFICATION_APP, INSTRUCTION_APP), "Unreviewed private stream identity")
    inputs = pactl_json(env, "list", "sink-inputs", timeout=timeout)
    require(isinstance(inputs, list) and all(isinstance(s, dict) for s in inputs),
            "Invalid PulseAudio playback-stream readback")
    matches = []
    for item in inputs:
        properties = item.get("properties")
        if (isinstance(properties, dict)
                and properties.get("application.process.id") == str(pid)
                and properties.get("application.name") == application_name):
            matches.append(item)
    return matches


def stream_snapshot(item):
    """Bounded diagnostic projection of one already identity-matched stream.

    Never report other applications, properties, descriptions, credentials or
    raw pactl output. Preserve absent/malformed status without echoing values.
    """
    result = {}
    fields = (("index", "stream_index"), ("sink", "sink_index"),
              ("mute", "muted"), ("corked", "corked"),
              ("sample_specification", "sample_specification"))
    for key, label in fields:
        value = item.get(key)
        if key in ("index", "sink"):
            valid = type(value) is int and -1 <= value <= 0xffffffff
        elif key in ("mute", "corked"):
            valid = type(value) is bool
        else:
            valid = isinstance(value, str) and re.fullmatch(
                r"[A-Za-z0-9_-]{1,16} [0-9]{1,2}ch [0-9]{1,7}Hz", value) is not None
        result[label] = value if valid else None
        if not valid:
            result[label + "_status"] = "missing" if key not in item else "invalid"
    volume = item.get("volume")
    if isinstance(volume, dict) and 0 < len(volume) <= 32 and all(
            isinstance(record, dict) and type(record.get("value")) is int
            and 0 <= record["value"] <= 0xffffffff for record in volume.values()):
        values = [record["value"] for record in volume.values()]
        result["volume"] = {"channels": len(values), "min_raw": min(values), "max_raw": max(values)}
    else:
        result["volume"] = {"status": "missing" if "volume" not in item else "invalid"}
    return result


def report_streams(matches, observe, expected_sink_index=None):
    if observe is not None:
        observe({"expected_sink_index": expected_sink_index, "match_count": len(matches),
                 "streams": [stream_snapshot(item) for item in matches[:2]]})


class PendingPlaybackLink(NamedTuple):
    stream_index: int


def initial_pending_link(item):
    """Only the observed initial invalid-link signature with safe mono volume.

    PipeWire reports peer linkage and stream volume independently. A valid
    volume (zero or positive) does not establish an output link.
    """
    volume = item.get("volume")
    return (type(item.get("sink")) is int and item["sink"] == INVALID_PULSE_INDEX
            and type(item.get("index")) is int and 0 <= item["index"] < INVALID_PULSE_INDEX
            and item.get("mute") is False and item.get("corked") is False
            and item.get("sample_specification") == "s16le 1ch 22050Hz"
            and isinstance(volume, dict) and set(volume) == {"mono"}
            and isinstance(volume["mono"], dict)
            and type(volume["mono"].get("value")) is int
            and 0 <= volume["mono"]["value"] <= MAX_VOLUME)


def require_stream(env, route, pid, observe=None, *, allow_initial_pending=False, timeout=3,
                   application_name=QUALIFICATION_APP):
    matches = private_streams(env, pid, timeout=timeout, **(
        {"application_name": application_name} if application_name != QUALIFICATION_APP else {}))
    report_streams(matches, observe, route["sink_index"])
    # The backend reconnects on sample format change; a stream not yet present
    # or still corked may be observed again, but a wrong route is never accepted.
    require(len(matches) <= 1, "Ambiguous private playback stream")
    if not matches:
        return None
    item = matches[0]
    # This is an intermediate observation, never a verified stream index.
    # Only the first request's startup observer can opt in.
    if allow_initial_pending and initial_pending_link(item):
        return PendingPlaybackLink(item["index"])
    require(type(item.get("sink")) is int and 0 <= item["sink"] <= INVALID_PULSE_INDEX,
            "Private stream sink index unavailable or invalid")
    require(item["sink"] != INVALID_PULSE_INDEX and item["sink"] == route["sink_index"],
            "Private stream on unexpected sink")
    require(type(item.get("mute")) is bool, "Private stream mute readback unavailable or invalid")
    require(item["mute"] is False, "Private stream muted")
    volume_values(item.get("volume"))
    if item.get("corked") is not False or item.get("sample_specification") != "s16le 1ch 22050Hz":
        return None
    require(type(item.get("index")) is int and 0 <= item["index"] < INVALID_PULSE_INDEX,
            "Private playback stream index unavailable")
    return item["index"]


def require_stream_gone(env, pid, observe=None, *, application_name=QUALIFICATION_APP):
    deadline = time.monotonic() + 2
    while time.monotonic() < deadline:
        matches = private_streams(env, pid, **(
            {"application_name": application_name} if application_name != QUALIFICATION_APP else {}))
        report_streams(matches, observe)
        if not matches:
            return
        time.sleep(0.05)
    raise ValueError("Private playback stream still present after daemon cleanup")


def discover():
    endpoint = session_socket()
    with tempfile.TemporaryDirectory(prefix="fs-audio-route-", dir="/tmp") as temp:
        root = Path(temp)
        for name in ("home", "config", "cache", "data", "runtime"):
            (root / name).mkdir(mode=0o700)
        env = private_pulse_environment(root, endpoint)
        route = route_snapshot(env)
    return {"passed": True, "scope": "read_only_local_audio_route", **route,
            "speech_requested": False, "activation_authorized": False}


if __name__ == "__main__":
    try:
        print(json.dumps(discover(), indent=2))
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError, KeyboardInterrupt) as exc:
        print(json.dumps({"passed": False, "scope": "read_only_local_audio_route",
                          "error": str(exc) or type(exc).__name__, "speech_requested": False,
                          "activation_authorized": False}))
        raise SystemExit(1)
