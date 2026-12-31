#!/usr/bin/env python3
"""Phase 2 DP mode/epsilon benchmark for the fed_eval toy harness.

Runs a fixed tiny config for none, the non-accounting update-noise path, and
dp-sgd at several noise multipliers / a solved target epsilon, plus toy and
native SecAgg compositions.  Writes results_p2_dp_sgd/mode_matrix.json and
epsilon_table.csv.  The accountant values are recomputed from the actual plan
and checked against the reported per-client/overall epsilon.

This is a toy single-process simulation, not a product/deployment DP claim.
"""

from __future__ import annotations

import argparse
import copy
import csv
import json
import math
import sys
import time
from pathlib import Path
from typing import Any

FEED_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(FEED_DIR))

import fed_eval  # noqa: E402
from dp_accountant import account  # noqa: E402


BASE_CFG: dict[str, Any] = {
    "seed": 42,
    "alpha": 1.0,
    "method": "fedavg",
    "attack": "none",
    "rounds": 6,
    "clients": 3,
    "central_epochs": 1,
    "local_epochs": 1,
    "batch_size": 16,
    "lr": 0.01,
    "weight_decay": 0.0,
    "seq_len": 32,
    "d_model": 32,
    "n_layers": 1,
    "n_heads": 2,
    "ffn_dim": 64,
    "dropout": 0.0,
    "val_fraction": 0.1,
    "threads": 1,
    "device": "cpu",
    "data_limit": 256,
    "secure_agg": False,
    "byzantine_clients": 0,
    "label_flip_frac": 0.2,
    "scale": 5.0,
    "bft_protection": False,
    "equal_clients": False,
    "secagg_mode": "none",
    "dp_mode": "none",
    "dp_noise_multiplier": 0.0,
    "dp_clip": 0.0,
    "dp_delta": 1e-5,
    "dp_batch_size": None,
    "dp_sample_rate": None,
    "dp_epsilon": 0.0,
    "dp_grad_chunk_size": 8,
    "dp_max_order": 256,
    "adaptive_attack": False,
    "sybil_clients": 0,
    "wan_latency_ms": 0.0,
    "wan_bandwidth_mbps": 0.0,
    "wan_loss": 0.0,
}


def make_cfg(mode: str, rounds: int, data_limit: int) -> dict[str, Any]:
    cfg = copy.deepcopy(BASE_CFG)
    cfg["rounds"] = rounds
    cfg["data_limit"] = data_limit
    if mode == "none":
        cfg["dp_mode"] = "none"
    elif mode == "update-noise":
        cfg.update(
            dp_mode="update-noise",
            dp_noise_multiplier=0.5,
            dp_clip=1.0,
        )
    elif mode == "dp-sgd-s1.0":
        cfg.update(
            dp_mode="dp-sgd",
            dp_noise_multiplier=1.0,
            dp_clip=1.0,
            dp_batch_size=16,
        )
    elif mode == "dp-sgd-s0.5":
        cfg.update(
            dp_mode="dp-sgd",
            dp_noise_multiplier=0.5,
            dp_clip=1.0,
            dp_batch_size=16,
        )
    elif mode == "dp-sgd-eps3":
        cfg.update(
            dp_mode="dp-sgd",
            dp_noise_multiplier=0.0,
            dp_epsilon=3.0,
            dp_clip=1.0,
            dp_batch_size=16,
        )
    elif mode == "dp-sgd-s1.0-toy":
        cfg.update(
            dp_mode="dp-sgd",
            dp_noise_multiplier=1.0,
            dp_clip=1.0,
            dp_batch_size=16,
            secagg_mode="toy",
        )
    elif mode == "dp-sgd-s1.0-native":
        cfg.update(
            dp_mode="dp-sgd",
            dp_noise_multiplier=1.0,
            dp_clip=1.0,
            dp_batch_size=16,
            secagg_mode="native_secagg",
        )
    else:
        raise ValueError(f"unknown mode {mode!r}")
    return cfg


def worst_client(result: dict) -> dict:
    clients = result["dp"]["clients"]
    return max(clients, key=lambda c: c["epsilon"])


