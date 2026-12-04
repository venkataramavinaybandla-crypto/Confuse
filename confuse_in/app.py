# Role: Minimal Confuse app for Phases 1-2: register with the ear daemon, hold an inactive-until-session VoiceInput, and exit on close.
# Inputs: Local IPC messages (registered/close/heartbeat_ack), CONFUSE_DAEMON_SPAWNED marker, optional active session, stdin/SIGINT.
# Output: Status lines at start/exit; exit code 0 on graceful close; window closes only if daemon spawned it; voice stays off without a session.
# Threats: Registering twice, voice activating before a session starts, heartbeat starvation, blocking forever when daemon dies, closing user terminal.
# Stack: os, sys, time, confuse_in.{ipc,platform,voice}
from __future__ import annotations

import os
import sys
import time

from confuse_in import ipc
from confuse_in.platform import close_own_window, spawned_by_daemon
from confuse_in.voice import SessionHandle, VoiceInput

EXIT_LINE = "Confuse: session closed. Goodbye."


def create_app_voice(session: SessionHandle | None = None, on_command=None) -> VoiceInput:
    """Create VoiceInput; starts it only if an active session is provided."""
    voice = VoiceInput(on_command=on_command)
    if session is not None and session.active:
        voice.start(session)
    return voice


def _report_unavailable(exc: Exception) -> int:
    print(f"Confuse: ear daemon not reachable ({exc}); claps will not reach this session.", flush=True)
    print("Confuse: waiting (Ctrl+C to exit).", flush=True)
    try:
        while True:
            time.sleep(0.5)
    except KeyboardInterrupt:
        print(EXIT_LINE, flush=True)
    return 0


def main() -> int:
    spawned = spawned_by_daemon()
    try:
        conn = ipc.connect(timeout=3.0)
    except Exception as exc:
        if spawned:
            print("Confuse: started by the ear daemon but could not register.", flush=True)
        return _report_unavailable(exc)

    try:
        conn.send({"type": "register", "pid": os.getpid(), "spawned": spawned})
        reply = conn.recv() if conn.poll(3.0) else {}
        state = reply.get("status", {}) if isinstance(reply, dict) else {}
        daemon_pid = state.get("pid", "?")
        print(
            f"Confuse: ear daemon connected (pid {daemon_pid}); "
            f"mic {'ready' if state.get('device') else 'unavailable'}. Waiting for claps.",
            flush=True,
        )
    except (OSError, EOFError):
        conn.close()
        return _report_unavailable(RuntimeError("registration failed"))

    interval = 1.0
    last_beat = 0.0
    lost = False
    try:
        while True:
            if conn.poll(0.25):
                try:
                    message = conn.recv()
                except (EOFError, OSError):
                    if not lost:
                        print("Confuse: ear daemon went away; session stays open.", flush=True)
                        lost = True
                    time.sleep(0.25)
                    continue
                if isinstance(message, dict) and message.get("type") == "close":
                    return _finish(conn, spawned)
            if not lost and time.monotonic() - last_beat >= interval:
                try:
                    conn.send({"type": "heartbeat"})
                    last_beat = time.monotonic()
                except (OSError, EOFError):
                    lost = True
    except KeyboardInterrupt:
        print(EXIT_LINE, flush=True)
        return _finish(conn, spawned)


def _finish(conn, spawned: bool) -> int:
    try:
        conn.send({"type": "unregister", "pid": os.getpid()})
    except (OSError, EOFError):
        pass
    try:
        conn.close()
    except OSError:
        pass
    if spawned:
        close_own_window()
    print(EXIT_LINE, flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
