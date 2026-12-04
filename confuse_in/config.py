# Role: Loads, validates and persists the ear daemon's tunable configuration in the user config dir.
# Inputs: confuse_in.paths.config_path(), defaults mirrored from architecture.json, user-edited JSON.
# Output: A nested dict of settings; writes the default config file on first use.
# Threats: Corrupt or partial JSON silently disabling detection, non-numeric values crashing the daemon, a user edit losing unknown keys on save.
# Stack: json, pathlib, confuse_in.paths
from __future__ import annotations

import copy
import json
from pathlib import Path
from typing import Any

from confuse_in import paths

DEFAULTS: dict[str, Any] = {
    "audio": {
        "sample_rate": 16000,
        "frame_ms": 20,
        "device": None,
        "ring_seconds": 3,
    },
    "detector": {
        "calibration_seconds": 2.0,
        "refractory_ms": 120,
        "peak_ratio": 5.0,
        "min_rms": 0.08,
        "rise_ratio": 2.5,
        "decay_ratio": 0.4,
        "decay_ms": 120,
        "floor_min": 0.0004,
        "floor_adapt": 0.0015,
    },
    "decoder": {
        "double_window_seconds": 0.7,
        "triple_window_seconds": 1.0,
        "post_launch_ignore_seconds": 2.0,
    },
    "heartbeat": {
        "interval_seconds": 1.0,
        "timeout_seconds": 3.5,
    },
    "vad": {
        "threshold": 0.5,
        "pre_roll_ms": 300,
        "min_speech_ms": 250,
        "silence_ms": 400,
        "max_utterance_ms": 15000,
    },
    "stt": {
        "model": "small.en",
        "device": "auto",
        "compute_type": "auto",
        "beam_size": 1,
        "condition_on_previous_text": False,
        "prewarm": True,
    },
    "voice": {
        "hold_seconds": 1.5,
        "avg_logprob_threshold": -0.8,
        "no_speech_prob_threshold": 0.6,
    },
}


def _merge(base: dict[str, Any], override: dict[str, Any]) -> dict[str, Any]:
    merged = copy.deepcopy(base)
    for key, value in override.items():
        if isinstance(value, dict) and isinstance(merged.get(key), dict):
            merged[key] = _merge(merged[key], value)
        else:
            merged[key] = value
    return merged


def load(path: Path | None = None) -> dict[str, Any]:
    path = path or paths.config_path()
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        save(DEFAULTS, path)
        return copy.deepcopy(DEFAULTS)
    except (OSError, json.JSONDecodeError):
        # Keep a broken file for inspection but never run with half a config.
        return copy.deepcopy(DEFAULTS)
    if not isinstance(raw, dict):
        return copy.deepcopy(DEFAULTS)
    return _merge(DEFAULTS, raw)


def save(cfg: dict[str, Any], path: Path | None = None) -> None:
    path = path or paths.config_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(cfg, indent=2) + "\n", encoding="utf-8")
