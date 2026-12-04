# Role: Opens the microphone as a 20 ms mono float32 stream and exposes frame reads, RMS, resampling, and PCM16 conversion.
# Inputs: Audio settings from config (sample rate, frame_ms, device), sounddevice/PortAudio devices.
# Output: An open InputHandle with read_frame()/read_rms(), plus rms(), resample_float32(), and float32_to_pcm16() helpers; raises AudioUnavailable on failure.
# Threats: Missing or busy microphone, unsupported sample rate silently resampling, int16 scaling mistakes making the floor wrong, blocking reads starving the daemon loop.
# Stack: numpy, sounddevice
from __future__ import annotations

from dataclasses import dataclass
from typing import Any

import numpy as np

try:  # sounddevice needs PortAudio; import failure must not kill status/inject paths.
    import sounddevice as sd
except Exception:  # pragma: no cover - depends on host libraries
    sd = None  # type: ignore[assignment]


class AudioUnavailable(RuntimeError):
    pass


def rms(frame: np.ndarray) -> float:
    if frame.size == 0:
        return 0.0
    return float(np.sqrt(np.mean(np.square(frame), dtype=np.float64)))


def resample_float32(samples: np.ndarray, src_rate: int, dst_rate: int) -> np.ndarray:
    if src_rate == dst_rate or samples.size == 0:
        return samples
    out_len = max(1, int(round(samples.size * dst_rate / src_rate)))
    x_old = np.linspace(0.0, 1.0, num=samples.size, endpoint=False)
    x_new = np.linspace(0.0, 1.0, num=out_len, endpoint=False)
    return np.interp(x_new, x_old, samples).astype(np.float32)


def float32_to_pcm16(frame: np.ndarray) -> bytes:
    clipped = np.clip(frame, -1.0, 1.0)
    return (clipped * 32767.0).astype("<i2").tobytes()


@dataclass
class InputHandle:
    stream: Any
    samplerate: int
    blocksize: int
    device: str

    def read_frame(self) -> np.ndarray:
        data, _overflowed = self.stream.read(self.blocksize)
        return np.asarray(data, dtype=np.float32).reshape(-1)

    def read_rms(self) -> float:
        return rms(self.read_frame())

    def close(self) -> None:
        try:
            self.stream.stop()
            self.stream.close()
        except Exception:
            pass


def open_input(cfg: dict[str, Any]) -> InputHandle:
    if sd is None:
        raise AudioUnavailable("sounddevice is not available on this system")
    audio = cfg.get("audio", {})
    samplerate = int(audio.get("sample_rate", 16000))
    frame_ms = int(audio.get("frame_ms", 20))
    blocksize = max(1, int(samplerate * frame_ms / 1000))
    device = audio.get("device")
    try:
        info = sd.query_devices(device, "input") if device else sd.query_devices(kind="input")
    except Exception as exc:
        raise AudioUnavailable(f"no input device: {exc}") from exc
    name = str(info.get("name", "unknown") if isinstance(info, dict) else info)
    try:
        stream = sd.InputStream(
            samplerate=samplerate,
            blocksize=blocksize,
            channels=1,
            dtype="float32",
            device=device,
        )
        stream.start()
    except Exception as exc:
        raise AudioUnavailable(f"cannot open microphone '{name}': {exc}") from exc
    return InputHandle(stream=stream, samplerate=samplerate, blocksize=blocksize, device=name)
