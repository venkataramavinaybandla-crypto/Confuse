# Role: Local IPC between the CLI/app and the ear daemon (named pipe on Windows, Unix socket elsewhere).
# Inputs: Message dicts from confuse_in.cli/confuse_in.app; authkey file in the state dir.
# Output: Client connections, a server listener, and typed request/response helpers.
# Threats: Unauthenticated local clients, blocking reads stalling the caller, stale sockets after a crash, unhandled EOF on daemon exit, protocol drift between sender and receiver.
# Stack: multiprocessing.connection, socket, os, confuse_in.paths
from __future__ import annotations

import os
import socket
import time
from typing import Any

from multiprocessing.connection import Client, Listener

from confuse_in import paths

CONNECT_TIMEOUT = 2.0


class IpcError(RuntimeError):
    pass


def listener() -> Listener:
    address = paths.ipc_address()
    if os.name != "nt":
        # A leftover socket file from a crashed daemon would block bind().
        try:
            os.unlink(address)
        except FileNotFoundError:
            pass
    try:
        return Listener(address, family="AF_PIPE" if os.name == "nt" else "AF_UNIX", authkey=paths.authkey())
    except OSError as exc:
        raise IpcError(f"cannot listen on {address}: {exc}") from exc


def connect(timeout: float = CONNECT_TIMEOUT):
    address = paths.ipc_address()
    deadline = time.monotonic() + timeout
    last: Exception | None = None
    while time.monotonic() < deadline:
        try:
            return Client(
                address,
                family="AF_PIPE" if os.name == "nt" else "AF_UNIX",
                authkey=paths.authkey(),
            )
        except (FileNotFoundError, ConnectionRefusedError, OSError, EOFError) as exc:
            last = exc
            time.sleep(0.05)
    raise IpcError(f"ear daemon not reachable: {last}")


def request(message: dict[str, Any], timeout: float = CONNECT_TIMEOUT, reply: bool = True) -> dict[str, Any] | None:
    conn = connect(timeout)
    try:
        conn.send(message)
        if not reply:
            return None
        if not conn.poll(min(timeout, 3.0)):
            raise IpcError("ear daemon did not answer in time")
        return conn.recv()
    finally:
        conn.close()


def status(timeout: float = 0.8) -> dict[str, Any] | None:
    try:
        reply = request({"type": "status"}, timeout=timeout)
    except (IpcError, EOFError, OSError):
        return None
    if not reply or reply.get("type") != "status":
        return None
    return reply


def daemon_alive() -> bool:
    """Cheap liveness probe used by `listen on` and `listen off`."""
    if os.name != "nt" and not socket_path_exists():
        return False
    return status(timeout=0.5) is not None


def socket_path_exists() -> bool:
    return os.path.exists(paths.ipc_address())
