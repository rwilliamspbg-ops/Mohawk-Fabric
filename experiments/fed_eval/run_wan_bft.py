#!/usr/bin/env python3
"""Run and aggregate the controlled WAN/BFT matrix using the multi-process harness.

The orchestrator starts one coordinator plus eight clients per configuration,
collects their JSON/log artifacts, and writes a run-level JSONL, a cell summary,
topology/metadata, and optional plots.  It is designed for the single-primary
controlled approximation documented in ``wan_bft_plan.md``.
"""

from __future__ import annotations

import argparse
import csv
import json
import math
import os
import platform
import statistics
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable, Sequence

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

from wan_bft_harness import AGGREGATORS, ATTACKS, run_one  # noqa: E402

SCHEMA = "fed-eval-wan-bft-matrix/1"


def json_load(path: Path, default: Any) -> Any:
    if not path.exists():
        return default
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return default


def git_info() -> dict[str, str]:
    def run(*args: str) -> str:
        try:
            return subprocess.check_output(args, text=True, stderr=subprocess.DEVNULL).strip()
        except Exception:
            return ""
    return {
        "sha": run("git", "rev-parse", "HEAD"),
        "branch": run("git", "rev-parse", "--abbrev-ref", "HEAD"),
        "dirty": run("git", "status", "--porcelain") != "",
        "remote": run("git", "config", "--get", "remote.origin.url"),
    }


def configs(args: argparse.Namespace) -> list[dict[str, Any]]:
    out = []
    for aggregator in args.aggregators:
        for f in args.f_values:
            for sybil in args.sybil_values:
                for attack in args.attacks:
                    for seed in args.seeds:
                        out.append(
                            {
                                "aggregator": aggregator,
                                "f": int(f),
                                "sybil": int(sybil),
                                "attack": attack,
                                "seed": int(seed),
                            }
                        )
    if args.limit:
        out = out[: args.limit]
    return out


def mean(values: Sequence[float]) -> float | None:
    vals = [float(v) for v in values if v is not None and math.isfinite(float(v))]
    return statistics.mean(vals) if vals else None


def stdev(values: Sequence[float]) -> float | None:
    vals = [float(v) for v in values if v is not None and math.isfinite(float(v))]
    return statistics.pstdev(vals) if len(vals) > 1 else None


def p95(values: Sequence[float]) -> float | None:
    vals = sorted(float(v) for v in values if v is not None and math.isfinite(float(v)))
    if not vals:
        return None
    idx = min(len(vals) - 1, max(0, int(round(0.95 * (len(vals) - 1)))))
    return vals[idx]


def _link_sum(*groups: dict[str, Any] | None) -> dict[str, int]:
    keys = ("sent", "dropped", "retries", "ack_timeouts", "acks", "received", "duplicate", "ack_sent")
    out = {k: 0 for k in keys}
    for group in groups:
        if not group:
            continue
        if isinstance(group, list):
            groups_iter = group
        else:
            groups_iter = [group]
        for item in groups_iter:
            if not isinstance(item, dict):
                continue
            for k in keys:
                out[k] += int(item.get(k, 0) or 0)
    return out


