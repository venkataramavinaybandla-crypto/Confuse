# Role: Turns a stream of (RMS, timestamp) frames into clap timestamps using floor-relative spike and fast-decay shape checks.
# Inputs: Raw frame RMS values and monotonic timestamps at a fixed frame rate; detector settings from config.
# Output: Optional clap timestamp per frame; exposes the adapted noise floor and calibration state.
# Threats: Steady loud noise or keyboard slams misread as claps, silence calibrating the floor to zero, clock jumps, refractory window swallowing a real second clap.
# Stack: dataclasses, statistics
from __future__ import annotations

import statistics
from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True)
class DetectorSettings:
    frame_ms: int = 20
    calibration_seconds: float = 2.0
    refractory_ms: int = 120
    peak_ratio: float = 4.0
    min_rms: float = 0.02
    rise_ratio: float = 2.5
    decay_ratio: float = 0.4
    decay_ms: int = 120
    floor_min: float = 0.0004
    floor_adapt: float = 0.0015

    @classmethod
    def from_config(cls, cfg: dict[str, Any]) -> "DetectorSettings":
        det = cfg.get("detector", {})
        audio = cfg.get("audio", {})
        return cls(
            frame_ms=int(audio.get("frame_ms", cls.frame_ms)),
            calibration_seconds=float(det.get("calibration_seconds", cls.calibration_seconds)),
            refractory_ms=int(det.get("refractory_ms", cls.refractory_ms)),
            peak_ratio=float(det.get("peak_ratio", cls.peak_ratio)),
            min_rms=float(det.get("min_rms", cls.min_rms)),
            rise_ratio=float(det.get("rise_ratio", cls.rise_ratio)),
            decay_ratio=float(det.get("decay_ratio", cls.decay_ratio)),
            decay_ms=int(det.get("decay_ms", cls.decay_ms)),
            floor_min=float(det.get("floor_min", cls.floor_min)),
            floor_adapt=float(det.get("floor_adapt", cls.floor_adapt)),
        )


@dataclass
class _Candidate:
    peak: float
    peak_t: float
    start_t: float


class ClapDetector:
    """Pure, microphone-free clap detector: feed RMS + timestamp, get clap timestamps."""

    @classmethod
    def from_config(cls, cfg: dict[str, Any]) -> "ClapDetector":
        return cls(DetectorSettings.from_config(cfg))

    def __init__(self, settings: DetectorSettings | None = None, start_time: float = 0.0) -> None:
        self.settings = settings or DetectorSettings()
        self._t0 = start_time or None
        self._calib: list[float] = []
        self._floor = self.settings.floor_min
        self._calibrated = False
        self._prev = 0.0
        self._candidate: _Candidate | None = None
        self._last_clap_t: float | None = None
        self.last_clap_peak: float = 0.0

    @property
    def noise_floor(self) -> float:
        return self._floor

    @property
    def calibrated(self) -> bool:
        return self._calibrated

    @property
    def threshold(self) -> float:
        return max(self._floor * self.settings.peak_ratio, self.settings.min_rms)

    def process(self, rms: float, t: float) -> float | None:
        """Return the clap timestamp if this frame completes one, else None."""
        s = self.settings
        if not self._calibrated:
            if self._t0 is None:
                self._t0 = t
            self._calib.append(rms)
            self._prev = rms
            if t - self._t0 >= s.calibration_seconds and self._calib:
                self._floor = max(statistics.fmean(self._calib), s.floor_min)
                self._calib.clear()
                self._calibrated = True
            return None

        prev = self._prev
        self._prev = rms
        threshold = self.threshold

        if self._last_clap_t is not None and (t - self._last_clap_t) * 1000.0 < s.refractory_ms:
            return None

        cand = self._candidate
        if cand is None:
            sharp_rise = rms >= threshold and rms >= max(threshold, prev * s.rise_ratio)
            if sharp_rise:
                self._candidate = _Candidate(peak=rms, peak_t=t, start_t=t)
            elif rms < threshold:
                self._adapt(rms)
            return None

        if rms > cand.peak:
            cand.peak = rms
            cand.peak_t = t

        elapsed_ms = (t - cand.start_t) * 1000.0
        if elapsed_ms + s.frame_ms < s.decay_ms:
            return None

        self._candidate = None
        # A clap decays fast; sustained energy is a keyboard slam, desk thump or noise.
        if rms <= cand.peak * s.decay_ratio:
            self._last_clap_t = cand.peak_t
            self.last_clap_peak = cand.peak
            return cand.peak_t
        return None

    def _adapt(self, rms: float) -> None:
        s = self.settings
        self._floor = max(s.floor_min, self._floor + s.floor_adapt * (rms - self._floor))