def main() -> int:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--outdir", type=Path, default=Path(__file__).resolve().parent / "results_p2_dp_sgd")
    p.add_argument("--rounds", type=int, default=6)
    p.add_argument("--data-limit", type=int, default=256)
    args = p.parse_args()

    modes = [
        "none",
        "update-noise",
        "dp-sgd-s1.0",
        "dp-sgd-s0.5",
        "dp-sgd-eps3",
        "dp-sgd-s1.0-toy",
        "dp-sgd-s1.0-native",
    ]
    rows: list[dict[str, Any]] = []
    failures: list[str] = []
    started = time.time()

    for mode in modes:
        cfg = make_cfg(mode, args.rounds, args.data_limit)
        t0 = time.time()
        try:
            result = fed_eval.run_config(cfg)
        except Exception as exc:  # record, do not silently drop
            failures.append(f"{mode}: {exc!r}")
            print(f"[dp-bench] FAIL {mode}: {exc!r}", flush=True)
            continue
        wall = time.time() - t0
        dp = result["dp"]
        worst = worst_client(result) if dp.get("clients") else {}
        row = {
            "mode": mode,
            "dp_mode": cfg["dp_mode"],
            "secagg_mode": cfg["secagg_mode"],
            "sigma": dp.get("sigma"),
            "sigma_source": dp.get("sigma_source"),
            "epsilon": dp.get("epsilon"),
            "epsilon_target": dp.get("epsilon_target"),
            "delta": dp.get("delta"),
            "accountant": dp.get("accountant"),
            "sampling": dp.get("sampling"),
            "clipping": dp.get("clipping"),
            "per_example_clipping": dp.get("per_example_clipping"),
            "noise_added_to": dp.get("noise_added_to"),
            "q_worst": worst.get("q"),
            "steps_worst": worst.get("steps"),
            "epsilon_worst_client": worst.get("epsilon"),
            "executed_optimizer_steps": dp.get("executed_optimizer_steps"),
            "empty_steps": dp.get("empty_steps"),
            "plan_steps_total": sum(c["steps"] for c in dp.get("clients", [])),
            "val": result["fedavg"]["val"]["nats_per_token"],
            "central_val": result["centralized"]["val"]["nats_per_token"],
            "delta_nats": result["delta"],
            "wall_s": round(wall, 3),
            "fedavg_wall_s": result["fedavg"]["wall_seconds"],
            "secagg_verified": (
                result["fedavg"]["round_metrics"][0]["secagg"].get("verified_against_plaintext")
                if result["fedavg"]["round_metrics"]
                else None
            ),
            "quantization_max_abs_error": (
                result["fedavg"]["round_metrics"][0]["secagg"].get("quantization_max_abs_error")
                if result["fedavg"]["round_metrics"]
                else None
            ),
            "provenance": result["provenance"],
            "config": result["config"],
        }
        # Accountant consistency: overall == worst client == account(q, steps, delta).
        if cfg["dp_mode"] == "dp-sgd" and row["epsilon"] is not None and worst:
            res = account(
                row["sigma"],
                float(worst["q"]),
                int(worst["steps"]),
                float(row["delta"]),
                range(2, 257),
            )
            if not math.isclose(row["epsilon"], res.epsilon, rel_tol=1e-12, abs_tol=1e-12):
                failures.append(
                    f"{mode}: reported epsilon {row['epsilon']} != accountant {res.epsilon}"
                )
            if not math.isclose(
                row["epsilon"],
                max(c["epsilon"] for c in result["dp"]["clients"]),
                rel_tol=1e-12, abs_tol=1e-12,
            ):
                failures.append(f"{mode}: overall epsilon != worst client epsilon")
            if row["executed_optimizer_steps"] + row["empty_steps"] != row["plan_steps_total"]:
                failures.append(f"{mode}: executed+empty != plan steps")
        rows.append(row)
        print(
            f"[dp-bench] {mode:24s} sigma={row['sigma']} eps={row['epsilon']} "
            f"val={row['val']:.6f} wall={row['wall_s']:.2f}s",
            flush=True,
        )

    args.outdir.mkdir(parents=True, exist_ok=True)
    payload = {
        "schema": "fedeval-dp-mode-matrix/1",
        "is_product_claim": False,
        "is_federated_deployment": False,
        "status": "toy single-process simulation; not a product/deployment DP claim",
        "notes": [
            "dp-sgd is client-side per-example clipping + Gaussian noise on the clipped sum, "
            "with an integer-order sampled-Gaussian RDP accountant and Poisson sampling.",
            "update-noise is non-accounting Gaussian update noise; its epsilon is None by design.",
            "The accountant covers the mechanism, not SecAgg quantization/dropout participation/malicious clients.",
            "Native SecAgg is a single-process semi-honest skeleton; quantization is an additional "
            "deterministic post-processing error, not a DP mechanism.",
        ],
        "provenance": rows[0]["provenance"] if rows else None,
        "modes": rows,
        "failed": failures,
        "wall_seconds_total": round(time.time() - started, 3),
    }
    (args.outdir / "mode_matrix.json").write_text(
        json.dumps(payload, indent=2) + "\n", encoding="utf-8"
    )

    csv_path = args.outdir / "epsilon_table.csv"
    with csv_path.open("w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh)
        w.writerow([
            "mode", "dp_mode", "secagg_mode", "sigma_source", "sigma", "q_worst",
            "steps_worst", "epsilon_worst_client", "epsilon", "epsilon_target",
            "delta", "accountant", "sampling", "clipping",
            "per_example_clipping", "executed_optimizer_steps", "empty_steps",
            "plan_steps_total", "val", "central_val", "delta_nats", "wall_s",
            "secagg_verified", "quantization_max_abs_error",
        ])
        for r in rows:
            w.writerow([
                r["mode"], r["dp_mode"], r["secagg_mode"], r["sigma_source"],
                r["sigma"], r["q_worst"], r["steps_worst"], r["epsilon_worst_client"],
                r["epsilon"], r["epsilon_target"], r["delta"], r["accountant"],
                r["sampling"], r["clipping"], r["per_example_clipping"],
                r["executed_optimizer_steps"], r["empty_steps"], r["plan_steps_total"],
                r["val"], r["central_val"], r["delta_nats"], r["wall_s"],
                r["secagg_verified"], r["quantization_max_abs_error"],
            ])

    print(f"[dp-bench] wrote {args.outdir/'mode_matrix.json'} and {csv_path}", flush=True)
    print(f"[dp-bench] ok={len(rows)} failed={len(failures)} total_wall={time.time()-started:.2f}s", flush=True)
    if failures:
        for f in failures:
            print(f"[dp-bench] FAILURE: {f}", flush=True)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())