# Role: Auto-selects DaemonAudioSource when the ear daemon is running with Confuse registered, otherwise DirectMicAudioSource.
# Inputs: Optional user config dict, current PID, optional ipc_status_fn for testing.
# Output: An unstarted AudioSource instance (DaemonAudioSource or DirectMicAudioSource).
# Threats: Selecting daemon source when Confuse is not registered (subscription rejected), mic contention when daemon is running.
# Stack: os, typing, confuse_in.ipc, confuse_in.audio.{base,daemon_source,mic_source}
from __future__ import annotations

import os
from collections.abc import Callable
from typing import Any

from confuse_in import ipc
from confuse_in.audio.base import AudioSource
from confuse_in.audio.daemon_source import DaemonAudioSource
from confuse_in.audio.mic_source import DirectMicAudioSource


def select_audio_source(
    cfg: dict[str, Any] | None = None,
    pid: int | None = None,
    ipc_status_fn: Callable[..., dict[str, Any] | None] | None = None,
) -> AudioSource:
    """Return DaemonAudioSource if daemon is running and Confuse is registered, else DirectMicAudioSource."""
    probe = ipc_status_fn or ipc.status
    state = probe(timeout=0.5)
    target_pid = pid if pid is not None else os.getpid()
    if isinstance(state, dict) and state.get("running") and state.get("confuse_registered"):
        pids = state.get("confuse_pids") or []
        if not pids or target_pid in pids:
            return DaemonAudioSource(pid=target_pid)
    return DirectMicAudioSource(cfg=cfg)
