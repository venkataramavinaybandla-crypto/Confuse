# Role: Tests for AudioSource auto-selection, DirectMicAudioSource resampling, and EarDaemon subscribe/unsubscribe/death audio forwarding.
# Inputs: Synthetic PCM/float32 frames, fake sounddevice, and an in-process EarDaemon over local IPC.
# Output: Pytest assertions verifying source selection, 16 kHz resampling, and exact daemon forwarding lifecycle.
# Threats: Flaky IPC port/pipe collisions, background threads outliving tests, false passes when frames leak after unsubscribe or crash.
# Stack: os, time, threading, multiprocessing.connection, numpy, pytest, confuse_in.audio, confuse_in.ear.daemon
from __future__ import annotations

import os
import threading
import time
from types import SimpleNamespace

import numpy as np
import pytest

from confuse_in import config, ipc, paths
from confuse_in.audio import (
    TARGET_SAMPLE_RATE,
    DaemonAudioSource,
    DirectMicAudioSource,
    resample_pcm16,
    select_audio_source,
)
from confuse_in.ear.daemon import EarDaemon


def test_select_audio_source_auto_logic():
    # No daemon -> DirectMicAudioSource
    src = select_audio_source(ipc_status_fn=lambda timeout=0.5: None)
    assert isinstance(src, DirectMicAudioSource)

    # Daemon running, Confuse NOT registered -> DirectMicAudioSource
    src = select_audio_source(ipc_status_fn=lambda timeout=0.5: {"running": True, "confuse_registered": False})
    assert isinstance(src, DirectMicAudioSource)

    # Daemon running, Confuse registered -> DaemonAudioSource
    src = select_audio_source(
        pid=1234,
        ipc_status_fn=lambda timeout=0.5: {"running": True, "confuse_registered": True, "confuse_pids": [1234]},
    )
    assert isinstance(src, DaemonAudioSource)


def test_resample_pcm16_converts_48k_to_16k():
    # 20 ms at 48 kHz = 960 samples -> 20 ms at 16 kHz = 320 samples (640 bytes)
    t = np.arange(960, dtype=np.float32) / 48000.0
    sine = (np.sin(2 * np.pi * 440.0 * t) * 10000.0).astype("<i2").tobytes()
    out = resample_pcm16(sine, 48000, TARGET_SAMPLE_RATE)
    assert len(out) == 320 * 2


def test_direct_mic_resamples_when_16k_unsupported():
    class FakeStream:
        def __init__(self, cb, samplerate, blocksize):
            self.cb = cb
            self.samplerate = samplerate
            self.blocksize = blocksize
            self.stopped = False

        def start(self):
            frame = np.ones((self.blocksize, 1), dtype="<i2") * 1000
            self.cb(frame, self.blocksize, None, None)

        def stop(self):
            self.stopped = True

        def close(self):
            pass

    class FakeSD:
        def query_devices(self, device=None, kind=None):
            return {"name": "fake-48k", "default_samplerate": 48000.0}

        def InputStream(self, samplerate, blocksize, channels, dtype, device, callback):
            if samplerate == 16000:
                raise RuntimeError("16kHz not supported")
            return FakeStream(callback, samplerate, blocksize)

    src = DirectMicAudioSource(cfg={"audio": {"frame_ms": 20}}, sd_module=FakeSD())
    src.start()
    try:
        pcm = src.read(timeout=1.0)
        assert pcm is not None
        assert len(pcm) == 320 * 2  # 20 ms @ 16 kHz mono int16
    finally:
        src.stop()


def test_daemon_audio_forwarding_lifecycle(tmp_path, monkeypatch):
    # Isolate IPC address & authkey in tmp_path
    pipe_name = rf"\\.\pipe\confuse-test-{os.getpid()}-{int(time.monotonic() * 1000)}"
    if os.name == "nt":
        monkeypatch.setattr(paths, "ipc_address", lambda: pipe_name)
    else:
        sock = str(tmp_path / "ear.sock")
        monkeypatch.setattr(paths, "ipc_address", lambda: sock)
    monkeypatch.setattr(paths, "state_dir", lambda: tmp_path)
    monkeypatch.setattr(paths, "authkey", lambda: b"test-authkey-123456")

    class FakeHandle:
        samplerate = 16000
        blocksize = 320
        device = "fake-mic"

        def read_frame(self):
            time.sleep(0.02)
            return np.full(320, 0.05, dtype=np.float32)

        def close(self):
            pass

    monkeypatch.setattr("confuse_in.ear.daemon.open_input", lambda cfg: FakeHandle())

    cfg = config.load(tmp_path / "config.json")
    daemon = EarDaemon(cfg)
    listener = ipc.listener()
    t_serve = threading.Thread(target=daemon._serve, args=(listener,), daemon=True)
    t_audio = threading.Thread(target=daemon._audio_loop, daemon=True)
    t_serve.start()
    t_audio.start()

    try:
        # 1. Subscribing without registration must be rejected
        unreg = ipc.connect(timeout=2.0)
        unreg.send({"type": "subscribe_audio", "pid": os.getpid()})
        assert unreg.poll(1.0)
        reply = unreg.recv()
        assert reply["type"] == "error"
        unreg.close()

        # 2. Register Confuse, then subscribe via DaemonAudioSource
        reg = ipc.connect(timeout=2.0)
        reg.send({"type": "register", "pid": os.getpid(), "spawned": False})
        assert reg.poll(1.0)
        assert reg.recv()["type"] == "registered"

        src = DaemonAudioSource(pid=os.getpid())
        src.start()
        frame = src.read(timeout=1.5)
        assert frame is not None
        assert len(frame) == 640
        # Clap detector still receives RMS frames independently
        assert len(daemon._recent_rms) > 0

        # 3. Unsubscribe stops forwarding immediately
        src.stop()
        with daemon._audio_subs_lock:
            assert len(daemon._audio_subs) == 0

        # 4. Re-subscribe, then Confuse dies (reg connection closes) -> forwarding stops immediately
        src2 = DaemonAudioSource(pid=os.getpid())
        src2.start()
        assert src2.read(timeout=1.5) is not None
        reg.close()
        deadline = time.monotonic() + 2.0
        while time.monotonic() < deadline:
            with daemon._audio_subs_lock:
                if len(daemon._audio_subs) == 0:
                    break
            time.sleep(0.05)
        with daemon._audio_subs_lock:
            assert len(daemon._audio_subs) == 0
        src2.stop()
    finally:
        daemon._stop.set()
        try:
            listener.close()
        except OSError:
            pass
