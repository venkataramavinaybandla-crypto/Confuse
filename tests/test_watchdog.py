# Role: Unit tests for the daemon's dead-Confuse watchdog (heartbeat timeout plus PID liveness).
# Inputs: Synthetic client records and a fake pid_alive function.
# Output: Assertions on which clients are pruned and how live-but-silent clients are re-granted.
# Threats: A hung-but-alive app being dropped mid-session, a crashed app keeping the decoder in close mode forever.
# Stack: pytest, confuse_in.ear.daemon
from __future__ import annotations

from confuse_in.ear.daemon import Client, prune_clients

TIMEOUT = 3.5


class FakeConn:
    def close(self) -> None:
        pass


def make_client(pid: int, last_seen: float) -> Client:
    return Client(conn=FakeConn(), pid=pid, spawned=False, last_seen=last_seen)


def test_recent_heartbeat_keeps_client():
    clients = {1: make_client(10, last_seen=9.0)}
    assert prune_clients(clients, now=10.0, timeout=TIMEOUT, pid_alive=lambda pid: True) == []


def test_timed_out_dead_process_is_pruned():
    clients = {1: make_client(10, last_seen=0.0)}
    assert prune_clients(clients, now=10.0, timeout=TIMEOUT, pid_alive=lambda pid: False) == [1]


def test_timed_out_live_process_gets_grace():
    clients = {1: make_client(10, last_seen=0.0)}
    pruned = prune_clients(clients, now=10.0, timeout=TIMEOUT, pid_alive=lambda pid: True)
    assert pruned == []
    assert clients[1].last_seen == 10.0
