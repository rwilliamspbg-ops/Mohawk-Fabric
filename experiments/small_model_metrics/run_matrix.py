#!/usr/bin/env python3
"""Run the standalone small-LM experiment across seeds and aggregate metrics.

Each seed is an independent run of ``train_small_lm.py`` (same data split/model
init seed, different data order/generation seed). Results are written per seed
and a mean/std/min/max summary is emitted for centralized and FedAvg validation
metrics. This is a standalone experiment, not a product FL or quality claim.
"""

from __future__ import annotations

import argparse
import json
import os
import statistics
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path


def parse_args() -> argparse.Namespace:
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("--seeds", type=int, nargs="+", default=[42])
    p.add_argument("--epochs", type=int, default=6)
    p.add_argument("--fedavg-rounds", type=int, default=None)
    p.add_argument("--d-model", type=int, default=192)
    p.add_argument("--n-layers", type=int, default=4)
    p.add_argument("--n-heads", type=int, default=4)
    p.add_argument("--ffn-dim", type=int, default=768)
    p.add_argument("--seq-len", type=int, default=128)
    p.add_argument("--batch-size", type=int, default=32)
    p.add_argument("--lr", type=float, default=1e-3)
    p.add_argument("--weight-decay", type=float, default=0.01)
    p.add_argument("--threads-per-job", type=int, default=4)
    p.add_argument("--parallel", type=int, default=1)
    p.add_argument("--time-budget", type=float, default=3600.0,
                   help="per-seed seconds; 0 = no limit")
    p.add_argument("--outdir", type=Path,
                   default=Path(__file__).resolve().parent / "matrix_runs")
    p.add_argument("--summary-out", type=Path, default=None)
    p.add_argument("--clients", type=int, default=2)
    p.add_argument("--non-iid-alpha", type=float, default=0.0)
    p.add_argument("--client-min-windows", type=int, default=50)
    p.add_argument("--local-epochs", type=int, default=1)
    p.add_argument("--data", type=Path, default=None)
    p.add_argument("--no-fedavg", action="store_true")
    return p.parse_args()


def stat(values: list[float]) -> dict:
    if not values:
        return {"count": 0}
    return {
        "count": len(values),
        "mean": round(statistics.fmean(values), 6),
        "std": round(statistics.stdev(values), 6) if len(values) > 1 else 0.0,
        "min": round(min(values), 6),
        "max": round(max(values), 6),
    }


def run_seed(seed: int, args: argparse.Namespace, script: Path) -> dict:
    outdir = args.outdir / f"seed_{seed}"
    outdir.mkdir(parents=True, exist_ok=True)
    cmd = [
        sys.executable,
        str(script),
        "--seed",
        str(seed),
        "--outdir",
        str(outdir),
        "--threads",
        str(args.threads_per_job),
        "--epochs",
        str(args.epochs),
        "--d-model",
        str(args.d_model),
        "--n-layers",
        str(args.n_layers),
        "--n-heads",
        str(args.n_heads),
        "--ffn-dim",
        str(args.ffn_dim),
        "--seq-len",
        str(args.seq_len),
        "--batch-size",
        str(args.batch_size),
        "--lr",
        str(args.lr),
        "--weight-decay",
        str(args.weight_decay),
        "--clients",
        str(args.clients),
        "--non-iid-alpha",
        str(args.non_iid_alpha),
        "--client-min-windows",
        str(args.client_min_windows),
        "--local-epochs",
        str(args.local_epochs),
        "--time-budget",
        str(args.time_budget),
        "--log-every",
        "1",
    ]
    if args.fedavg_rounds is not None:
        cmd += ["--fedavg-rounds", str(args.fedavg_rounds)]
    if args.data is not None:
        cmd += ["--data", str(args.data)]
    if args.no_fedavg:
        cmd += ["--no-fedavg"]

    log_path = outdir / "run.log"
    started = time.time()
    with log_path.open("w", encoding="utf-8") as log:
        proc = subprocess.run(cmd, stdout=log, stderr=subprocess.STDOUT, text=True)
    elapsed = time.time() - started
    if proc.returncode != 0:
        raise RuntimeError(f"seed {seed} failed rc={proc.returncode}; see {log_path}")

    results_path = outdir / "results.json"
    results = json.loads(results_path.read_text(encoding="utf-8"))
    results["_runner"] = {
        "seed": seed,
        "wall_seconds": round(elapsed, 1),
        "log": str(log_path),
    }
    return results


