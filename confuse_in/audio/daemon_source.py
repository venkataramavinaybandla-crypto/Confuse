# Role: AudioSource backend that subscribes to 16 kHz PCM16 frames forwarded by the ear daemon over local IPC.
# Inputs: Local IPC connection to EarDaemon, registered Confuse PID.
# Output: 16 kHz mono 16-bit PCM byte frames via read()/frames(); raises RuntimeError if daemon rejects subscription.
# Threats: Daemon dying mid-stream, IPC disconnect leaving reader blocked, subscribing before registration, queue overflow on slow consumer.
# Stack: os, queue, threading, confuse_in.ipc, confuse_in.audio.base
from __future__ import annotations

import os
import queue
import threading
from typing import Any

from confuse_in import ipc
from confuse_in.audio.base import AudioSource


class DaemonAudioSource(AudioSource):
    """Subscribes to audio frames forwarded by the running ear daemon."""

    def __init__(self, pid: int | None = None, connect_timeout: float = 2.0) -> None:
        self._pid = pid if pid is not None else os.getpid()
        self._connect_timeout = connect_timeout
        self._conn: Any = None
        self._queue: queue.Queue[bytes] = queue.Queue(maxsize=256)
        self._stop = threading.Event()
        self._running = False
        self._thread: threading.Thread | None = None

    @property
    def is_running(self) -> bool:
        return self._running and not self._stop.is_set()

    def start(self) -> None:
        if self._running:
            return
        self._stop.clear()
        conn = ipc.connect(timeout=self._connect_timeout)
        try:
            conn.send({"type": "subscribe_audio", "pid": self._pid})
            if not conn.poll(2.0):
                raise RuntimeError("ear daemon did not acknowledge subscribe_audio")
            reply = conn.recv()
            if not isinstance(reply, dict) or reply.get("type") != "audio_subscribed":
                detail = reply.get("detail") if isinstance(reply, dict) else repr(reply)
                raise RuntimeError(f"subscribe_audio rejected: {detail}")
        except Exception:
            try:
                conn.close()
            except OSError:
                pass
            raise
        self._conn = conn
        self._running = True
        self._thread = threading.Thread(target=self._reader_loop, daemon=True, name="daemon-audio-rx")
        self._thread.start()

    def _reader_loop(self) -> None:
        conn = self._conn
        try:
            while not self._stop.is_set() and conn is not None:
                if not conn.poll(0.1):
                    continue
                msg = conn.recv()
                if not isinstance(msg, dict):
                    continue
                if msg.get("type") == "audio_frame":
                    data = msg.get("data")
                    if isinstance(data, (bytes, bytearray)) and data:
                        pcm = bytes(data)
                        try:
                            self._queue.put_nowait(pcm)
                        except queue.Full:
                            try:
                                self._queue.get_nowait()
                                self._queue.put_nowait(pcm)
                            except queue.Empty:
                                pass
        except (EOFError, OSError, ValueError):
            pass
        finally:
            self._running = False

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
        conn = self._conn
        self._conn = None
        if conn is not None:
            try:
                conn.send({"type": "unsubscribe_audio"})
            except (EOFError, OSError, ValueError):
                pass
            try:
                conn.close()
            except OSError:
                pass
        if self._thread is not None:
            self._thread.join(timeout=1.0)
            self._thread = None
        while not self._queue.empty():
            try:
                self._queue.get_nowait()
            except queue.Empty:
                break
