# Role: Abstract AudioSource contract (16 kHz, mono, 16-bit PCM) and shared resampling helper.
# Inputs: Implementations yielding raw audio frames at device or IPC rates.
# Output: AudioSource ABC with start(), stop(), read(), frames(), and resample_pcm16() helper.
# Threats: Sample rate mismatch corrupting VAD/Whisper, blocking reads hanging shutdown, unbounded queue memory.
# Stack: abc, typing, numpy
from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import Iterator

import numpy as np

TARGET_SAMPLE_RATE = 16000
TARGET_CHANNELS = 1
TARGET_SAMPLE_WIDTH = 2  # 16-bit PCM


def resample_pcm16(pcm: bytes, src_rate: int, dst_rate: int = TARGET_SAMPLE_RATE) -> bytes:
    """Resample mono int16 PCM bytes from src_rate to dst_rate via linear interpolation."""
    if src_rate == dst_rate or not pcm:
        return pcm
    samples = np.frombuffer(pcm, dtype="<i2").astype(np.float32)
    if samples.size == 0:
        return pcm
    out_len = max(1, int(round(samples.size * dst_rate / src_rate)))
    x_old = np.linspace(0.0, 1.0, num=samples.size, endpoint=False)
    x_new = np.linspace(0.0, 1.0, num=out_len, endpoint=False)
    resampled = np.interp(x_new, x_old, samples)
    clipped = np.clip(np.rint(resampled), -32768, 32767).astype("<i2")
    return clipped.tobytes()


class AudioSource(ABC):
    """Yields 16 kHz, mono, 16-bit little-endian PCM frames."""

    @property
    @abstractmethod
    def is_running(self) -> bool:
        """Return True while the source is active."""

    @abstractmethod
    def start(self) -> None:
        """Start capturing or receiving audio frames."""

    @abstractmethod
    def stop(self) -> None:
        """Stop capturing/receiving and release resources."""

    @abstractmethod
    def read(self, timeout: float | None = 0.1) -> bytes | None:
        """Return the next 16 kHz mono int16 PCM frame, or None on timeout/stop."""

    def frames(self, timeout: float | None = 0.1) -> Iterator[bytes]:
        """Iterate over PCM frames until the source stops."""
        while self.is_running:
            frame = self.read(timeout=timeout)
            if frame is not None:
                yield frame
