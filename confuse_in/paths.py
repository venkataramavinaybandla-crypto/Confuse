# Role: Resolves every per-user path Confuse uses (state, config, logs, PID, lock, IPC address, authkey).
# Inputs: platformdirs user directories, getpass user name, filesystem.
# Output: Path objects and the IPC address string; creates directories and the authkey file on demand.
# Threats: World-readable authkey, stale socket file blocking bind, PID/state dir collision between users, unhandled filesystem errors on locked-down home dirs.
# Stack: os, hashlib, getpass, pathlib, platformdirs
from __future__ import annotations

import getpass
import hashlib
import os
import secrets
from pathlib import Path

from platformdirs import user_config_dir, user_log_dir, user_state_dir

APP_NAME = "confuse-in"


def state_dir() -> Path:
    path = Path(user_state_dir(APP_NAME, appauthor=False))
    path.mkdir(parents=True, exist_ok=True)
    return path


def config_dir() -> Path:
    path = Path(user_config_dir(APP_NAME, appauthor=False))
    path.mkdir(parents=True, exist_ok=True)
    return path


def log_dir() -> Path:
    path = Path(user_log_dir(APP_NAME, appauthor=False))
    path.mkdir(parents=True, exist_ok=True)
    return path


def config_path() -> Path:
    return config_dir() / "config.json"


def pid_path() -> Path:
    return state_dir() / "ear.pid"


def lock_path() -> Path:
    return state_dir() / "ear.lock"


def daemon_log_path() -> Path:
    return log_dir() / "ear.log"


def socket_path() -> Path:
    return state_dir() / "ear.sock"


def _user_tag() -> str:
    name = getpass.getuser() or "user"
    return hashlib.sha1(name.encode("utf-8", "replace")).hexdigest()[:10]


def ipc_address() -> str:
    """Named pipe on Windows, Unix domain socket elsewhere; never a network interface."""
    if os.name == "nt":
        return rf"\\.\pipe\{APP_NAME}-ear-{_user_tag()}"
    return str(socket_path())


def authkey_path() -> Path:
    return state_dir() / "ipc.key"


def authkey() -> bytes:
    """Return the shared IPC authkey, creating it once with owner-only permissions."""
    path = authkey_path()
    try:
        data = path.read_text(encoding="ascii").strip()
        if data:
            return data.encode("ascii")
    except FileNotFoundError:
        pass
    key = secrets.token_hex(32)
    try:
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    except FileExistsError:
        return authkey_path().read_text(encoding="ascii").strip().encode("ascii")
    with os.fdopen(fd, "w", encoding="ascii") as handle:
        handle.write(key)
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass
    return key.encode("ascii")
