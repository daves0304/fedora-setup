"""Transport-independent, single-model Piper streaming core.

No audio device, network listener, subprocess, installation or model acquisition.
Callers own model verification, playback and cancellation-event lifetime.
"""
from threading import Lock
from time import monotonic
import math

SAMPLE_RATE = 22050
MAX_TEXT = 4096
MAX_PCM = 60 * SAMPLE_RATE * 2


class EngineError(RuntimeError):
    pass


class PersistentPiperEngine:
    def __init__(self, verified_voice):
        self.voice = verified_voice
        self._lock = Lock()

    def synthesize(self, text, consume, cancelled, *, length_scale_multiplier=None,
                   volume_gain=None):
        """Deliver PCM chunks synchronously; return cancelled/completed metrics.

        Cancellation is cooperative: an in-progress native inference call may
        finish before cancellation can be observed. No further chunk is sent
        after cancellation is observed. The consumer must independently stop
        queued or playing audio and must not block indefinitely.
        """
        if not isinstance(text, str) or not text.strip() or "\x00" in text or len(text) > MAX_TEXT:
            raise EngineError("invalid synthesis text")
        length_scale = None
        if length_scale_multiplier is not None:
            if (type(length_scale_multiplier) not in (int, float)
                    or not 0.5 <= length_scale_multiplier <= 2.0):
                raise EngineError("invalid length scale multiplier")
            # Use the verified voice's own configured default rather than
            # assuming every model uses 1.0. Default mode is unchanged.
            base = self.voice.config.length_scale
            if type(base) not in (int, float) or not math.isfinite(base) or base <= 0:
                raise EngineError("invalid verified voice length scale")
            length_scale = base * length_scale_multiplier
            if not math.isfinite(length_scale) or length_scale <= 0:
                raise EngineError("invalid effective length scale")
        # Native Piper 1.4.2 volume is a post-normalization gain. Only
        # attenuation is qualified; never amplify beyond the default.
        if volume_gain is not None and (type(volume_gain) not in (int, float)
                                        or not 0.0 <= volume_gain <= 1.0):
            raise EngineError("invalid volume gain")
        if not self._lock.acquire(blocking=False):
            raise EngineError("synthesizer busy")
        start = monotonic()
        chunks = total = 0
        first = None
        iterator = None
        outcome = "completed"
        try:
            if cancelled():
                outcome = "cancelled"
            else:
                settings = {}
                if length_scale_multiplier not in (None, 1):
                    settings["length_scale"] = length_scale
                if volume_gain not in (None, 1):
                    settings["volume"] = volume_gain
                if not settings:
                    iterator = iter(self.voice.synthesize(text))
                else:
                    # Piper 1.4.2 accepts a per-call SynthesisConfig. Never
                    # mutate the loaded model or its default configuration.
                    from piper.config import SynthesisConfig
                    iterator = iter(self.voice.synthesize(
                        text, syn_config=SynthesisConfig(**settings)))
                while True:
                    if cancelled():
                        outcome = "cancelled"
                        break
                    try:
                        chunk = next(iterator)
                    except StopIteration:
                        break
                    if cancelled():
                        outcome = "cancelled"
                        break
                    if (chunk.sample_rate, chunk.sample_width, chunk.sample_channels) != (SAMPLE_RATE, 2, 1):
                        raise EngineError("unexpected PCM format")
                    data = chunk.audio_int16_bytes
                    if not isinstance(data, bytes) or not data or len(data) % 2 or total + len(data) > MAX_PCM:
                        raise EngineError("invalid or excessive PCM data")
                    if cancelled():
                        outcome = "cancelled"
                        break
                    if first is None:
                        first = monotonic() - start
                    consume(data)
                    chunks += 1
                    total += len(data)
            if outcome == "completed" and not chunks:
                raise EngineError("synthesis returned no PCM")
            result = {"outcome": outcome, "chunks": chunks, "pcm_bytes": total,
                    "first_chunk_seconds": None if first is None else round(first, 3),
                    "elapsed_seconds": round(monotonic() - start, 3)}
            if length_scale is not None:
                result["length_scale"] = length_scale
            if volume_gain is not None:
                result["volume_gain"] = volume_gain
            return result
        finally:
            try:
                if iterator is not None and hasattr(iterator, "close"):
                    iterator.close()
            finally:
                self._lock.release()
