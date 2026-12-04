# Role: The detached ear daemon: owns the mic, runs the clap detector/decoder, forwards audio to subscribed Confuse clients, serves local IPC.
# Inputs: User config, microphone frames, IPC messages (register/unregister/heartbeat/close/status/inject/shutdown/subscribe_audio/unsubscribe_audio).
# Output: launch and close actions, a status reply, optional PCM16 IPC audio frames while subscribed, PID/lock files, and daemon log lines; never audio on disk or network.
# Threats: Two daemons fighting for the mic, a crashed app leaving stale "running" or subscribed state, slow IPC audio reader stalling clap detection, launch storm, PID reuse.
# Stack: os, sys, time, queue, threading, collections, dataclasses, psutil, confuse_in.{paths,config,ipc,lock}, confuse_in.ear.{audio,detector,decoder}, confuse_in.platform
from __future__ import annotations

import os
import queue
import signal
import sys
import threading
import time
from collections import deque
from dataclasses import dataclass, field
from multiprocessing.connection import Connection
from typing import Any

import psutil

from confuse_in import config, ipc, lock, paths
from confuse_in.ear.audio import (
    AudioUnavailable,
    InputHandle,
    float32_to_pcm16,
    open_input,
    resample_float32,
    rms,
)
from confuse_in.ear.decoder import CLOSE, LAUNCH, ClapDecoder
from confuse_in.ear.detector import ClapDetector
from confuse_in.platform import launch_confuse

AUDIO_RETRY_SECONDS = 10.0
CLOSE_GUARD_SECONDS = 5.0


def _log(message: str) -> None:
    stamp = time.strftime("%Y-%m-%d %H:%M:%S")
    print(f"{stamp} {message}", flush=True)


@dataclass
class Client:
    conn: Connection
    pid: int
    spawned: bool
    last_seen: float = field(default_factory=time.monotonic)


@dataclass
class _Event:
    kind: str
    payload: Any = None


@dataclass
class _AudioSub:
    conn: Connection
    owner_conn: Connection
    pid: int
    queue: queue.Queue[bytes | None] = field(default_factory=lambda: queue.Queue(maxsize=128))
    active: bool = True


def prune_clients(
    clients: dict[Any, Client], now: float, timeout: float, pid_alive=psutil.pid_exists
) -> list[Any]:
    """Pure watchdog: drop clients whose process died or stopped heartbeating."""
    dead = []
    for key, client in clients.items():
        if now - client.last_seen <= timeout:
            continue
        if client.pid and pid_alive(client.pid):
            client.last_seen = now  # process still alive: grant grace
        else:
            dead.append(key)
    return dead


