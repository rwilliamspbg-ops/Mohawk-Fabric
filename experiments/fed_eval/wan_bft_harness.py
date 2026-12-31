#!/usr/bin/env python3
"""Real multi-process / TCP federated runner for the controlled WAN/BFT approximation.

This harness runs one coordinator and eight client processes on one host.  It uses
real TCP between processes and an application-level Link (stop-and-wait, latency,
frame/ACK loss, retries) on every connection.  Byzantine updates are simulated by
the coordinator using the Phase 3 attack hooks; label-flip is applied on the
Byzantine client side.  Sybil identities are cloned Byzantine updates appended
after the eight nominal clients.

Scope: controlled multi-node WAN approximation on one host.  Not a multi-region
or production BFT study and not a formal security proof.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import socket
import subprocess
import sys
import time
from dataclasses import asdict
from pathlib import Path
from typing import Any, Mapping, Sequence

import torch

# Allow execution from the repository root / from an extracted artifact.
HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

from byz_attacks import corrupt_update, validate_attack  # noqa: E402
from robust_aggregation import get_aggregator, supported_aggregators  # noqa: E402
from wan_netem import Link  # noqa: E402

SCHEMA = "fed-eval-wan-bft/1"
AGGREGATORS = ("fedavg", "multi-krum", "coordinate-median", "trimmed-mean")
ATTACKS = ("none", "label-flip", "scale", "sign-flip", "gaussian", "alie")


# ---------------------------------------------------------------------------
# Data / model
# ---------------------------------------------------------------------------


def make_data(n: int, dim: int, seed: int, true_w: torch.Tensor) -> tuple[torch.Tensor, torch.Tensor]:
    g = torch.Generator().manual_seed(seed)
    x = torch.randn(n, dim, generator=g)
    y = x @ true_w + 0.1 * torch.randn(n, 1, generator=g)
    return x, y


def init_state(dim: int, seed: int) -> dict[str, torch.Tensor]:
    g = torch.Generator().manual_seed(seed)
    return {
        "0.weight": torch.randn(64, dim, generator=g) * 0.1,
        "0.bias": torch.zeros(64),
        "2.weight": torch.randn(1, 64, generator=g) * 0.1,
        "2.bias": torch.zeros(1),
    }


def train_local(
    x: torch.Tensor,
    y: torch.Tensor,
    state: Mapping[str, torch.Tensor],
    steps: int,
    lr: float,
    batch: int,
    seed: int,
) -> dict[str, torch.Tensor]:
    """Small SGD loop over a 2-layer MLP; returns a new state dict."""
    w0 = state["0.weight"].clone().detach()
    b0 = state["0.bias"].clone().detach()
    w2 = state["2.weight"].clone().detach()
    b2 = state["2.bias"].clone().detach()
    g = torch.Generator().manual_seed(seed)
    n = x.shape[0]
    for _ in range(steps):
        idx = torch.randperm(n, generator=g)[:batch]
        xb, yb = x[idx], y[idx]
        h = torch.relu(xb @ w0.t() + b0)
        err = (h @ w2.t() + b2) - yb
        gw2 = h.t() @ err / batch
        gb2 = err.mean(0)
        dh = (err @ w2) * (h > 0)
        gw0 = dh.t() @ xb / batch
        gb0 = dh.mean(0)
        w0 = w0 - lr * gw0
        b0 = b0 - lr * gb0
        w2 = w2 - lr * gw2
        b2 = b2 - lr * gb2
    return {"0.weight": w0, "0.bias": b0, "2.weight": w2, "2.bias": b2}


def evaluate(state: Mapping[str, torch.Tensor], x: torch.Tensor, y: torch.Tensor) -> float:
    with torch.no_grad():
        h = torch.relu(x @ state["0.weight"].t() + state["0.bias"])
        pred = h @ state["2.weight"].t() + state["2.bias"]
        return float(torch.mean((pred - y) ** 2).item())


def state_digest(state: Mapping[str, torch.Tensor]) -> str:
    h = hashlib.sha256()
    for key in sorted(state):
        h.update(key.encode())
        h.update(str(tuple(state[key].shape)).encode())
        h.update(state[key].detach().cpu().numpy().tobytes())
    return h.hexdigest()


def _recv_exact(s: socket.socket, n: int) -> bytes:
    b = bytearray()
    while len(b) < n:
        c = s.recv(n - len(b))
        if not c:
            raise ConnectionError("short read")
        b.extend(c)
    return bytes(b)


# ---------------------------------------------------------------------------
# Client
# ---------------------------------------------------------------------------


def client(args: argparse.Namespace) -> None:
    true_w = torch.randn(args.dim, 1, generator=torch.Generator().manual_seed(123))
    x, y = make_data(args.samples, args.dim, 1000 + args.client_id, true_w)
    if args.byzantine and args.attack == "label-flip":
        # Deterministic label-space poisoning for the Byzantine client only.
        g = torch.Generator().manual_seed(args.seed * 100003 + args.client_id * 101)
        flip = torch.rand(x.shape[0], generator=g) < 0.2
        y = y.clone()
        y[flip] = -y[flip]

    s: socket.socket | None = None
    for _ in range(300):
        try:
            s = socket.create_connection((args.server_host, args.server_port), timeout=10)
            break
        except OSError:
            time.sleep(0.05)
    if s is None:
        raise RuntimeError("could not connect to coordinator")

    link = Link(
        s,
        loss_prob=args.loss_prob,
        latency_ms=args.latency_ms,
        timeout=args.ack_timeout,
        max_retries=args.max_retries,
    )
    state = init_state(args.dim, 1234)
    rounds = []
    started = time.time()
    for r in range(args.rounds):
        rt = time.time()
        state = link.recv()
        state = train_local(
            x, y, state, args.local_steps, args.lr, args.batch,
            args.seed * 100003 + args.client_id * 101 + r,
        )
        link.send(state)
        dt = time.time() - rt
        rounds.append(
            {
                "round": r + 1,
                "seconds": round(dt, 6),
                "bytes_down": len(pickle_dumps(state)),
                "bytes_up": len(pickle_dumps(state)),
            }
        )
        print(
            json.dumps(
                {
                    "client_id": args.client_id,
                    "byzantine": args.byzantine,
                    "round": r + 1,
                    "seconds": round(dt, 6),
                    "bytes_down": rounds[-1]["bytes_down"],
                    "bytes_up": rounds[-1]["bytes_up"],
                }
            ),
            flush=True,
        )

    out = {
        "mode": "client",
        "schema": SCHEMA,
        "client_id": args.client_id,
        "byzantine": args.byzantine,
        "attack": args.attack,
        "seed": args.seed,
        "server_host": args.server_host,
        "server_port": args.server_port,
        "rounds": args.rounds,
        "dim": args.dim,
        "samples": args.samples,
        "local_steps": args.local_steps,
        "lr": args.lr,
        "batch": args.batch,
        "latency_ms": args.latency_ms,
        "loss_prob": args.loss_prob,
        "ack_timeout": args.ack_timeout,
        "max_retries": args.max_retries,
        "total_seconds": round(time.time() - started, 6),
        "per_round": rounds,
        "final_mse_local": evaluate(state, x, y),
        "final_state_sha256": state_digest(state),
        "link_stats": link.stats,
    }
    Path(args.outdir).mkdir(parents=True, exist_ok=True)
    (Path(args.outdir) / f"client_{args.client_id}.json").write_text(
        json.dumps(out, indent=2, sort_keys=True) + "\n", encoding="utf-8"
    )
    print("CLIENT_DONE " + json.dumps({"client_id": args.client_id}), flush=True)
    # Barrier: the coordinator waits for this before closing, so late clients
    # cannot be reset while they are finishing their final round.
    try:
        link.send({"done": args.client_id})
    except Exception:
        pass
    s.close()


def pickle_dumps(obj: Any) -> bytes:
    import pickle

    return pickle.dumps(obj, protocol=pickle.HIGHEST_PROTOCOL)


# ---------------------------------------------------------------------------
# Coordinator
# ---------------------------------------------------------------------------


def _clone_state(state: Mapping[str, torch.Tensor]) -> dict[str, torch.Tensor]:
    return {k: v.detach().clone() for k, v in state.items()}


def server(args: argparse.Namespace) -> None:
    validate_attack(args.attack)
    if args.aggregator not in supported_aggregators():
        raise ValueError(f"unknown aggregator {args.aggregator!r}")
    n_clients = args.clients
    byz_count = args.f
    sybil_count = args.sybil
    total_byz = byz_count + sybil_count
    if byz_count < 0 or byz_count >= n_clients:
        raise ValueError("f must be in [0, n_clients)")
    if sybil_count < 0:
        raise ValueError("sybil_count must be non-negative")
    if total_byz >= n_clients + sybil_count:
        raise ValueError("total Byzantine must be less than total participants")

    true_w = torch.randn(args.dim, 1, generator=torch.Generator().manual_seed(123))
    x_eval, y_eval = make_data(args.eval_samples, args.dim, 999, true_w)
    global_state = init_state(args.dim, 1234)
    initial_state = _clone_state(global_state)
    cfg = {
        "seed": args.seed,
        "scale": args.scale,
        "gaussian_sigma": args.gaussian_sigma,
        "alie_scale": args.alie_scale,
        "label_flip_frac": 0.2,
    }

    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    s.bind((args.host, args.port))
    s.listen(max(n_clients + 4, 16))
    print(
        json.dumps(
            {
                "event": "server_ready",
                "host": args.host,
                "port": args.port,
                "clients": n_clients,
                "rounds": args.rounds,
                "aggregator": args.aggregator,
                "byzantine_f": byz_count,
                "sybil_identities": sybil_count,
                "attack": args.attack,
                "seed": args.seed,
                "latency_ms": args.latency_ms,
                "loss_prob": args.loss_prob,
            }
        ),
        flush=True,
    )

    conns = []
    links = []
    try:
        for _ in range(n_clients):
            c, addr = s.accept()
            conns.append(c)
            links.append(
                Link(
                    c,
                    loss_prob=args.loss_prob,
                    latency_ms=args.latency_ms,
                    timeout=args.ack_timeout,
                    max_retries=args.max_retries,
                )
            )
        print("SERVER_READY", flush=True)

        per_round = []
        t0 = time.time()
        for r in range(args.rounds):
            rt = time.time()
            bytes_up = 0
            payload = _clone_state(global_state)
            for link in links:
                link.send(payload)
                bytes_up += len(pickle_dumps(payload))
            updates = [link.recv() for link in links]
            bytes_up += sum(len(pickle_dumps(u)) for u in updates)

            deltas = []
            for u in updates:
                deltas.append({k: u[k].detach() - global_state[k].detach() for k in global_state})
            honest_deltas = [deltas[i] for i in range(byz_count, n_clients)]
            corrupted = [_clone_state(d) for d in deltas]
            if args.attack != "none" and args.attack != "label-flip":
                for i in range(byz_count):
                    corrupted[i] = corrupt_update(
                        args.attack,
                        cfg,
                        corrupted[i],
                        r,
                        i,
                        global_state,
                        honest_deltas,
                        initial_state=initial_state,
                    )
            # Sybil clones are extra Byzantine identities; they do not add clients.
            states = [_clone_state(global_state) for _ in range(n_clients + sybil_count)]
            for i, d in enumerate(corrupted):
                states[i] = {k: global_state[k] + d[k] for k in global_state}
            for j in range(sybil_count):
                # Clone a Byzantine state; the clone is itself Byzantine.
                states[n_clients + j] = _clone_state(states[j % byz_count])

            agg = get_aggregator(args.aggregator)
            result = agg.aggregate(states, f=total_byz)
            global_state = _clone_state(result.avg)

            selected = list(result.selected)
            selected_nominal = [i for i in selected if i < n_clients]
            selected_sybil = [i for i in selected if i >= n_clients]
            selected_byz = sum(1 for i in selected if i < byz_count or i >= n_clients)
            selected_honest = sum(1 for i in selected_nominal if i >= byz_count)
            honest_total = n_clients - byz_count
            rounds_info = {
                "round": r + 1,
                "seconds": round(time.time() - rt, 6),
                "bytes_total": bytes_up,
                "throughput_mbps": round(bytes_up * 8 / (time.time() - rt) / 1e6, 6) if time.time() > rt else 0.0,
                "n_states": len(states),
                "selected": selected,
                "selected_nominal": selected_nominal,
                "selected_sybil": selected_sybil,
                "byz_included": selected_byz,
                "honest_participation": round(selected_honest / honest_total, 6) if honest_total else 0.0,
                "honest_aggregation_retention": round(selected_honest / honest_total, 6) if honest_total else 0.0,
                "global_mse": evaluate(global_state, x_eval, y_eval),
                "global_state_sha256": state_digest(global_state),
            }
            per_round.append(rounds_info)
            print("ROUND " + json.dumps(rounds_info, sort_keys=True), flush=True)

        # Wait for every client's final barrier message before closing sockets.
        for link in links:
            link.recv()

        out = {
            "mode": "server",
            "schema": SCHEMA,
            "aggregator": args.aggregator,
            "byzantine_f": byz_count,
            "sybil_identities": sybil_count,
            "total_byzantine": total_byz,
            "attack": args.attack,
            "seed": args.seed,
            "clients": n_clients,
            "participants": n_clients + sybil_count,
            "honest_clients": n_clients - byz_count,
            "rounds": args.rounds,
            "dim": args.dim,
            "samples": args.samples,
            "local_steps": args.local_steps,
            "lr": args.lr,
            "batch": args.batch,
            "latency_ms": args.latency_ms,
            "loss_prob": args.loss_prob,
            "ack_timeout": args.ack_timeout,
            "max_retries": args.max_retries,
            "total_seconds": round(time.time() - t0, 6),
            "per_round": per_round,
            "final_mse": evaluate(global_state, x_eval, y_eval),
            "final_state_sha256": state_digest(global_state),
            "link_stats": [link.stats for link in links],
            "eval_samples": args.eval_samples,
        }
        Path(args.outdir).mkdir(parents=True, exist_ok=True)
        (Path(args.outdir) / "server.json").write_text(
            json.dumps(out, indent=2, sort_keys=True) + "\n", encoding="utf-8"
        )
        print("SERVER_DONE " + json.dumps({"final_mse": out["final_mse"], "total_seconds": out["total_seconds"]}), flush=True)
    finally:
        for c in conns:
            try:
                c.close()
            except OSError:
                pass
        s.close()


# ---------------------------------------------------------------------------
# Orchestration
# ---------------------------------------------------------------------------


def free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def run_one(
    run_dir: Path,
    aggregator: str,
    f: int,
    sybil: int,
    attack: str,
    seed: int,
    args: argparse.Namespace,
) -> dict[str, Any]:
    run_id = f"{aggregator}_f{f}_s{sybil}_{attack.replace('-', '_')}_seed{seed}"
    run_dir.mkdir(parents=True, exist_ok=True)
    started_wall = time.time()
    port = free_port()
    cmd = [
        sys.executable,
        str(Path(__file__).resolve()),
        "--role", "server",
        "--host", "127.0.0.1",
        "--port", str(port),
        "--aggregator", aggregator,
        "--f", str(f),
        "--sybil", str(sybil),
        "--attack", attack,
        "--seed", str(seed),
        "--rounds", str(args.rounds),
        "--clients", str(args.clients),
        "--dim", str(args.dim),
        "--samples", str(args.samples),
        "--eval-samples", str(args.eval_samples),
        "--local-steps", str(args.local_steps),
        "--lr", str(args.lr),
        "--batch", str(args.batch),
        "--latency-ms", str(args.latency_ms),
        "--loss-prob", str(args.loss_prob),
        "--ack-timeout", str(args.ack_timeout),
        "--max-retries", str(args.max_retries),
        "--scale", str(args.scale),
        "--gaussian-sigma", str(args.gaussian_sigma),
        "--alie-scale", str(args.alie_scale),
        "--outdir", str(run_dir / "server"),
    ]
    server_log = (run_dir / "server.log").open("w", encoding="utf-8")
    server_proc = subprocess.Popen(cmd, stdout=server_log, stderr=subprocess.STDOUT)
    # Wait for the readiness line without blocking forever.
    ready = False
    deadline = time.time() + 20
    while time.time() < deadline:
        if server_proc.poll() is not None:
            break
        if any(("server_ready" in line.lower() or line.startswith("SERVER_READY")) for line in _tail_lines(run_dir / "server.log")):
            ready = True
            break
        time.sleep(0.05)
    if not ready:
        server_log.close()
        if server_proc.poll() is None:
            server_proc.terminate()
        return {
            "ok": False,
            "run_id": run_id,
            "error": "server did not become ready",
            "aggregator": aggregator,
            "f": f,
            "sybil": sybil,
            "attack": attack,
            "seed": seed,
        }

    client_procs = []
    client_logs = []
    for i in range(args.clients):
        byz = i < f
        log_path = run_dir / f"client_{i}.log"
        log = log_path.open("w", encoding="utf-8")
        client_logs.append(log)
        ccmd = [
            sys.executable,
            str(Path(__file__).resolve()),
            "--role", "client",
            "--server-host", "127.0.0.1",
            "--server-port", str(port),
            "--client-id", str(i),
            *(["--byzantine"] if byz else []),
            "--attack", attack,
            "--seed", str(seed),
            "--rounds", str(args.rounds),
            "--dim", str(args.dim),
            "--samples", str(args.samples),
            "--local-steps", str(args.local_steps),
            "--lr", str(args.lr),
            "--batch", str(args.batch),
            "--latency-ms", str(args.latency_ms),
            "--loss-prob", str(args.loss_prob),
            "--ack-timeout", str(args.ack_timeout),
            "--max-retries", str(args.max_retries),
            "--outdir", str(run_dir / "clients"),
        ]
        client_procs.append(subprocess.Popen(ccmd, stdout=log, stderr=subprocess.STDOUT))

    ok = False
    try:
        for p in client_procs:
            try:
                p.wait(timeout=max(120, args.rounds * 30))
            except subprocess.TimeoutExpired:
                p.kill()
        rc = server_proc.wait(timeout=max(120, args.rounds * 30))
        ok = rc == 0 and all(p.poll() == 0 for p in client_procs)
        error = None if ok else f"server_rc={rc} client_rc={[p.returncode for p in client_procs]}"
    finally:
        if not ok:
            for p in [server_proc, *client_procs]:
                if p.poll() is None:
                    p.terminate()
            time.sleep(1.0)
            for p in [server_proc, *client_procs]:
                if p.poll() is None:
                    p.kill()
        for log in client_logs:
            log.close()
        server_log.close()

    server_path = run_dir / "server" / "server.json"
    client_paths = [run_dir / "clients" / f"client_{i}.json" for i in range(args.clients)]
    server_data = json.loads(server_path.read_text()) if server_path.exists() else None
    if server_data is not None:
        try:
            mse = float(server_data.get("final_mse"))
            if not math.isfinite(mse):
                ok = False
                error = f"nonfinite final_mse={mse}"
        except Exception:
            ok = False
            error = "server final_mse missing or non-numeric"
    client_data = []
    for p in client_paths:
        if p.exists():
            client_data.append(json.loads(p.read_text()))
    return {
        "ok": bool(ok and server_data is not None),
        "run_id": run_id,
        "error": error,
        "aggregator": aggregator,
        "f": f,
        "sybil": sybil,
        "attack": attack,
        "seed": seed,
        "wall_seconds": round(time.time() - started_wall, 6),
        "server": server_data,
        "clients": client_data,
        "run_dir": str(run_dir),
    }


def _tail_lines(path: Path, limit: int = 200) -> list[str]:
    if not path.exists():
        return []
    with path.open("r", encoding="utf-8", errors="replace") as f:
        return f.read().splitlines()[-limit:]


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--role", choices=["server", "client"], required=True)
    p.add_argument("--host", default="0.0.0.0")
    p.add_argument("--port", type=int, default=0)
    p.add_argument("--server-port", type=int, default=0)
    p.add_argument("--aggregator", default="fedavg", choices=AGGREGATORS)
    p.add_argument("--f", type=int, default=1)
    p.add_argument("--sybil", type=int, default=0)
    p.add_argument("--attack", default="none", choices=ATTACKS)
    p.add_argument("--seed", type=int, default=42)
    p.add_argument("--rounds", type=int, default=5)
    p.add_argument("--clients", type=int, default=8)
    p.add_argument("--dim", type=int, default=32)
    p.add_argument("--samples", type=int, default=256)
    p.add_argument("--eval-samples", type=int, default=512)
    p.add_argument("--local-steps", type=int, default=3)
    p.add_argument("--lr", type=float, default=0.01)
    p.add_argument("--batch", type=int, default=32)
    p.add_argument("--latency-ms", type=float, default=30.0)
    p.add_argument("--loss-prob", type=float, default=0.01)
    p.add_argument("--ack-timeout", type=float, default=2.0)
    p.add_argument("--max-retries", type=int, default=100)
    p.add_argument("--scale", type=float, default=5.0)
    p.add_argument("--gaussian-sigma", type=float, default=0.01)
    p.add_argument("--alie-scale", type=float, default=1.0)
    p.add_argument("--outdir", default="results")
    p.add_argument("--server-host", default="127.0.0.1")
    p.add_argument("--client-id", type=int, default=0)
    p.add_argument("--byzantine", action="store_true")
    args = p.parse_args()
    if args.role == "server":
        if args.port == 0:
            args.port = free_port()
        server(args)
    else:
        if args.server_port == 0:
            args.server_port = args.port
        client(args)


if __name__ == "__main__":
    main()