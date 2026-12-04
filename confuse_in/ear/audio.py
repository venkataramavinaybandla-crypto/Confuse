# Role: Opens the microphone as a 20 ms mono float32 stream and reports frame RMS.
# Inputs: Audio settings from config (sample rate, frame_ms, device), sounddevice/PortAudio devices.
# Output: An open InputStream plus frame geometry, device name and an rms(frame) helper; raises AudioUnavailable when no input device exists.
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


@dataclass
class InputHandle:
    stream: Any
    samplerate: int
    blocksize: int
    device: str

    def read_rms(self) -> float:
        data, _overflowed = self.stream.read(self.blocksize)
        return float(np.sqrt(np.mean(np.square(data), dtype=np.float64)))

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
