# Role: Single-instance guard for the ear daemon via an OS-level lock file.
# Inputs: Lock file path in the per-user state dir.
# Output: acquire() -> bool, release(); the lock is held for the daemon's lifetime.
# Threats: Stale lock after a crash blocking restarts, lock files leaking across users, releasing a lock this process never took.
# Stack: os, msvcrt (Windows), fcntl (POSIX)
from __future__ import annotations

import os
from pathlib import Path

if os.name == "nt":  # pragma: no cover - platform branch
    import msvcrt
else:  # pragma: no cover - platform branch
    import fcntl


class SingleInstance:
    def __init__(self, path: Path) -> None:
        self.path = path
        self._handle = None

    def acquire(self) -> bool:
        path = self.path
        path.parent.mkdir(parents=True, exist_ok=True)
        handle = open(path, "a+b")
        try:
            if os.name == "nt":
                handle.seek(0)
                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            handle.close()
            return False
        self._handle = handle
        return True

    def release(self) -> None:
        handle = self._handle
        if handle is None:
            return
        try:
            if os.name == "nt":
                handle.seek(0)
                msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
        except OSError:
            pass
        finally:
            handle.close()
            self._handle = None


def is_locked(path: Path) -> bool:
    """Probe whether another process currently holds the lock, without keeping it."""
    probe = SingleInstance(path)
    if probe.acquire():
        probe.release()
        return False
    return True
