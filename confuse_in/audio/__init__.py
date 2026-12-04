# Role: Public exports for the confuse_in.audio package.
# Inputs: Submodules base, daemon_source, mic_source, selector.
# Output: Re-exported AudioSource classes, constants, and select_audio_source().
# Threats: Circular imports if imported before ipc/config.
# Stack: confuse_in.audio.{base,daemon_source,mic_source,selector}
from __future__ import annotations

from confuse_in.audio.base import (
    TARGET_CHANNELS,
    TARGET_SAMPLE_RATE,
    TARGET_SAMPLE_WIDTH,
    AudioSource,
    resample_pcm16,
)
from confuse_in.audio.daemon_source import DaemonAudioSource
from confuse_in.audio.mic_source import DirectMicAudioSource
from confuse_in.audio.selector import select_audio_source

__all__ = [
    "TARGET_CHANNELS",
    "TARGET_SAMPLE_RATE",
    "TARGET_SAMPLE_WIDTH",
    "AudioSource",
    "DaemonAudioSource",
    "DirectMicAudioSource",
    "resample_pcm16",
    "select_audio_source",
]
