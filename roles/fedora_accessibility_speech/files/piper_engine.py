"""Transport-independent, single-model Piper streaming core.

No audio device, network listener, subprocess, installation or model acquisition.
Callers own model verification, playback and cancellation-event lifetime.
"""
from threading import Lock
from time import monotonic

SAMPLE_RATE = 22050
MAX_TEXT = 4096
MAX_PCM = 60 * SAMPLE_RATE * 2


class EngineError(RuntimeError):
    pass


class PersistentPiperEngine:
    def __init__(self, verified_voice):
        self.voice = verified_voice
        self._lock = Lock()

    def synthesize(self, text, consume, cancelled):
        """Deliver PCM chunks synchronously; return cancelled/completed metrics.

        Cancellation is cooperative: an in-progress native inference call may
        finish before cancellation can be observed. No further chunk is sent
        after cancellation is observed. The consumer must independently stop
        queued or playing audio and must not block indefinitely.
        """
        if not isinstance(text, str) or not text.strip() or "\x00" in text or len(text) > MAX_TEXT:
            raise EngineError("invalid synthesis text")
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
                iterator = iter(self.voice.synthesize(text))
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
            return {"outcome": outcome, "chunks": chunks, "pcm_bytes": total,
                    "first_chunk_seconds": None if first is None else round(first, 3),
                    "elapsed_seconds": round(monotonic() - start, 3)}
        finally:
            try:
                if iterator is not None and hasattr(iterator, "close"):
                    iterator.close()
            finally:
                self._lock.release()
