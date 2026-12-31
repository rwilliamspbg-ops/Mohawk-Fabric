#!/usr/bin/env python3
"""Measure the toy secure-vs-plain full-run residual on a fixed tiny config.

Writes ``results_p0_secure_residual/residual.json`` with seeds, git SHA/branch,
hardware tag, torch version, the fixed config, per-seed deltas, the bound, and
the pass/fail verdict.

This is a regression guard, not a proof: the full run includes RNG-stream
divergence from ``secure_agg_masks`` drawing torch.randn from the global RNG.
The exact mask-algebra gate is tests/test_secure_agg_same_state_exact.py.

Run from the repository root:
    python experiments/fed_eval/measure_secure_residual.py
"""

from __future__ import annotations

import json
import platform
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

import torch

sys.path.insert(0, str(Path(__file__).resolve().parent))
import fed_eval  # noqa: E402

SEEDS = (42, 43, 44)
BOUND = 2e-2
BASE = {
    "alpha": 1.0,
    "method": "fedavg",
    "attack": "none",
    "rounds": 3,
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
}


def git_info() -> dict:
    def run(*args: str) -> str:
        try:
            return subprocess.check_output(
                ["git", *args], cwd=Path(__file__).resolve().parents[2],
                text=True, stderr=subprocess.DEVNULL,
            ).strip()
        except Exception:
            return "unknown"

    return {
        "sha": run("rev-parse", "HEAD"),
        "branch": run("rev-parse", "--abbrev-ref", "HEAD"),
        "dirty": run("status", "--porcelain") != "",
        "status": run("status", "--porcelain"),
    }


def hardware() -> dict:
    cpu = platform.processor() or "unknown"
    try:
        with open("/proc/cpuinfo", encoding="utf-8") as fh:
            for line in fh:
                if line.lower().startswith("model name"):
                    cpu = line.split(":", 1)[1].strip()
                    break
    except OSError:
        pass
    return {
        "platform": platform.platform(),
        "cpu": cpu,
        "python": platform.python_version(),
        "torch": torch.__version__,
        "cuda_available": torch.cuda.is_available(),
        "threads": BASE["threads"],
        "device": BASE["device"],
    }


def run(cfg: dict) -> dict:
    torch.manual_seed(cfg["seed"])
    return fed_eval.run_config(cfg)


def main() -> int:
    rows = []
    for seed in SEEDS:
        cfg_plain = {**BASE, "seed": seed, "secure_agg": False}
        cfg_secure = {**BASE, "seed": seed, "secure_agg": True}
        plain = run(cfg_plain)
        secure = run(cfg_secure)
        plain_vals = [r["val"]["nats_per_token"] for r in plain["fedavg"]["round_metrics"]]
        secure_vals = [r["val"]["nats_per_token"] for r in secure["fedavg"]["round_metrics"]]
        round_diffs = [abs(a - b) for a, b in zip(plain_vals, secure_vals)]
        rows.append({
            "seed": seed,
            "final_abs_delta": abs(
                plain["fedavg"]["val"]["nats_per_token"]
                - secure["fedavg"]["val"]["nats_per_token"]
            ),
            "max_round_abs_delta": max(round_diffs),
            "round1_abs_delta": round_diffs[0],
        })

    max_final = max(r["final_abs_delta"] for r in rows)
    max_round = max(r["max_round_abs_delta"] for r in rows)
    max_round1 = max(r["round1_abs_delta"] for r in rows)
    payload = {
        "schema": "fed-eval-secure-residual/1",
        "generated_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "claim": "toy pairwise-masked FedAvg full-run residual vs plain FedAvg",
        "is_secure_aggregation_proof": False,
        "note": (
            "Full-run residual includes RNG-stream divergence from mask generation "
            "(torch.randn without a dedicated generator) and float32 averaging order. "
            "The exact same-state mask-algebra gate is separate and is bitwise for mask sums."
        ),
        "git": git_info(),
        "hardware": hardware(),
        "seeds": list(SEEDS),
        "bound": BOUND,
        "config": BASE,
        "per_seed": rows,
        "max_final_abs_delta": max_final,
        "max_round_abs_delta": max_round,
        "max_round1_abs_delta": max_round1,
        # Round-1 agreement is float32 noise across torch/CPU builds (~1.5e-7);
        # assert a tight but realistic bound, not bitwise equality.
        "pass": bool(max_final <= BOUND and max_round <= BOUND and max_round1 <= 1e-6),
    }
    out = Path(__file__).resolve().parent / "results_p0_secure_residual" / "residual.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")

    print(f"git={payload['git']['sha'][:12]} branch={payload['git']['branch']} "
          f"dirty={payload['git']['dirty']}")
    print(f"hardware={payload['hardware']['cpu']} torch={payload['hardware']['torch']} "
          f"py={payload['hardware']['python']}")
    for row in rows:
        print(
            f"seed={row['seed']} final={row['final_abs_delta']:.3e} "
            f"max_round={row['max_round_abs_delta']:.3e} "
            f"round1={row['round1_abs_delta']:.3e}"
        )
    print(f"max_final={max_final:.3e} max_round={max_round:.3e} "
          f"max_round1={max_round1:.3e} bound={BOUND:.1e} pass={payload['pass']}")
    print(f"wrote {out}")
    return 0 if payload["pass"] else 1


if __name__ == "__main__":
    raise SystemExit(main())