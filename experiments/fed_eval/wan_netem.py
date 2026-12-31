#!/usr/bin/env python3
"""TCP message transport with emulated one-way latency and loss.

TCP itself is reliable, so dropping bytes would only cause retransmission and
would not emulate message loss. This module adds an application-level,
stop-and-wait message layer on top of TCP: every message carries a sequence
number and requires an ACK. Messages and ACKs are independently lost with
``loss_prob``; each successful send waits for its ACK and retransmits on loss
or timeout. Latency is applied once per send, i.e. one-way per direction.
"""

from __future__ import annotations

import pickle
import random
import socket
import struct
import time
from typing import Any


def _recv_exact(sock: socket.socket, n: int) -> bytes:
    buf = bytearray()
    while len(buf) < n:
        chunk = sock.recv(n - len(buf))
        if not chunk:
            raise ConnectionError("short read")
        buf.extend(chunk)
    return bytes(buf)


def _recv_frame(sock: socket.socket) -> dict[str, Any]:
    (n,) = struct.unpack(">I", _recv_exact(sock, 4))
    return pickle.loads(_recv_exact(sock, n))


class Link:
    """Stop-and-wait reliable message link over a TCP socket.

    ``loss_prob`` is the probability that this endpoint's sent data frames or
    ACKs are discarded. ``latency_ms`` is a one-way delay applied before a
    successful send. Retries are bounded by ``max_retries``; the timeout covers
    one ACK wait.
    """

    def __init__(
        self,
        sock: socket.socket,
        loss_prob: float = 0.0,
        latency_ms: float = 0.0,
        timeout: float = 2.0,
        max_retries: int = 100,
        rng: random.Random | None = None,
    ) -> None:
        if not 0.0 <= loss_prob <= 1.0:
            raise ValueError("loss_prob must be in [0, 1]")
        if latency_ms < 0:
            raise ValueError("latency_ms must be non-negative")
        self.sock = sock
        self.loss_prob = float(loss_prob)
        self.latency_ms = float(latency_ms)
        self.timeout = float(timeout)
        self.max_retries = int(max_retries)
        self.rng = rng or random.Random()
        self.seq = 0
        self.last_seq = 0
        # Data frames can arrive on this socket while this endpoint is waiting
        # for its own ACK.  Buffer them (and ACK them) so the sender is not
        # interrupted by the next round's model; recv() drains them first.
        # Buffered by sequence number.  A frame can legitimately arrive before
        # the previous one if an ACK was lost and the sender retransmitted a
        # newer message while an older one was still in flight; do not abort
        # the whole round, just hold it until its predecessor arrives.
        self.pending: dict[int, Any] = {}
        self.stats = {
            "sent": 0,
            "dropped": 0,
            "retries": 0,
            "ack_timeouts": 0,
            "acks": 0,
            "received": 0,
            "duplicate": 0,
            "ack_sent": 0,
            "out_of_order": 0,
        }

    def _send_frame(self, frame: dict[str, Any]) -> bool:
        if self.rng.random() < self.loss_prob:
            self.stats["dropped"] += 1
            return False
        if self.latency_ms:
            time.sleep(self.latency_ms / 1000.0)
        payload = pickle.dumps(frame, protocol=pickle.HIGHEST_PROTOCOL)
        self.sock.sendall(struct.pack(">I", len(payload)) + payload)
        self.stats["sent"] += 1
        return True

    def _send_ack(self, seq: int) -> None:
        if self._send_frame({"type": "ack", "seq": seq}):
            self.stats["ack_sent"] += 1

    def send(self, obj: Any) -> None:
        """Send one application message and wait for its ACK."""
        self.seq += 1
        for _ in range(self.max_retries):
            if self._send_frame({"type": "data", "seq": self.seq, "obj": obj}):
                old_timeout = self.sock.gettimeout()
                self.sock.settimeout(self.timeout)
                try:
                    while True:
                        frame = _recv_frame(self.sock)
                        if frame.get("type") == "ack" and frame.get("seq") == self.seq:
                            self.stats["acks"] += 1
                            return
                        if frame.get("type") == "data":
                            # Incoming data while sending: ACK and buffer it.
                            seq = int(frame["seq"])
                            if seq <= self.last_seq:
                                self._send_ack(seq)
                                self.stats["duplicate"] += 1
                                continue
                            self.pending[seq] = frame["obj"]
                            self.stats["duplicate"] += 1
                            continue
                        # Unexpected ACK: ignore and keep waiting.
                except socket.timeout:
                    self.stats["ack_timeouts"] += 1
                finally:
                    self.sock.settimeout(old_timeout)
            else:
                self.stats["retries"] += 1
                time.sleep(0.005)
        raise TimeoutError(f"message seq {self.seq} not ACKed after {self.max_retries} attempts")

    def recv(self, timeout: float = 10.0) -> Any:
        """Receive one in-order application message, ACK it, and return payload.

        Sequence gaps are buffered rather than fatal: stop-and-wait senders
        can legitimately have a newer frame in flight while an older ACK is
        lost.  If the predecessor never arrives, raise after ``timeout`` so
        the caller can retry instead of hanging.
        """
        expected = self.last_seq + 1
        if expected in self.pending:
            obj = self.pending.pop(expected)
            self._send_ack(expected)
            self.last_seq = expected
            self.stats["received"] += 1
            return obj
        deadline = time.monotonic() + float(timeout)
        while time.monotonic() < deadline:
            frame = _recv_frame(self.sock)
            if frame.get("type") == "ack":
                # ACK for a message sent by this endpoint; not data.
                continue
            seq = int(frame["seq"])
            if seq <= self.last_seq:
                self._send_ack(seq)
                self.stats["duplicate"] += 1
                continue
            if seq == expected:
                self.last_seq = seq
                self._send_ack(seq)
                self.stats["received"] += 1
                return frame["obj"]
            self.pending[seq] = frame["obj"]
            self.stats["out_of_order"] += 1
        raise RuntimeError(
            f"timed out waiting for seq {expected}; buffered={sorted(self.pending)}"
        )