# Role: Decodes a stream of clap timestamps into launch/close actions based on whether Confuse is running.
# Inputs: Clap timestamps from the detector, the current Confuse registration state, decoder windows from config.
# Output: "launch" | "close" | None per clap; owns the post-launch ignore window.
# Threats: A triple firing as double then close, relaunch storms while an app starts, clock skew stretching a window, stale running state after a crashed app.
# Stack: dataclasses
from __future__ import annotations

from dataclasses import dataclass
from typing import Any

LAUNCH = "launch"
CLOSE = "close"


@dataclass(frozen=True)
class DecoderSettings:
    double_window_seconds: float = 0.7
    triple_window_seconds: float = 1.0
    post_launch_ignore_seconds: float = 2.0

    @classmethod
    def from_config(cls, cfg: dict[str, Any]) -> "DecoderSettings":
        dec = cfg.get("decoder", {})
        return cls(
            double_window_seconds=float(dec.get("double_window_seconds", cls.double_window_seconds)),
            triple_window_seconds=float(dec.get("triple_window_seconds", cls.triple_window_seconds)),
            post_launch_ignore_seconds=float(
                dec.get("post_launch_ignore_seconds", cls.post_launch_ignore_seconds)
            ),
        )


class ClapDecoder:
    @classmethod
    def from_config(cls, cfg: dict[str, Any]) -> "ClapDecoder":
        return cls(DecoderSettings.from_config(cfg))

    def __init__(self, settings: DecoderSettings | None = None, running: bool = False) -> None:
        self.settings = settings or DecoderSettings()
        self._running = running
        self._claps: list[float] = []
        self._ignore_until: float | None = None

    @property
    def running(self) -> bool:
        return self._running

    def set_running(self, running: bool) -> None:
        if running != self._running:
            self._claps.clear()
            self._running = running

    def feed(self, t: float) -> str | None:
        if self._ignore_until is not None and t < self._ignore_until:
            return None
        if self._ignore_until is not None:
            self._ignore_until = None

        self._claps = [c for c in self._claps if t - c <= self.settings.triple_window_seconds]
        self._claps.append(t)

        if self._running:
            # A double clap while running is meaningless; the third clap confirms the triple.
            if len(self._claps) >= 3:
                self._claps.clear()
                return CLOSE
            return None

        if len(self._claps) >= 2:
            gap = self._claps[-1] - self._claps[-2]
            if gap <= self.settings.double_window_seconds:
                self._claps.clear()
                self._ignore_until = t + self.settings.post_launch_ignore_seconds
                return LAUNCH
        return None
