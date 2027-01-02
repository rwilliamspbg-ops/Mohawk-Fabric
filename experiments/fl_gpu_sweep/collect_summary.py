#!/usr/bin/env python3
"""Summarize the fresh FL GPU sweep artifacts.

Reads per-config JSON files produced by experiments/fed_eval/run_fed_eval.py,
the throughput directory, and the BFT matrix summary.csv, and prints a compact
report.  It does not invent missing runs: incomplete directories are reported
as incomplete.
"""
from __future__ import annotations

import argparse
import csv
import json
import math
from collections import defaultdict
from pathlib import Path
from statistics import mean, pstdev


def load_configs(path: Path) -> list[dict]:
    out = []
    for f in sorted(path.glob("*.json")):
        if f.name in {"results.json", "matrix_meta.json"}:
            continue
        try:
            d = json.loads(f.read_text())
        except Exception:
            continue
        if "config" in d and "fedavg" in d:
            out.append(d)
    return out


def fmt(x: float, nd: int = 6) -> str:
    return f"{x:.{nd}f}" if isinstance(x, (int, float)) and math.isfinite(x) else "n/a"


def summarize_larger(path: Path) -> tuple[list[dict], list[dict]]:
    rows = load_configs(path)
    grouped = defaultdict(list)
    for d in rows:
        c = d["config"]
        if "error" in d:
            grouped[("ERROR", c.get("method", "?"), c.get("attack", "?"))].append(d)
            continue
        grouped[(c.get("method"), c.get("attack"))].append(d)
    summary = []
    for (method, attack), ds in sorted(grouped.items()):
        if method == "ERROR":
            summary.append({"method": method, "attack": attack, "runs": len(ds), "status": "FAILED"})
            continue
        fed = [d["fedavg"]["val"]["nats_per_token"] for d in ds]
        central = [d["centralized"]["val"]["nats_per_token"] for d in ds]
        deltas = [d.get("delta") for d in ds if d.get("delta") is not None]
        summary.append({
            "method": method,
            "attack": attack,
            "runs": len(ds),
            "fed_mean": round(mean(fed), 6),
            "central_mean": round(mean(central), 6),
            "delta_mean": round(mean(deltas), 6) if deltas else None,
            "delta_std": round(pstdev(deltas), 6) if len(deltas) > 1 else 0.0,
        })
    errors = [d for d in rows if "error" in d]
    return summary, [{"file": d.get("_file", "?"), "error": d["error"]} for d in errors]


def summarize_throughput(path: Path) -> list[dict]:
    rows = []
    for d in load_configs(path):
        c = d["config"]
        wall = d.get("fedavg", {}).get("wall_seconds")
        params = d.get("fedavg", {}).get("parameters")
        if not wall or wall <= 0:
            continue
        data = int(c.get("data_limit") or 0)
        seq = int(c.get("seq_len") or 0)
        rows.append({
            "seed": c.get("seed"),
            "wall_seconds": round(float(wall), 6),
            "parameters": params,
            "examples_per_s": round(data / float(wall), 3) if data else None,
            "tokens_per_s": round(data * seq / float(wall), 3) if data and seq else None,
            "delta": d.get("delta"),
        })
    return rows


def summarize_byz(path: Path) -> list[dict]:
    p = path / "summary.csv"
    if not p.exists():
        return []
    with p.open(newline="") as fh:
        return list(csv.DictReader(fh))


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--larger", type=Path, required=True)
    ap.add_argument("--throughput", type=Path, required=True)
    ap.add_argument("--byz", type=Path, required=True)
    ap.add_argument("--out", type=Path, default=None)
    args = ap.parse_args()

    summary, errors = summarize_larger(args.larger)
    print(f"# Larger-model FL sweep\n")
    print(f"Runs parsed: {sum(1 for d in load_configs(args.larger) if 'error' not in d)}; errors: {len(errors)}")
    print("| method | attack | runs | fed mean | central mean | delta mean | delta std |")
    print("|---|---|---:|---:|---:|---:|---:|")
    for r in summary:
        if r.get("status") == "FAILED":
            print(f"| {r['method']} | {r['attack']} | {r['runs']} | ERROR | ERROR | ERROR | ERROR |")
        else:
            print(f"| {r['method']} | {r['attack']} | {r['runs']} | {fmt(r.get('fed_mean'))} | {fmt(r.get('central_mean'))} | {fmt(r.get('delta_mean'))} | {fmt(r.get('delta_std'))} |")

    tp = summarize_throughput(args.throughput)
    print(f"\n# Throughput\n")
    print(f"Runs parsed: {len(tp)}")
    print("| seed | wall s | parameters | examples/s | tokens/s | delta |")
    print("|---:|---:|---:|---:|---:|---:|")
    for r in tp:
        print(f"| {r['seed']} | {r['wall_seconds']} | {r['parameters']} | {r['examples_per_s']} | {r['tokens_per_s']} | {fmt(r['delta'])} |")

    byz = summarize_byz(args.byz)
    print(f"\n# BFT matrix\n")
    print(f"Rows: {len(byz)}")
    if byz:
        print("| n | f | aggregator | attack | ok | failed | delta mean |")
        print("|---:|---:|---|---|---|---:|---:|")
        # aggregate by cell, preserving the CSV's own fields where present
        cells = defaultdict(list)
        for r in byz:
            cells[(r.get("n_clients"), r.get("byzantine_f"), r.get("aggregator"), r.get("attack"))].append(r)
        for k, rs in sorted(cells.items(), key=lambda kv: tuple(str(x) for x in kv[0])):
            deltas = [float(r["delta_mean"]) for r in rs if r.get("delta_mean") not in ("", None)]
            ok_runs = sum(int(float(r.get("ok_runs") or 0)) for r in rs)
            failed_runs = sum(int(float(r.get("failed_runs") or 0)) for r in rs)
            print(f"| {k[0]} | {k[1]} | {k[2]} | {k[3]} | {ok_runs} | {failed_runs} | {fmt(mean(deltas)) if deltas else 'n/a'} |")

    if args.out:
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(json.dumps({
            "larger_runs": len(load_configs(args.larger)),
            "larger_errors": len(errors),
            "larger_summary": summary,
            "throughput_runs": len(tp),
            "throughput": tp,
            "byz_rows": len(byz),
        }, indent=2, sort_keys=True) + "\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())