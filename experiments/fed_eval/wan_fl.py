#!/usr/bin/env python3
"""Real-network federated averaging over TCP.

Server: listens, broadcasts the global model each round, collects client updates,
averages, and evaluates on a held-out linear regression split.
Client: trains on its own deterministic shard, sends the updated model back.

This uses actual sockets/pickled tensors, not in-process sleeps. Run the server
on one host and clients on another for a real WAN path.

Latency and loss are emulated at the application-message layer by
`wan_netem.Link`: TCP remains the byte transport, while each model message and
ACK gets a sequence number and retransmission. `--latency-ms` adds one-way
delay on sends; `--loss-prob` drops each data frame or ACK on this endpoint's
sends and the sender retries after `--ack-timeout` (bounded by
`--max-retries`).
"""

from __future__ import annotations

import argparse
import json
import os
import pickle
import socket
import struct
import threading
import time
from pathlib import Path

import torch

from wan_netem import Link


def recv_exact(sock: socket.socket, n: int) -> bytes:
    buf = bytearray()
    while len(buf) < n:
        chunk = sock.recv(n - len(buf))
        if not chunk:
            raise ConnectionError("short read")
        buf.extend(chunk)
    return bytes(buf)


def send_msg(sock: socket.socket, obj) -> int:
    payload = pickle.dumps(obj, protocol=pickle.HIGHEST_PROTOCOL)
    sock.sendall(struct.pack(">I", len(payload)) + payload)
    return len(payload)


def recv_msg(sock: socket.socket):
    (n,) = struct.unpack(">I", recv_exact(sock, 4))
    return pickle.loads(recv_exact(sock, n))


def make_data(n: int, dim: int, seed: int, true_w: torch.Tensor | None = None):
    g = torch.Generator().manual_seed(seed)
    x = torch.randn(n, dim, generator=g)
    if true_w is None:
        true_w = torch.randn(dim, 1, generator=g)
    y = x @ true_w + 0.1 * torch.randn(n, 1, generator=g)
    return x, y


def train_local(x: torch.Tensor, y: torch.Tensor, w: torch.Tensor, b: torch.Tensor, steps: int, lr: float, batch: int, seed: int):
    g = torch.Generator().manual_seed(seed)
    n = x.shape[0]
    for _ in range(steps):
        idx = torch.randperm(n, generator=g)[:batch]
        xb, yb = x[idx], y[idx]
        pred = xb @ w + b
        err = pred - yb
        gw = xb.t() @ err / batch
        gb = err.mean()
        w = w - lr * gw
        b = b - lr * gb
    return w, b


def evaluate(x: torch.Tensor, y: torch.Tensor, w: torch.Tensor, b: torch.Tensor) -> float:
    with torch.no_grad():
        return float(torch.mean((x @ w + b - y) ** 2))


def server(args) -> int:
    true_w = torch.randn(args.dim, 1, generator=torch.Generator().manual_seed(123))
    x, y = make_data(args.eval_samples, args.dim, 999, true_w)
    w = torch.zeros(args.dim, 1)
    b = torch.zeros(1)
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    s.bind((args.host, args.port))
    s.listen(args.clients)
    print(f"server listening {args.host}:{args.port} dim={args.dim} clients={args.clients} rounds={args.rounds} latency_ms={args.latency_ms} loss_prob={args.loss_prob}", flush=True)
    conns = []
    for _ in range(args.clients):
        c, addr = s.accept()
        conns.append((c, addr))
        print(f"client connected {addr}", flush=True)
    links = [Link(c, loss_prob=args.loss_prob, latency_ms=args.latency_ms,
                 timeout=args.ack_timeout, max_retries=args.max_retries)
             for c, _ in conns]
    per_round = []
    t0 = time.time()
    for r in range(args.rounds):
        rt0 = time.time()
        bytes_up = 0
        # broadcast model
        model = (w, b)
        model_bytes = len(pickle.dumps(model, protocol=pickle.HIGHEST_PROTOCOL))
        for link in links:
            link.send(model)
        bytes_up += model_bytes * len(links)
        updates = []
        for link in links:
            updates.append(link.recv())
            bytes_up += len(pickle.dumps(updates[-1], protocol=pickle.HIGHEST_PROTOCOL))
        # equal average (linear model; clients have equal shard sizes)
        w_new = torch.zeros_like(w)
        b_new = torch.zeros_like(b)
        for uw, ub in updates:
            w_new += uw
            b_new += ub
        w_new /= len(updates)
        b_new /= len(updates)
        w, b = w_new, b_new
        ms = time.time() - rt0
        per_round.append({"round": r + 1, "seconds": ms, "bytes": bytes_up, "throughput_mbps": bytes_up * 8 / ms / 1e6 if ms else 0})
        print(json.dumps(per_round[-1]), flush=True)
    total = time.time() - t0
    out = {
        "mode": "server",
        "host": args.host,
        "port": args.port,
        "clients": args.clients,
        "rounds": args.rounds,
        "dim": args.dim,
        "latency_ms": args.latency_ms,
        "loss_prob": args.loss_prob,
        "ack_timeout": args.ack_timeout,
        "max_retries": args.max_retries,
        "total_seconds": total,
        "bytes_total": sum(x["bytes"] for x in per_round),
        "final_mse": evaluate(x, y, w, b),
        "per_round": per_round,
        "link_stats": [link.stats for link in links],
    }
    Path(args.outdir).mkdir(parents=True, exist_ok=True)
    (Path(args.outdir) / "server.json").write_text(json.dumps(out, indent=2) + "\n")
    print(json.dumps({"total_seconds": total, "bytes_total": out["bytes_total"], "final_mse": out["final_mse"]}), flush=True)
    for c, _ in conns:
        c.close()
    s.close()
    return 0

