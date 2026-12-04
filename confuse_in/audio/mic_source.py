# Role: AudioSource backend that opens the local microphone directly via sounddevice when no ear daemon is active.
# Inputs: Optional config dict (audio.device, audio.frame_ms), PortAudio input device.
# Output: 16 kHz mono 16-bit PCM byte frames via read()/frames(), resampling if device rate != 16 kHz.
# Threats: Device not supporting 16 kHz, PortAudio callback overflow, missing sounddevice, leaked stream on stop.
# Stack: queue, threading, typing, numpy, sounddevice, confuse_in.audio.base
from __future__ import annotations

import queue
import threading
from typing import Any

import numpy as np

try:
    import sounddevice as sd
except Exception:  # pragma: no cover
    sd = None  # type: ignore[assignment]

from confuse_in.audio.base import TARGET_SAMPLE_RATE, AudioSource, resample_pcm16


class DirectMicAudioSource(AudioSource):
    """Opens the microphone directly with sounddevice and yields 16 kHz mono int16 PCM."""

    def __init__(self, cfg: dict[str, Any] | None = None, sd_module: Any = None) -> None:
        self._cfg = cfg or {}
        self._sd = sd_module if sd_module is not None else sd
        self._stream: Any = None
        self._src_rate = TARGET_SAMPLE_RATE
        self._queue: queue.Queue[bytes] = queue.Queue(maxsize=256)
        self._stop = threading.Event()
        self._running = False

    @property
    def is_running(self) -> bool:
        return self._running and not self._stop.is_set()

    def start(self) -> None:
        if self._running:
            return
        if self._sd is None:
            raise RuntimeError("sounddevice is not available on this system")
        audio_cfg = self._cfg.get("audio", {})
        device = audio_cfg.get("device")
        frame_ms = int(audio_cfg.get("frame_ms", 20))
        self._stop.clear()

        def _callback(indata, frames, time_info, status) -> None:  # pragma: no cover - PortAudio C callback
            if self._stop.is_set():
                return
            arr = np.asarray(indata, dtype="<i2").reshape(-1)
            pcm = arr.tobytes()
            if self._src_rate != TARGET_SAMPLE_RATE:
                pcm = resample_pcm16(pcm, self._src_rate, TARGET_SAMPLE_RATE)
            try:
                self._queue.put_nowait(pcm)
            except queue.Full:
                try:
                    self._queue.get_nowait()
                    self._queue.put_nowait(pcm)
                except queue.Empty:
                    pass

        src_rate = TARGET_SAMPLE_RATE
        blocksize = max(1, int(src_rate * frame_ms / 1000))
        try:
            stream = self._sd.InputStream(
                samplerate=src_rate,
                blocksize=blocksize,
                channels=1,
                dtype="int16",
                device=device,
                callback=_callback,
            )
        except Exception:
            info = self._sd.query_devices(device, "input") if device else self._sd.query_devices(kind="input")
            src_rate = int(float(info.get("default_samplerate", 44100)))
            blocksize = max(1, int(src_rate * frame_ms / 1000))
            stream = self._sd.InputStream(
                samplerate=src_rate,
                blocksize=blocksize,
                channels=1,
                dtype="int16",
                device=device,
                callback=_callback,
            )
        self._src_rate = src_rate
        self._stream = stream
        stream.start()
        self._running = True

    def read(self, timeout: float | None = 0.1) -> bytes | None:
        if not self._running and self._queue.empty():
            return None
        try:
            return self._queue.get(timeout=timeout)
        except queue.Empty:
            return None

    def stop(self) -> None:
        self._stop.set()
        self._running = False
        stream = self._stream
        self._stream = None
        if stream is not None:
            try:
                stream.stop()
                stream.close()
            except Exception:
                pass
        while not self._queue.empty():
            try:
                self._queue.get_nowait()
            except queue.Empty:
                break
