# Role: Unit tests for the pure clap detector using synthetic frame energies (no microphone).
# Inputs: RMS frame sequences and timestamps built by helpers below.
# Output: Assertions on detected clap counts and timestamps.
# Threats: Synthetic patterns too unlike real audio hiding detector regressions, timing assumptions drifting with frame size.
# Stack: pytest, confuse_in.ear.detector
from __future__ import annotations

import pytest

from confuse_in.config import DEFAULTS
from confuse_in.ear.detector import ClapDetector, DetectorSettings

FRAME = 0.02
QUIET = 0.0005
NOISE = 0.02
CLAP = 0.6


def settings(**overrides) -> DetectorSettings:
    base = DetectorSettings.from_config(DEFAULTS)
    return DetectorSettings(**{**base.__dict__, **overrides})


class Harness:
    """Feeds frames at 20 ms spacing, starting with 2 s of calibration silence."""

    def __init__(self, **overrides) -> None:
        self.detector = ClapDetector(settings(**overrides))
        self.t = 0.0
        self.claps: list[float] = []
        self.push([QUIET] * 105)  # 2.1 s calibration
        assert self.detector.calibrated

    def push(self, values: list[float]) -> None:
        for value in values:
            clap = self.detector.process(value, self.t)
            if clap is not None:
                self.claps.append(clap)
            self.t += FRAME

    def hold(self, seconds: float, value: float = QUIET) -> None:
        self.push([value] * int(round(seconds / FRAME)))

    def clap(self) -> None:
        self.push([CLAP])
        self.hold(0.5)

    def gap(self, seconds: float) -> None:
        self.hold(seconds)


def test_silence_is_silent():
    h = Harness()
    h.hold(3.0)
    assert h.claps == []


def test_steady_noise_is_not_a_clap():
    h = Harness()
    h.hold(4.0, NOISE)
    assert h.claps == []


def test_single_clap_detected_once():
    h = Harness()
    h.push([CLAP])
    h.hold(0.5)
    assert len(h.claps) == 1
    # Timestamp is the peak frame, not the frame the decision was made on.
    assert h.claps[0] == pytest.approx(105 * FRAME, abs=0.021)


def test_double_clap_detected_twice():
    h = Harness()
    h.clap()
    h.gap(0.15)
    h.clap()
    assert len(h.claps) == 2
    assert 0.6 <= h.claps[1] - h.claps[0] <= 0.7


def test_triple_clap_detected_three_times():
    h = Harness()
    h.clap()
    h.gap(0.1)
    h.clap()
    h.gap(0.1)
    h.clap()
    assert len(h.claps) == 3


def test_keyboard_slam_like_long_energy_rejected():
    h = Harness()
    h.push([0.5] * 20)  # 400 ms of sustained loud energy
    h.hold(1.0)
    assert h.claps == []


def test_slam_with_fast_decay_still_counts_as_one_clap():
    h = Harness()
    h.push([0.5, 0.45, 0.1, QUIET])  # a hard, short transient
    h.hold(0.5)
    assert len(h.claps) == 1


def test_refractory_suppresses_second_clap_too_close():
    h = Harness()
    h.push([CLAP])
    h.hold(0.04)  # 40 ms later, inside the 120 ms refractory
    h.push([CLAP])
    h.hold(0.5)
    assert len(h.claps) == 1


def test_floor_adapts_to_louder_room():
    h = Harness()
    h.hold(6.0, 0.01)
    assert h.detector.noise_floor > 0.003
    h.push([0.2])  # a real clap is still far above the adapted floor
    h.hold(0.5)
    assert len(h.claps) == 1


def test_threshold_never_below_min_rms():
    h = Harness()
    assert h.detector.threshold >= h.detector.settings.min_rms