def build_summary(runs: list[dict[str, Any]], args: argparse.Namespace) -> list[dict[str, Any]]:
    by_cell: dict[tuple[str, int, int, str], list[dict[str, Any]]] = {}
    for r in runs:
        key = (r["aggregator"], int(r["f"]), int(r["sybil"]), r["attack"])
        by_cell.setdefault(key, []).append(r)

    none_by_key: dict[tuple[str, int, int], dict[str, Any]] = {}
    for r in runs:
        if r["attack"] == "none" and r.get("ok"):
            none_by_key[(r["aggregator"], int(r["f"]), int(r["sybil"]))] = r

    rows: list[dict[str, Any]] = []
    for key in sorted(by_cell, key=lambda k: (AGGREGATORS.index(k[0]), k[1], k[2], ATTACKS.index(k[3]))):
        aggregator, f, sybil, attack = key
        rs = by_cell[key]
        ok = [r for r in rs if r.get("ok")]
        failed = [r for r in rs if not r.get("ok")]
        finals = [
            float(r["server"]["final_mse"])
            for r in ok
            if r.get("server") and math.isfinite(float(r["server"]["final_mse"]))
        ]
        selected = []
        honest_part = []
        byz_inc = []
        round_seconds = []
        link_totals = []
        for r in ok:
            srv = r.get("server") or {}
            pr = srv.get("per_round") or []
            if pr:
                selected.append(pr[-1].get("byz_included"))
                honest_part.append(pr[-1].get("honest_participation"))
                round_seconds.append(pr[-1].get("seconds"))
            # combine server link stats plus client link stats
            link_totals.append(
                _link_sum(srv.get("link_stats"), *[c.get("link_stats") for c in r.get("clients") or []])
            )
        none = none_by_key.get((aggregator, f, sybil))
        delta = None
        delta_std = None
        if none is not None and attack != "none":
            pairs = []
            for r in ok:
                # Match by seed; the baseline row for the same attack=none exists.
                n = next((x for x in by_cell.get((aggregator, f, sybil, "none"), []) if int(x.get("seed")) == int(r.get("seed")) and x.get("ok")), None)
                if n is not None and r.get("server") and n.get("server"):
                    pairs.append(float(r["server"]["final_mse"]) - float(n["server"]["final_mse"]))
            if pairs:
                delta = mean(pairs)
                delta_std = stdev(pairs)

        rows.append(
            {
                "aggregator": aggregator,
                "f": f,
                "sybil": sybil,
                "attack": attack,
                "n_seeds": len(rs),
                "ok_runs": len(ok),
                "failed_runs": len(failed),
                "status": "ok" if len(ok) == len(rs) else ("failed" if failed else "missing"),
                "final_mse_mean": mean(finals),
                "final_mse_std": stdev(finals),
                "final_mse_min": min(finals) if finals else None,
                "final_mse_max": max(finals) if finals else None,
                "byz_included_mean": mean(selected),
                "byz_included_min": min(selected) if selected else None,
                "honest_participation_mean": mean(honest_part),
                "honest_participation_min": min(honest_part) if honest_part else None,
                "round_seconds_mean": mean(round_seconds),
                "round_seconds_p95": p95(round_seconds),
                "sent_frames_mean": mean([x["sent"] for x in link_totals]),
                "dropped_frames_mean": mean([x["dropped"] for x in link_totals]),
                "retries_mean": mean([x["retries"] for x in link_totals]),
                "ack_timeouts_mean": mean([x["ack_timeouts"] for x in link_totals]),
                "attack_delta_vs_none_mean": delta,
                "attack_delta_vs_none_std": delta_std,
                "notes": "",
            }
        )
    return rows


