"""Independent local spoken instructions for P29 manual qualification only.

No ordinary screen-reader service, configuration, model, or audio-route change.
The two installed RPMs were identified by the operator; other builds fail closed
pending review. All prompt text is fixed by the calling qualification.
"""
import os
from pathlib import Path
import subprocess
import time
import wave

ESPEAK = Path("/usr/bin/espeak-ng")
PAPLAY = Path("/usr/bin/paplay")
RPM = Path("/usr/bin/rpm")
PACKAGES = {ESPEAK: "espeak-ng-1.52.0-4.fc45.x86_64",
            PAPLAY: "pulseaudio-utils-17.0-11.fc45.x86_64"}
APPLICATION = "fedora-setup-manual-instructions"
RATE = 22050
MAX_SECONDS = 30
CONTROL_BUDGET = 5.0
PENDING_BUDGET = 0.5


def require_prerequisites():
    for path in (RPM, *PACKAGES):
        if not path.is_file() or not os.access(path, os.X_OK):
            raise ValueError("P29 independent instruction executable unavailable")
    for path, package in PACKAGES.items():
        result = subprocess.run([str(RPM), "-qf", str(path)], capture_output=True,
                                stdin=subprocess.DEVNULL, timeout=CONTROL_BUDGET,
                                env={"PATH": "/usr/bin:/usr/sbin", "LANG": "C.UTF-8"})
        if result.returncode or result.stdout.strip() != package.encode("ascii"):
            raise ValueError("P29 independent instruction package identity not reviewed")


def wav_duration(path):
    try:
        with wave.open(str(path), "rb") as wav:
            count = wav.getnframes()
            if ((wav.getnchannels(), wav.getsampwidth(), wav.getframerate(), wav.getcomptype())
                    != (1, 2, RATE, "NONE") or not 0 < count <= RATE * MAX_SECONDS
                    or len(wav.readframes(count)) != 2 * count):
                raise ValueError("P29 instruction PCM format or duration outside reviewed range")
            return count / RATE
    except (wave.Error, EOFError):
        raise ValueError("P29 independent instruction WAV invalid") from None


class ManualPrompts:
    def __init__(self, root, env, route, audio_route):
        self.root, self.env, self.route, self.audio = root, env, route, audio_route
        self.records = []
        self.total = 0
        self.failed = False

    def evidence(self):
        return {"voice": "espeak-ng en-gb (independent default rate)",
                "package_identities": list(PACKAGES.values()),
                "completed_prompts": self.total, "records": self.records,
                "dropped_records": self.total - len(self.records), "failed": self.failed,
                "subjective_audibility_requires_operator": True}

    def require_route(self):
        if self.audio.route_snapshot(self.env, self.route["sink_name"]) != self.route:
            raise ValueError("P29 instruction audio route changed")

    def speak(self, text, label):
        """Render local WAV, play on exact validated sink, wait for stream drain.

        Only a completed verified prompt permits the operator gate to advance.
        No raw terminal/user input is passed to this function; no shell.
        """
        if self.failed:
            raise ValueError("P29 independent instruction channel already failed")
        if not isinstance(text, str) or not 0 < len(text) <= 240 or not text.isascii():
            raise ValueError("P29 instruction outside fixed short text boundary")
        path = self.root / "instruction.wav"
        process = None
        try:
            self.require_route()
            result = subprocess.run([str(ESPEAK), "-v", "en-gb", "-w", str(path), "--stdin"],
                                    input=text.encode("ascii"), env=self.env,
                                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                    timeout=CONTROL_BUDGET)
            if result.returncode:
                raise ValueError("P29 independent instruction synthesis failed")
            duration = wav_duration(path)
            # Recheck after generation, before any audible playback.
            self.require_route()
            started = time.monotonic()
            process = subprocess.Popen([str(PAPLAY), "--device=" + self.route["sink_name"],
                                        "--client-name=" + APPLICATION, "--stream-name=" + APPLICATION,
                                        str(path)], env=self.env,
                                       stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                       stderr=subprocess.DEVNULL, start_new_session=True)
            linked = self.wait_for_link(process, started + CONTROL_BUDGET)
            # paplay waits for the actual stream drain. Budget is generated PCM
            # duration plus the existing control allowance, not a sleep.
            remaining = started + duration + CONTROL_BUDGET - time.monotonic()
            if remaining <= 0 or process.wait(timeout=remaining) != 0:
                raise ValueError("P29 independent instruction playback failed")
            self.audio.require_stream_gone(self.env, process.pid, application_name=APPLICATION)
            self.require_route()
            self.total += 1
            if len(self.records) < 16:
                self.records.append({"prompt": label, "duration_seconds": round(duration, 6),
                                     "stream_index": linked, "stream_removed": True,
                                     "route_unchanged": True, "drained": True})
        except BaseException:
            self.failed = True
            if process is not None:
                if process.poll() is None:
                    process.terminate()
                    try:
                        process.wait(timeout=2)
                    except subprocess.TimeoutExpired:
                        process.kill()
                        process.wait(timeout=2)
                # Track only this instruction process and never terminate other
                # clients; fail closed if its stream persists.
                self.audio.require_stream_gone(self.env, process.pid, application_name=APPLICATION)
            raise
        finally:
            path.unlink(missing_ok=True)

    def wait_for_link(self, process, deadline):
        pending_index = None
        while time.monotonic() < deadline:
            if process.poll() is not None:
                break
            seconds = deadline - time.monotonic()
            if seconds <= 0:
                break
            index = self.audio.require_stream(self.env, self.route, process.pid,
                                              application_name=APPLICATION,
                                              allow_initial_pending=True,
                                              timeout=min(3, seconds))
            observed = time.monotonic()
            if observed >= deadline:
                break
            if isinstance(index, self.audio.PendingPlaybackLink):
                if pending_index is None:
                    pending_index = index.stream_index
                    deadline = min(deadline, observed + PENDING_BUDGET)
                elif index.stream_index != pending_index:
                    raise ValueError("P29 instruction stream identity changed")
            elif index is not None:
                if pending_index is not None and index != pending_index:
                    raise ValueError("P29 instruction stream identity changed")
                return index
            time.sleep(min(0.02, max(0, deadline - time.monotonic())))
        raise ValueError("P29 independent instruction stream not verified")
