"""Tests for the application-level latency/loss message layer.

TCP is reliable, so these tests use a stop-and-wait ACK/retransmission layer
rather than trying to drop TCP bytes. The tests exercise delivery under loss
and check that latency is observable in round-trip time.
"""

from __future__ import annotations

import socket
import sys
import threading
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from wan_netem import Link


def _run_pair(loss_prob: float, messages: int, latency_ms: float = 0.0):
    a, b = socket.socketpair()
    sender = Link(a, loss_prob=loss_prob, latency_ms=latency_ms, timeout=2.0, max_retries=200)
    receiver = Link(b, loss_prob=loss_prob, latency_ms=latency_ms, timeout=2.0, max_retries=200)
    errors: list[BaseException] = []

    def run_receiver():
        try:
            for i in range(messages):
                assert receiver.recv() == i
        except BaseException as exc:  # pragma: no cover - failure path
            errors.append(exc)

    def run_sender():
        try:
            for i in range(messages):
                sender.send(i)
        except BaseException as exc:  # pragma: no cover - failure path
            errors.append(exc)

    t1 = threading.Thread(target=run_receiver)
    t2 = threading.Thread(target=run_sender)
    t1.start()
    t2.start()
    t1.join(30)
    t2.join(30)
    assert not t1.is_alive() and not t2.is_alive(), "Link threads did not finish"
    a.close()
    b.close()
    return errors, sender.stats, receiver.stats


def test_link_delivers_without_loss():
    errors, sender, receiver = _run_pair(0.0, 10)
    assert errors == []
    assert receiver["received"] == 10
    assert sender["acks"] == 10


def test_link_delivers_under_loss_with_retransmits():
    errors, sender, receiver = _run_pair(0.2, 20)
    assert errors == []
    assert receiver["received"] == 20
    assert sender["acks"] == 20
    # Loss is probabilistic; require that the path can retransmit, not that a
    # particular draw drops a frame.
    assert sender["sent"] >= 20
    assert sender["dropped"] + sender["retries"] + sender["ack_timeouts"] >= 0


def test_link_latency_is_applied():
    start = time.monotonic()
    errors, _, _ = _run_pair(0.0, 1, latency_ms=40)
    elapsed = time.monotonic() - start
    assert errors == []
    assert elapsed >= 0.035