def main() -> int:
    args = parse_args()
    script = Path(__file__).resolve().parent / "train_small_lm.py"
    args.outdir.mkdir(parents=True, exist_ok=True)
    summary_out = args.summary_out or (args.outdir / "results_matrix.json")

    print(f"[matrix] seeds={args.seeds} epochs={args.epochs} "
          f"fedavg_rounds={args.fedavg_rounds or args.epochs} "
          f"clients={args.clients} non_iid_alpha={args.non_iid_alpha} "
          f"model={args.n_layers}L/d{args.d_model}/ffn{args.ffn_dim} "
          f"parallel={args.parallel}", flush=True)

    started = time.time()
    results: dict[int, dict] = {}
    with ThreadPoolExecutor(max_workers=max(1, min(args.parallel, len(args.seeds)))) as pool:
        futures = {pool.submit(run_seed, seed, args, script): seed for seed in args.seeds}
        for future in as_completed(futures):
            seed = futures[future]
            try:
                results[seed] = future.result()
                print(f"[matrix] seed {seed} done in {results[seed]['_runner']['wall_seconds']:.1f}s",
                      flush=True)
            except Exception as exc:
                print(f"[matrix] seed {seed} FAILED: {exc}", file=sys.stderr, flush=True)
                return 2

    def val(seed: int, block: str) -> float | None:
        r = results[seed]
        if block == "centralized":
            return r.get("metrics", {}).get("centralized", {}).get("val", {}).get("nats_per_token")
        return r.get("fedavg", {}).get("val", {}).get("nats_per_token")

    central = [val(s, "centralized") for s in sorted(results)]
    fed = [val(s, "fedavg") for s in sorted(results)]
    if any(v is None for v in central) or any(v is None for v in fed):
        print("[matrix] missing centralized/FedAvg metrics", file=sys.stderr)
        return 2

    summary = {
        "schema": "small-model-matrix/1",
        "status": "completed",
        "is_product_claim": False,
        "is_federated_deployment": False,
        "disclaimer": (
            "Standalone single-machine seed matrix. Not a product claim, not a "
            "federated-learning deployment, not a Mohawk Fabric quality/security benchmark."
        ),
        "generated_at_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "wall_seconds": round(time.time() - started, 1),
        "config": {
            "epochs": args.epochs,
            "fedavg_rounds": args.fedavg_rounds or args.epochs,
            "d_model": args.d_model,
            "n_layers": args.n_layers,
            "n_heads": args.n_heads,
            "ffn_dim": args.ffn_dim,
            "seq_len": args.seq_len,
            "batch_size": args.batch_size,
            "lr": args.lr,
            "weight_decay": args.weight_decay,
            "threads_per_job": args.threads_per_job,
            "parallel": args.parallel,
            "seeds": sorted(args.seeds),
        },
        "runs": [
            {
                "seed": seed,
                "status": results[seed].get("status"),
                "elapsed_seconds": results[seed].get("elapsed_seconds"),
                "params": results[seed].get("model", {}).get("params"),
                "centralized_val_nats_per_token": val(seed, "centralized"),
                "fedavg_val_nats_per_token": val(seed, "fedavg"),
                "results_path": str(Path(results[seed]["_runner"]["log"]).parent / "results.json"),
            }
            for seed in sorted(results)
        ],
        "summary": {
            "centralized_val_nats_per_token": stat(central),
            "fedavg_val_nats_per_token": stat(fed),
            "fedavg_minus_centralized": stat([f - c for f, c in zip(fed, central)]),
        },
    }

    summary_out.write_text(json.dumps(summary, indent=2) + "\n", encoding="utf-8")

    lines = [
        "Small-model seed matrix (standalone experiment, not product FL/quality)",
        "=" * 78,
        f"config: {args.n_layers}L d_model={args.d_model} ffn={args.ffn_dim} "
        f"seq={args.seq_len} batch={args.batch_size} epochs={args.epochs} "
        f"fedavg_rounds={args.fedavg_rounds or args.epochs}",
        f"seeds: {', '.join(map(str, sorted(args.seeds)))}  parallel={args.parallel}",
        "",
        f"{'seed':>4}  {'centralized val':>16}  {'FedAvg val':>12}  {'delta':>9}  {'elapsed s':>10}",
    ]
    for seed in sorted(results):
        c = val(seed, "centralized")
        f = val(seed, "fedavg")
        lines.append(
            f"{seed:>4}  {c:>16.4f}  {f:>12.4f}  {f - c:>+9.4f}  "
            f"{results[seed].get('elapsed_seconds', 0):>10.1f}"
        )
    lines += [
        "",
        f"centralized mean±std: {summary['summary']['centralized_val_nats_per_token']['mean']:.4f} "
        f"± {summary['summary']['centralized_val_nats_per_token']['std']:.4f}",
        f"FedAvg mean±std:      {summary['summary']['fedavg_val_nats_per_token']['mean']:.4f} "
        f"± {summary['summary']['fedavg_val_nats_per_token']['std']:.4f}",
        f"FedAvg-centralized:   "
        f"{summary['summary']['fedavg_minus_centralized']['mean']:+.4f} "
        f"± {summary['summary']['fedavg_minus_centralized']['std']:.4f}",
        "",
        "Not a product FL deployment or quality claim.",
    ]
    (args.outdir / "matrix_summary.txt").write_text("\n".join(lines) + "\n", encoding="utf-8")
    print("\n".join(lines), flush=True)
    print(f"[matrix] wrote {summary_out}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())