def write_csv(path: Path, rows: list[dict[str, Any]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    if not rows:
        path.write_text("", encoding="utf-8")
        return
    fields = list(rows[0].keys())
    with path.open("w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=fields)
        w.writeheader()
        for row in rows:
            w.writerow({k: ("" if row.get(k) is None else row.get(k)) for k in fields})


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--outdir", default="verification/mohawk-wan-bft-verification-20261231-211500")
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
    p.add_argument("--aggregators", nargs="+", default=list(AGGREGATORS))
    p.add_argument("--f-values", nargs="+", type=int, default=[1, 2])
    p.add_argument("--sybil-values", nargs="+", type=int, default=[0, 2])
    p.add_argument("--attacks", nargs="+", default=list(ATTACKS))
    p.add_argument("--seeds", nargs="+", type=int, default=[42, 43, 44])
    p.add_argument("--limit", type=int, default=0)
    p.add_argument("--retries", type=int, default=2, help="Attempts per config (minimum 1).")
    p.add_argument("--skip-runs", action="store_true", help="only aggregate an existing runs.jsonl")
    args = p.parse_args()

    outdir = Path(args.outdir)
    outdir.mkdir(parents=True, exist_ok=True)
    runs_path = outdir / "runs.jsonl"
    if args.skip_runs:
        runs = [json.loads(line) for line in runs_path.read_text(encoding="utf-8").splitlines() if line.strip()]
    else:
        configs_list = configs(args)
        runs = []
        print(json.dumps({"event": "start", "runs": len(configs_list), "outdir": str(outdir)}), flush=True)
        started = time.time()
        for i, cfg in enumerate(configs_list, 1):
            run_id = f"{cfg['aggregator']}_f{cfg['f']}_s{cfg['sybil']}_{cfg['attack'].replace('-', '_')}_seed{cfg['seed']}"
            run_dir = outdir / "runs" / run_id
            print(json.dumps({"event": "run_start", "i": i, "total": len(configs_list), "run_id": run_id}), flush=True)
            attempts = 0
            while True:
                attempts += 1
                rec = run_one(
                    run_dir,
                    cfg["aggregator"],
                    cfg["f"],
                    cfg["sybil"],
                    cfg["attack"],
                    cfg["seed"],
                    args,
                )
                rec["run_id"] = run_id
                rec["config"] = cfg
                rec["attempts"] = attempts
                if rec.get("ok") or attempts >= max(1, int(args.retries)):
                    break
                print(json.dumps({"event": "retry", "run_id": run_id, "attempt": attempts}), flush=True)
                time.sleep(1.0)
            runs.append(rec)
            with runs_path.open("a", encoding="utf-8") as f:
                f.write(json.dumps(rec, sort_keys=True, default=str) + "\n")
            print(
                json.dumps(
                    {
                        "event": "run_end",
                        "i": i,
                        "total": len(configs_list),
                        "run_id": run_id,
                        "ok": rec.get("ok"),
                        "seconds": rec.get("wall_seconds"),
                        "error": rec.get("error"),
                    },
                    sort_keys=True,
                ),
                flush=True,
            )
        print(json.dumps({"event": "runs_complete", "seconds": round(time.time() - started, 3), "ok": sum(1 for r in runs if r.get("ok")), "failed": sum(1 for r in runs if not r.get("ok"))}), flush=True)

    runs = [r for r in runs if r.get("server") is not None or r.get("ok")]
    summary = build_summary(runs, args)
    write_csv(outdir / "summary.csv", summary)
    (outdir / "results.json").write_text(
        json.dumps(
            {
                "schema": SCHEMA,
                "generated_at": datetime.now(timezone.utc).isoformat(),
                "git": git_info(),
                "environment": {
                    "python": platform.python_version(),
                    "platform": platform.platform(),
                    "torch": __import__("torch").__version__,
                },
                "args": {k: v for k, v in vars(args).items() if k != "aggregators"},
                "runs": runs,
                "summary": summary,
            },
            indent=2,
            sort_keys=True,
            default=str,
        )
        + "\n",
        encoding="utf-8",
    )
    topology = {
        "schema": SCHEMA,
        "topology": f"one primary host; {1 + args.clients} processes: 1 coordinator + {args.clients} clients; real TCP 127.0.0.1; application-level Link",
        "processes": {"coordinator": 1, "clients": args.clients, "total": 1 + args.clients},
        "network": {"transport": "TCP loopback", "latency_ms": args.latency_ms, "loss_prob": args.loss_prob,
                   "ack_timeout": args.ack_timeout, "max_retries": args.max_retries,
                   "mechanism": "stop-and-wait application frame/ACK with retries (wan_netem.Link)"},
        "matrix": {
            "aggregators": args.aggregators,
            "f_values": args.f_values,
            "sybil_values": args.sybil_values,
            "attacks": args.attacks,
            "seeds": args.seeds,
        },
        "rounds": args.rounds,
        "model": {"type": "2-layer MLP", "dim": args.dim, "hidden": 64, "samples": args.samples,
                 "eval_samples": args.eval_samples, "local_steps": args.local_steps, "lr": args.lr, "batch": args.batch},
        "note": "Controlled multi-node WAN approximation on one host; not a multi-region or production BFT study.",
    }
    (outdir / "topology.json").write_text(json.dumps(topology, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    matrix_meta = {
        "schema": SCHEMA,
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "git": git_info(),
        "args": vars(args),
        "configs": configs(args) if not args.skip_runs else None,
        "counts": {
            "planned": len(configs(args)) if not args.skip_runs else None,
            "runs": len(runs),
            "ok": sum(1 for r in runs if r.get("ok")),
            "failed": sum(1 for r in runs if not r.get("ok")),
        },
    }
    (outdir / "matrix_meta.json").write_text(json.dumps(matrix_meta, indent=2, sort_keys=True, default=str) + "\n", encoding="utf-8")
    print("SUMMARY_ROWS " + str(len(summary)))
    print("OK_RUNS " + str(sum(1 for r in runs if r.get("ok"))) + "/" + str(len(runs)))


if __name__ == "__main__":
    main()