def client(args) -> int:
    true_w = torch.randn(args.dim, 1, generator=torch.Generator().manual_seed(123))
    x, y = make_data(args.samples, args.dim, 1000 + args.client_id, true_w)
    w = torch.zeros(args.dim, 1)
    b = torch.zeros(1)
    s = socket.create_connection((args.server_host, args.server_port), timeout=args.timeout)
    link = Link(s, loss_prob=args.loss_prob, latency_ms=args.latency_ms,
                timeout=args.ack_timeout, max_retries=args.max_retries)
    per_round = []
    t0 = time.time()
    for r in range(args.rounds):
        rt0 = time.time()
        w, b = link.recv()
        w, b = train_local(x, y, w, b, args.local_steps, args.lr, args.batch, args.seed + args.client_id)
        bytes_down = len(pickle.dumps((w, b), protocol=pickle.HIGHEST_PROTOCOL))
        link.send((w, b))
        bytes_up = len(pickle.dumps((w, b), protocol=pickle.HIGHEST_PROTOCOL))
        ms = time.time() - rt0
        per_round.append({"round": r + 1, "seconds": ms, "bytes_down": bytes_down, "bytes_up": bytes_up, "throughput_mbps": (bytes_down + bytes_up) * 8 / ms / 1e6 if ms else 0})
        print(json.dumps({"client_id": args.client_id, **per_round[-1]}), flush=True)
    total = time.time() - t0
    out = {
        "mode": "client",
        "client_id": args.client_id,
        "server_host": args.server_host,
        "server_port": args.server_port,
        "rounds": args.rounds,
        "latency_ms": args.latency_ms,
        "loss_prob": args.loss_prob,
        "ack_timeout": args.ack_timeout,
        "max_retries": args.max_retries,
        "total_seconds": total,
        "per_round": per_round,
        "final_mse_local": evaluate(x, y, w, b),
        "link_stats": link.stats,
    }
    Path(args.outdir).mkdir(parents=True, exist_ok=True)
    (Path(args.outdir) / f"client_{args.client_id}.json").write_text(json.dumps(out, indent=2) + "\n")
    s.close()
    return 0

def main() -> int:
    p = argparse.ArgumentParser()
    p.add_argument("--mode", choices=["server", "client"], required=True)
    p.add_argument("--host", default="127.0.0.1")
    p.add_argument("--port", type=int, default=50051)
    p.add_argument("--server-host", default="127.0.0.1")
    p.add_argument("--server-port", type=int, default=50051)
    p.add_argument("--rounds", type=int, default=20)
    p.add_argument("--clients", type=int, default=3)
    p.add_argument("--dim", type=int, default=4096)
    p.add_argument("--samples", type=int, default=200)
    p.add_argument("--eval-samples", type=int, default=512)
    p.add_argument("--lr", type=float, default=0.05)
    p.add_argument("--local-steps", type=int, default=5)
    p.add_argument("--batch", type=int, default=64)
    p.add_argument("--client-id", type=int, default=0)
    p.add_argument("--seed", type=int, default=42)
    p.add_argument("--timeout", type=float, default=30)
    p.add_argument("--latency-ms", type=float, default=0.0,
                   help="Emulated one-way latency applied by this endpoint on sends.")
    p.add_argument("--loss-prob", type=float, default=0.0,
                   help="Probability this endpoint drops each data frame or ACK (0 disables).")
    p.add_argument("--ack-timeout", type=float, default=2.0,
                   help="Seconds to wait for a message ACK before retransmitting.")
    p.add_argument("--max-retries", type=int, default=100,
                   help="Maximum send attempts per message before failing.")
    p.add_argument("--outdir", type=Path, default=Path("results_p10_wan"))
    args = p.parse_args()
    args.outdir.mkdir(parents=True, exist_ok=True)
    return server(args) if args.mode == "server" else client(args)


if __name__ == "__main__":
    raise SystemExit(main())