class EarDaemon:
    def __init__(self, cfg: dict[str, Any]) -> None:
        self.cfg = cfg
        self.detector = ClapDetector.from_config(cfg)
        self.decoder = ClapDecoder.from_config(cfg)
        self.clients: dict[Any, Client] = {}
        self._clients_lock = threading.Lock()
        self._audio_subs: dict[Connection, _AudioSub] = {}
        self._audio_subs_lock = threading.Lock()
        self._events: queue.Queue[_Event] = queue.Queue()
        self._frames: queue.Queue[tuple[float, float]] = queue.Queue(maxsize=512)
        self._stop = threading.Event()
        self._started = time.monotonic()
        self._audio: InputHandle | None = None
        self._audio_error: str | None = None
        self._next_audio_attempt = 0.0
        self._last_launch = 0.0
        self._close_guard_until = 0.0
        ring_frames = int(
            float(cfg.get("audio", {}).get("ring_seconds", 3))
            * 1000
            / max(1, int(cfg.get("audio", {}).get("frame_ms", 20)))
        )
        self._recent_rms: deque[float] = deque(maxlen=max(1, ring_frames))

    # ---------------------------------------------------------------- lifecycle
    def run(self) -> None:
        self._install_signals()
        listener = ipc.listener()
        threading.Thread(target=self._serve, args=(listener,), daemon=True, name="ear-ipc").start()
        threading.Thread(target=self._audio_loop, daemon=True, name="ear-audio").start()
        _log(f"ear daemon started (pid {os.getpid()})")
        try:
            self._loop()
        finally:
            self._shutdown(listener)

    def _install_signals(self) -> None:
        def stop(_sig, _frame):
            self._stop.set()

        for sig in (signal.SIGINT, signal.SIGTERM):
            try:
                signal.signal(sig, stop)
            except (ValueError, OSError):
                pass

    def _loop(self) -> None:
        timeout = float(self.cfg.get("heartbeat", {}).get("timeout_seconds", 3.5))
        while not self._stop.is_set():
            try:
                event = self._events.get(timeout=0.05)
            except queue.Empty:
                event = None
            if event is not None:
                self._handle_event(event)
            self._drain_frames()
            self._watchdog(timeout)
            if self._stop.is_set():
                break

    def _shutdown(self, listener) -> None:
        with self._audio_subs_lock:
            subs = list(self._audio_subs.values())
            self._audio_subs.clear()
        for sub in subs:
            sub.active = False
            try:
                sub.queue.put_nowait(None)
            except queue.Full:
                pass
        with self._clients_lock:
            clients = list(self.clients.values())
            self.clients.clear()
        for client in clients:
            try:
                client.conn.close()
            except OSError:
                pass
        if self._audio is not None:
            self._audio.close()
        try:
            listener.close()
        except OSError:
            pass
        _log("ear daemon stopping")
        try:
            paths.pid_path().unlink()
        except FileNotFoundError:
            pass
        except OSError:
            pass
        if os.name != "nt":
            try:
                os.unlink(paths.ipc_address())
            except OSError:
                pass
        _log("ear daemon stopped")
        # Listener accept threads may still be blocked; skip interpreter teardown delays.
        os._exit(0)

    # -------------------------------------------------------------------- audio
    def _audio_loop(self) -> None:
        while not self._stop.is_set():
            if self._audio is None:
                now = time.monotonic()
                if now < self._next_audio_attempt:
                    time.sleep(0.1)
                    continue
                try:
                    self._audio = open_input(self.cfg)
                    self._audio_error = None
                    _log(f"microphone opened: {self._audio.device} @ {self._audio.samplerate} Hz")
                except AudioUnavailable as exc:
                    self._audio_error = str(exc)
                    self._next_audio_attempt = now + AUDIO_RETRY_SECONDS
                    _log(f"microphone unavailable: {exc} (retrying)")
                    continue
            handle = self._audio
            try:
                frame = handle.read_frame()
            except Exception as exc:  # device unplugged or PortAudio error
                self._audio_error = f"read failed: {exc}"
                _log(f"microphone read failed: {exc}")
                handle.close()
                self._audio = None
                self._next_audio_attempt = time.monotonic() + AUDIO_RETRY_SECONDS
                continue
            r = rms(frame)
            self._recent_rms.append(r)
            try:
                self._frames.put_nowait((r, time.monotonic()))
            except queue.Full:
                try:
                    self._frames.get_nowait()
                    self._frames.put_nowait((r, time.monotonic()))
                except queue.Empty:
                    pass
            with self._audio_subs_lock:
                subs = [s for s in self._audio_subs.values() if s.active]
            if subs:
                resampled = resample_float32(frame, handle.samplerate, 16000) if handle.samplerate != 16000 else frame
                pcm = float32_to_pcm16(resampled)
                for sub in subs:
                    try:
                        sub.queue.put_nowait(pcm)
                    except queue.Full:
                        try:
                            sub.queue.get_nowait()
                            sub.queue.put_nowait(pcm)
                        except queue.Empty:
                            pass

    def _drain_frames(self) -> None:
        while True:
            try:
                rms, t = self._frames.get_nowait()
            except queue.Empty:
                return
            clap_t = self.detector.process(rms, t)
            if clap_t is not None:
                _log(f"clap (peak rms {self.detector.last_clap_peak:.3f}, floor {self.detector.noise_floor:.5f})")
                action = self.decoder.feed(clap_t)
                if action == LAUNCH:
                    self._do_launch()
                elif action == CLOSE:
                    self._do_close()

    # ------------------------------------------------------------------ actions
    def _do_launch(self) -> None:
        now = time.monotonic()
        if now - self._last_launch < 1.0:
            return
        self._last_launch = now
        ok, detail = launch_confuse()
        if ok:
            _log(f"launch: opened {detail}")
        else:
            _log(f"launch failed: {detail}")

    def _do_close(self) -> None:
        now = time.monotonic()
        if now < self._close_guard_until:
            return
        self._close_guard_until = now + CLOSE_GUARD_SECONDS
        with self._clients_lock:
            clients = list(self.clients.values())
        for client in clients:
            try:
                client.conn.send({"type": "close"})
            except (OSError, EOFError):
                continue
        _log(f"close: asked {len(clients)} Confuse instance(s) to exit")

    def _handle_event(self, event: _Event) -> None:
        if event.kind == "launch":
            self._do_launch()
        elif event.kind == "close":
            self._do_close()

    def _watchdog(self, timeout: float) -> None:
        now = time.monotonic()
        with self._clients_lock:
            dead = prune_clients(self.clients, now, timeout)
            dead_conns: list[Connection] = []
            for key in dead:
                client = self.clients.pop(key, None)
                if client is not None:
                    dead_conns.append(client.conn)
                    try:
                        client.conn.close()
                    except OSError:
                        pass
            registered = bool(self.clients)
        for dconn in dead_conns:
            self._drop_audio_subs_for_owner(dconn)
        if registered != self.decoder.running:
            self.decoder.set_running(registered)
            if not registered:
                _log("Confuse is no longer running: decoder back to launch mode")

    # ---------------------------------------------------------------------- IPC
    def _serve(self, listener) -> None:
        while not self._stop.is_set():
            try:
                conn = listener.accept()
            except (OSError, EOFError):
                if self._stop.is_set():
                    return
                time.sleep(0.05)
                continue
            threading.Thread(target=self._client_loop, args=(conn,), daemon=True).start()

    def _client_loop(self, conn: Connection) -> None:
        registered_key: Any = None
        try:
            while not self._stop.is_set():
                if not conn.poll(0.5):
                    continue
                message = conn.recv()
                if not isinstance(message, dict):
                    continue
                kind = message.get("type")
                if kind == "register":
                    client = Client(
                        conn=conn,
                        pid=int(message.get("pid") or 0),
                        spawned=bool(message.get("spawned")),
                    )
                    with self._clients_lock:
                        self.clients[conn] = client
                    registered_key = conn
                    self.decoder.set_running(True)
                    _log(f"Confuse registered (pid {client.pid}, spawned={client.spawned})")
                    conn.send({"type": "registered", "status": self._status_payload()})
                elif kind == "unregister":
                    self._drop_client(conn)
                elif kind == "heartbeat":
                    with self._clients_lock:
                        client = self.clients.get(conn)
                        if client is not None:
                            client.last_seen = time.monotonic()
                    conn.send({"type": "heartbeat_ack"})
                elif kind == "status":
                    conn.send({"type": "status", **self._status_payload()})
                elif kind == "close":
                    conn.send({"type": "accepted"})
                    self._events.put(_Event("close"))
                elif kind == "inject":
                    conn.send({"type": "injected", "actions": self._inject(str(message.get("kind", "")))})
                elif kind == "subscribe_audio":
                    owner_conn: Connection | None = None
                    owner_pid = 0
                    with self._clients_lock:
                        if conn in self.clients:
                            owner_conn = conn
                            owner_pid = self.clients[conn].pid
                        else:
                            req_pid = int(message.get("pid") or 0)
                            if req_pid:
                                for c in self.clients.values():
                                    if c.pid == req_pid:
                                        owner_conn = c.conn
                                        owner_pid = c.pid
                                        break
                    if owner_conn is None:
                        conn.send({"type": "error", "detail": "not registered"})
                    else:
                        sub = _AudioSub(conn=conn, owner_conn=owner_conn, pid=owner_pid)
                        with self._audio_subs_lock:
                            old = self._audio_subs.pop(conn, None)
                            if old is not None:
                                old.active = False
                            self._audio_subs[conn] = sub
                        conn.send({"type": "audio_subscribed", "sample_rate": 16000, "channels": 1, "sample_width": 2})
                        threading.Thread(target=self._send_audio_loop, args=(sub,), daemon=True, name="ear-audio-fwd").start()
                        _log(f"audio forwarding started (pid {owner_pid})")
                elif kind == "unsubscribe_audio":
                    self._drop_audio_sub(conn)
                    conn.send({"type": "audio_unsubscribed"})
                elif kind == "shutdown":
                    conn.send({"type": "bye"})
                    self._stop.set()
                else:
                    conn.send({"type": "error", "detail": f"unknown message {kind!r}"})
        except (EOFError, OSError, ValueError):
            pass
        finally:
            self._drop_audio_sub(conn)
            if registered_key is not None:
                self._drop_client(registered_key)
            try:
                conn.close()
            except OSError:
                pass

    def _send_audio_loop(self, sub: _AudioSub) -> None:
        while sub.active and not self._stop.is_set():
            try:
                pcm = sub.queue.get(timeout=0.2)
            except queue.Empty:
                continue
            if pcm is None or not sub.active:
                break
            try:
                sub.conn.send({"type": "audio_frame", "data": pcm})
            except (EOFError, OSError, ValueError):
                break
        self._drop_audio_sub(sub.conn)

    def _drop_audio_sub(self, conn: Connection) -> None:
        with self._audio_subs_lock:
            sub = self._audio_subs.pop(conn, None)
        if sub is not None:
            sub.active = False
            try:
                sub.queue.put_nowait(None)
            except queue.Full:
                pass
            _log(f"audio forwarding stopped (pid {sub.pid})")

    def _drop_audio_subs_for_owner(self, owner_conn: Connection) -> None:
        with self._audio_subs_lock:
            targets = [c for c, s in self._audio_subs.items() if s.owner_conn is owner_conn]
            removed = [self._audio_subs.pop(c) for c in targets]
        for sub in removed:
            sub.active = False
            try:
                sub.queue.put_nowait(None)
            except queue.Full:
                pass
            _log(f"audio forwarding stopped (owner pid {sub.pid} gone)")

    def _drop_client(self, conn) -> None:
        self._drop_audio_subs_for_owner(conn)
        with self._clients_lock:
            client = self.clients.pop(conn, None)
            remaining = bool(self.clients)
        if client is not None:
            _log(f"Confuse unregistered (pid {client.pid})")
        if not remaining:
            self.decoder.set_running(False)

    def _inject(self, kind: str) -> list[str]:
        """Test hook: feed synthetic claps exactly like the detector would."""
        count = {"double": 2, "triple": 3}.get(kind)
        if count is None:
            return []
        now = time.monotonic()
        actions: list[str] = []
        for i in range(count):
            action = self.decoder.feed(now + 0.2 * i)
            if action == LAUNCH:
                actions.append(LAUNCH)
                self._do_launch()
            elif action == CLOSE:
                actions.append(CLOSE)
                self._do_close()
        return actions

    def _status_payload(self) -> dict[str, Any]:
        with self._clients_lock:
            pids = [client.pid for client in self.clients.values()]
            pids = [pid for pid in pids if pid]
        return {
            "running": True,
            "pid": os.getpid(),
            "uptime_seconds": round(time.monotonic() - self._started, 1),
            "device": self._audio.device if self._audio else None,
            "audio_error": self._audio_error,
            "noise_floor": round(self.detector.noise_floor, 6),
            "calibrated": self.detector.calibrated,
            "confuse_registered": bool(pids),
            "confuse_pids": pids,
        }


def main() -> int:
    paths.state_dir()
    instance = lock.SingleInstance(paths.lock_path())
    if not instance.acquire():
        print("Confuse ear daemon is already running.")
        return 1
    paths.pid_path().write_text(str(os.getpid()), encoding="ascii")
    daemon = EarDaemon(config.load())
    try:
        daemon.run()
    except Exception as exc:
        _log(f"ear daemon crashed: {exc!r}")
        raise
    finally:
        try:
            paths.pid_path().unlink()
        except OSError:
            pass
        instance.release()
    return 0


if __name__ == "__main__":
    sys.exit(main())
