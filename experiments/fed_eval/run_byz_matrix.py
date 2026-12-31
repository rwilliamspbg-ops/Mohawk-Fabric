#!/usr/bin/env python3
"""Phase 3 Byzantine/Sybil matrix runner.

Builds the grid from ``byz_matrix.json`` (or a user-supplied JSON config),
runs every cell/seed in a thread pool, and writes:

* ``runs.jsonl``   -- one full per-config result (or error) per line.
* ``runs.csv``     -- flat per-config table with provenance and retention metrics.
* ``summary.csv``  -- one row per (n, f, Sybil, aggregator, attack) cell, with
  attack impact and the FedAvg no-BFT baseline comparison.
* ``results.json`` -- machine-readable cells, failures, comparisons, metadata.
* ``matrix_meta.json`` -- compact preset/grid/environment metadata.

The runner never mutates the 63-run matrix: it is a separate entry point with
its own config/preset and defaults to ``dp-mode=none`` and ``secagg-mode=none``.

Exit codes: 0 = all expected runs succeeded and all cells complete; 2 = at
least one run failed (valid cells may still be present); 1 = config/runner
error (bad preset, missing file, invalid grid).

Scope: toy single-process simulation.  These results are not a BFT proof,
Sybil-resistance proof, production deployment, or real WAN/DP guarantee.
See ``P13_BYZANTINE_SYBIL.md`` and ``CLAIM_BOUNDARY.md``.
"""

from __future__ import annotations

import argparse
import contextlib
import csv
import io
import json
import math
import platform
import statistics
import sys
import time
from concurrent.futures import ProcessPoolExecutor, ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable, Sequence

sys.path.insert(0, str(Path(__file__).resolve().parent))
import fed_eval  # noqa: E402
from byz_worker import run_one as worker_run_one  # noqa: E402
from robust_aggregation import supported_aggregators  # noqa: E402


SCHEMA = "fed-eval-byz-matrix/1"

# Defaults for user-supplied matrix templates that omit optional keys.  The
# full/smoke presets carry an explicit template; this keeps ad-hoc configs from
# failing on missing optional fields.
DEFAULT_TEMPLATE: dict[str, Any] = {
    "method": "fedavg",
    "alpha": 1.0,
    "rounds": 10,
    "central_epochs": 6,
    "local_epochs": 1,
    "batch_size": 32,
    "lr": 1e-3,
    "scaffold_corr_scale": 0.003,
    "secure_agg": False,
    "secagg_mode": "none",
    "secagg_dropout_rate": 0.0,
    "secagg_max_attempts": 5,
    "dp_mode": "none",
    "dp_noise_multiplier": 0.0,
    "dp_sigma": 0.0,
    "dp_clip": 0.0,
    "dp_epsilon": 0.0,
    "dp_delta": 1e-5,
    "dp_batch_size": None,
    "dp_sample_rate": None,
    "dp_grad_chunk_size": 8,
    "dp_max_order": 256,
    "adaptive_attack": False,
    "weight_decay": 0.01,
    "seq_len": 128,
    "d_model": 224,
    "n_layers": 5,
    "n_heads": 4,
    "ffn_dim": 768,
    "dropout": 0.0,
    "val_fraction": 0.1,
    "data_limit": None,
    "label_flip_frac": 0.2,
    "scale": 5.0,
    "gaussian_sigma": 0.01,
    "alie_scale": 1.0,
    "alie_target": "global",
    "byzantine_f": 1,
    "sybil_identities": 0,
    "byzantine_clients": 1,
    "sybil_clients": 0,
    "aggregator": None,
    "bft_protection": False,
    "equal_clients": False,
    "device": "auto",
    "threads": 2,
    "wan_latency_ms": 0.0,
    "wan_bandwidth_mbps": 0.0,
    "wan_loss": 0.0,
}
SUMMARY_COLUMNS = [
    "preset",
    "n_clients",
    "sybil_identities",
    "byzantine_f",
    "byzantine_total",
    "honest_clients",
    "n_participants",
    "aggregator",
    "attack",
    "n_seeds",
    "expected_seeds",
    "ok_runs",
    "failed_runs",
    "status",
    "central_mean",
    "fedavg_mean",
    "delta_mean",
    "delta_std",
    "wall_mean_s",
    "honest_participation_mean",
    "honest_participation_min",
    "honest_aggregation_retention_mean",
    "honest_aggregation_retention_min",
    "byz_included_mean",
    "byz_included_max",
    "attack_impact_mean",
    "attack_impact_std",
    "baseline_delta_mean",
    "robust_vs_baseline_mean",
    "notes",
]
RUN_COLUMNS = [
    "preset",
    "n_clients",
    "sybil_identities",
    "byzantine_f",
    "byzantine_total",
    "honest_clients",
    "n_participants",
    "aggregator",
    "attack",
    "seed",
    "ok",
    "error",
    "val_nats_per_token",
    "delta",
    "central_val",
    "honest_participation_mean",
    "honest_participation_min",
    "honest_aggregation_retention_mean",
    "honest_aggregation_retention_min",
    "byz_included_mean",
    "byz_included_max",
    "aggregation",
    "effective_aggregation",
    "wall_seconds",
    "git_sha",
    "git_dirty",
    "config_json",
]


# ---------------------------------------------------------------------------
# Grid / config construction
# ---------------------------------------------------------------------------


def _fmap(preset: dict[str, Any]) -> dict[int, list[int]]:
    raw = preset.get("byzantine_f", {})
    if not isinstance(raw, dict):
        raise ValueError("byzantine_f must be an object mapping n_clients -> [f, ...]")
    out: dict[int, list[int]] = {}
    for key, values in raw.items():
        n = int(key)
        vals = [int(v) for v in values]
        if not vals:
            raise ValueError(f"byzantine_f[{n}] is empty")
        for f in vals:
            if f < 0 or f >= n:
                raise ValueError(
                    f"invalid f={f} for n_clients={n}: require 0 <= f < n"
                )
        out[n] = vals
    for n in preset.get("n_clients", []):
        if int(n) not in out:
            raise ValueError(f"byzantine_f has no entry for n_clients={n}")
    return out


def load_preset(config_path: Path, preset_name: str) -> dict[str, Any]:
    if not config_path.exists():
        raise FileNotFoundError(f"matrix config not found: {config_path}")
    data = json.loads(config_path.read_text(encoding="utf-8"))
    presets = data.get("presets")
    if not isinstance(presets, dict) or preset_name not in presets:
        available = ", ".join(sorted(presets)) if isinstance(presets, dict) else "none"
        raise ValueError(f"unknown preset {preset_name!r}; available: {available}")
    preset = presets[preset_name]
    # Validate the grid up front so a bad config fails before any training.
    n_clients = [int(n) for n in preset.get("n_clients", [])]
    if not n_clients:
        raise ValueError("preset n_clients must be non-empty")
    fm = _fmap(preset)
    sybils = [int(s) for s in preset.get("sybil_identities", [])]
    if any(s < 0 for s in sybils):
        raise ValueError("sybil_identities must be non-negative")
    aggregators = [str(a) for a in preset.get("aggregators", [])]
    unknown = [a for a in aggregators if a not in supported_aggregators()]
    if unknown:
        raise ValueError(
            f"preset uses unsupported aggregators {unknown}; "
            f"supported: {', '.join(supported_aggregators())}"
        )
    attacks = [str(a) for a in preset.get("attacks", [])]
    valid_attacks = set(fed_eval.ATTACKS)
    unknown_attacks = [a for a in attacks if a not in valid_attacks]
    if unknown_attacks:
        raise ValueError(
            f"preset uses unsupported attacks {unknown_attacks}; "
            f"supported: {', '.join(fed_eval.ATTACKS)}"
        )
    seeds = [int(s) for s in preset.get("seeds", [])]
    if not seeds:
        raise ValueError("preset seeds must be non-empty")
    template = preset.get("template")
    if not isinstance(template, dict):
        raise ValueError("preset.template must be an object")
    if "method" not in template:
        raise ValueError("preset.template.method is required (use fedavg for the matrix)")
    if str(template["method"]) != "fedavg":
        raise ValueError(
            "the Byzantine matrix uses method=fedavg so the aggregator is the "
            "only variable; use run_fed_eval.py for FedProx/SCAFFOLD/FedNova methods"
        )
    if int(template.get("rounds", 0)) <= 0:
        raise ValueError("preset.template.rounds must be positive")
    if template.get("secagg_mode", "none") != "none":
        raise ValueError(
            "the Byzantine matrix uses secagg-mode=none (robust aggregation and "
            "secure aggregation are separate paths; native SecAgg is FedAvg-only)"
        )
    if template.get("dp_mode", "none") not in ("none", "update-noise"):
        raise ValueError(
            "the Byzantine matrix uses dp-mode=none/update-noise; dp-sgd rejects "
            "attacks/BFT/Sybil by design and is not part of this matrix"
        )
    return preset


def build_configs(preset: dict[str, Any]) -> list[dict[str, Any]]:
    fm = _fmap(preset)
    template = dict(DEFAULT_TEMPLATE)
    template.update(preset["template"])
    configs: list[dict[str, Any]] = []
    for n in [int(x) for x in preset["n_clients"]]:
        for f in fm[n]:
            for sybil in [int(x) for x in preset["sybil_identities"]]:
                for agg in [str(x) for x in preset["aggregators"]]:
                    for attack in [str(x) for x in preset["attacks"]]:
                        for seed in [int(x) for x in preset["seeds"]]:
                            cfg = dict(template)
                            cfg.update(
                                {
                                    "clients": n,
                                    "byzantine_f": f,
                                    "sybil_identities": sybil,
                                    # Legacy aliases: kept so old consumers/tools see
                                    # the same keys.  run_config prefers the new
                                    # byzantine_f/sybil_identities keys.
                                    "byzantine_clients": f,
                                    "sybil_clients": sybil,
                                    "aggregator": agg,
                                    "attack": attack,
                                    "seed": seed,
                                    "method": "fedavg",
                                    "bft_protection": False,
                                    "secagg_mode": "none",
                                    "dp_mode": "none",
                                }
                            )
                            configs.append(cfg)
    return configs


def cell_key(cfg: dict[str, Any]) -> tuple[int, int, int, str, str]:
    return (
        int(cfg["clients"]),
        int(cfg["byzantine_f"]),
        int(cfg["sybil_identities"]),
        str(cfg["aggregator"]),
        str(cfg["attack"]),
    )


def cell_label(key: Sequence[Any]) -> str:
    n, f, s, agg, attack = key
    return f"n{n}_f{f}_s{s}_{agg}_{attack}"


# ---------------------------------------------------------------------------
# Execution / aggregation
# ---------------------------------------------------------------------------


def run_one(cfg: dict[str, Any]) -> dict[str, Any]:
    """Run one config, capturing stdout and returning a flat record."""
    buf = io.StringIO()
    started = time.time()
    try:
        with contextlib.redirect_stdout(buf):
            result = fed_eval.run_config(cfg, verbose=False)
        return {
            "ok": True,
            "error": None,
            "stdout_tail": buf.getvalue()[-1000:],
            "wall_seconds": round(time.time() - started, 3),
            "result": result,
        }
    except Exception as exc:  # noqa: BLE001 - record per-run failure, keep matrix going
        return {
            "ok": False,
            "error": f"{type(exc).__name__}: {exc}",
            "stdout_tail": buf.getvalue()[-2000:],
            "wall_seconds": round(time.time() - started, 3),
            "result": None,
        }


def _stats(values: Iterable[float | None]) -> dict[str, Any]:
    vals = [
        float(v)
        for v in values
        if v is not None and math.isfinite(float(v))
    ]
    if not vals:
        return {"count": 0}
    return {
        "count": len(vals),
        "mean": round(statistics.fmean(vals), 6),
        "std": round(statistics.stdev(vals), 6) if len(vals) > 1 else 0.0,
        "min": round(min(vals), 6),
        "max": round(max(vals), 6),
    }


def _byz_metrics(result: dict[str, Any] | None) -> dict[str, float | int | None]:
    if not result:
        return {
            "honest_participation_mean": None,
            "honest_participation_min": None,
            "honest_aggregation_retention_mean": None,
            "honest_aggregation_retention_min": None,
            "byz_included_mean": None,
            "byz_included_max": None,
        }
    bs = result.get("byz_summary") or {}
    return {
        "honest_participation_mean": bs.get("honest_participation_mean"),
        "honest_participation_min": bs.get("honest_participation_min"),
        "honest_aggregation_retention_mean": bs.get(
            "honest_aggregation_retention_mean"
        ),
        "honest_aggregation_retention_min": bs.get(
            "honest_aggregation_retention_min"
        ),
        "byz_included_mean": bs.get("byz_included_mean"),
        "byz_included_max": bs.get("byz_included_max"),
    }


def _result_summary(cfg: dict[str, Any], record: dict[str, Any]) -> dict[str, Any]:
    n, f, s, agg, attack = cell_key(cfg)
    result = record.get("result")
    summary: dict[str, Any] = {
        "preset": None,  # filled by the caller
        "n_clients": n,
        "sybil_identities": s,
        "byzantine_f": f,
        "byzantine_total": f + s,
        "honest_clients": n - f,
        "n_participants": n + s,
        "aggregator": agg,
        "attack": attack,
        "seed": int(cfg["seed"]),
        "ok": bool(record.get("ok")),
        "error": record.get("error"),
        "val_nats_per_token": None,
        "delta": None,
        "central_val": None,
        "honest_participation_mean": None,
        "honest_participation_min": None,
        "honest_aggregation_retention_mean": None,
        "honest_aggregation_retention_min": None,
        "byz_included_mean": None,
        "byz_included_max": None,
        "aggregation": None,
        "effective_aggregation": None,
        "wall_seconds": record.get("wall_seconds"),
        "git_sha": None,
        "git_dirty": None,
        "config": cfg,
        "provenance": (result or {}).get("provenance"),
    }
    if result:
        summary.update(
            {
                "val_nats_per_token": result["fedavg"]["val"]["nats_per_token"],
                "delta": result["delta"],
                "central_val": result["centralized"]["val"]["nats_per_token"],
                "aggregation": result["config"].get("effective_aggregation"),
                "effective_aggregation": result["config"].get("effective_aggregation"),
                "git_sha": (result.get("provenance") or {}).get("git", {}).get("git_sha"),
                "git_dirty": (result.get("provenance") or {}).get("git", {}).get("git_dirty"),
            }
        )
        summary.update(_byz_metrics(result))
    return summary


def _cell_summary(
    key: tuple[int, int, int, str, str],
    records: Sequence[dict[str, Any]],
    expected_seeds: int,
    preset: str,
    baseline_delta: float | None,
    impacts: Sequence[float] | None = None,
) -> dict[str, Any]:
    n, f, s, agg, attack = key
    ok = [r for r in records if r.get("ok")]
    failed = [r for r in records if not r.get("ok")]
    deltas = [r["delta"] for r in ok if r.get("delta") is not None]
    vals = [
        r["val_nats_per_token"] for r in ok
        if r.get("val_nats_per_token") is not None
    ]
    central = [
        r["central_val"] for r in ok if r.get("central_val") is not None
    ]
    walls = [r["wall_seconds"] for r in records if r.get("wall_seconds") is not None]
    honest_part = [
        r["honest_participation_mean"] for r in ok
        if r.get("honest_participation_mean") is not None
    ]
    honest_part_min = [
        r["honest_participation_min"] for r in ok
        if r.get("honest_participation_min") is not None
    ]
    retention = [
        r["honest_aggregation_retention_mean"] for r in ok
        if r.get("honest_aggregation_retention_mean") is not None
    ]
    retention_min = [
        r["honest_aggregation_retention_min"] for r in ok
        if r.get("honest_aggregation_retention_min") is not None
    ]
    byz_inc = [
        r["byz_included_mean"] for r in ok
        if r.get("byz_included_mean") is not None
    ]
    byz_inc_max = [
        r["byz_included_max"] for r in ok
        if r.get("byz_included_max") is not None
    ]

    # Paired attack impact is supplied by write_outputs from the same
    # aggregator/n/f/Sybil cell with attack=none (cross-cell lookup).
    if impacts is None:
        impacts = []

    status = "ok"
    if not ok:
        status = "failed"
    elif failed or len(ok) < expected_seeds:
        status = "partial"

    return {
        "preset": preset,
        "n_clients": n,
        "sybil_identities": s,
        "byzantine_f": f,
        "byzantine_total": f + s,
        "honest_clients": n - f,
        "n_participants": n + s,
        "aggregator": agg,
        "attack": attack,
        "n_seeds": len(ok),
        "expected_seeds": expected_seeds,
        "ok_runs": len(ok),
        "failed_runs": len(failed),
        "status": status,
        "central": _stats(central),
        "fedavg": _stats(vals),
        "delta": _stats(deltas),
        "wall_seconds": _stats(walls),
        "honest_participation": _stats(honest_part),
        "honest_participation_min": _stats(honest_part_min),
        "honest_aggregation_retention": _stats(retention),
        "honest_aggregation_retention_min": _stats(retention_min),
        "byz_included": _stats(byz_inc),
        "byz_included_max": _stats(byz_inc_max),
        "attack_impact": (
            _stats(impacts) if attack != "none"
            else {"count": len(ok), "mean": 0.0, "std": 0.0, "min": 0.0, "max": 0.0}
        ),
        "baseline_delta_mean": baseline_delta,
        "robust_vs_baseline_mean": (
            round(float(_stats(deltas).get("mean", 0.0)) - float(baseline_delta), 6)
            if baseline_delta is not None and agg != "fedavg"
            else (0.0 if agg == "fedavg" else None)
        ),
        "notes": (
            "fedavg under attack is the no-BFT/vulnerable baseline"
            if agg == "fedavg"
            else ("robust aggregator; compare delta_mean to the fedavg row"
                  if attack != "none"
                  else "no-attack robustness sanity row")
        ),
    }


def _summary_csv_row(cell: dict[str, Any]) -> dict[str, Any]:
    return {
        "preset": cell["preset"],
        "n_clients": cell["n_clients"],
        "sybil_identities": cell["sybil_identities"],
        "byzantine_f": cell["byzantine_f"],
        "byzantine_total": cell["byzantine_total"],
        "honest_clients": cell["honest_clients"],
        "n_participants": cell["n_participants"],
        "aggregator": cell["aggregator"],
        "attack": cell["attack"],
        "n_seeds": cell["n_seeds"],
        "expected_seeds": cell["expected_seeds"],
        "ok_runs": cell["ok_runs"],
        "failed_runs": cell["failed_runs"],
        "status": cell["status"],
        "central_mean": (cell["central"].get("mean") if cell["central"] else ""),
        "fedavg_mean": (cell["fedavg"].get("mean") if cell["fedavg"] else ""),
        "delta_mean": (cell["delta"].get("mean") if cell["delta"] else ""),
        "delta_std": (cell["delta"].get("std") if cell["delta"] else ""),
        "wall_mean_s": (cell["wall_seconds"].get("mean") if cell["wall_seconds"] else ""),
        "honest_participation_mean": (
            cell["honest_participation"].get("mean") if cell["honest_participation"] else ""
        ),
        "honest_participation_min": (
            cell["honest_participation_min"].get("min") if cell["honest_participation_min"] else ""
        ),
        "honest_aggregation_retention_mean": (
            cell["honest_aggregation_retention"].get("mean")
            if cell["honest_aggregation_retention"]
            else ""
        ),
        "honest_aggregation_retention_min": (
            cell["honest_aggregation_retention_min"].get("min")
            if cell["honest_aggregation_retention_min"]
            else ""
        ),
        "byz_included_mean": (
            cell["byz_included"].get("mean") if cell["byz_included"] else ""
        ),
        "byz_included_max": (
            cell["byz_included_max"].get("max") if cell["byz_included_max"] else ""
        ),
        "attack_impact_mean": (
            cell["attack_impact"].get("mean") if cell["attack_impact"] else ""
        ),
        "attack_impact_std": (
            cell["attack_impact"].get("std") if cell["attack_impact"] else ""
        ),
        "baseline_delta_mean": (
            "" if cell["baseline_delta_mean"] is None else cell["baseline_delta_mean"]
        ),
        "robust_vs_baseline_mean": (
            "" if cell["robust_vs_baseline_mean"] is None else cell["robust_vs_baseline_mean"]
        ),
        "notes": cell["notes"],
    }


# ---------------------------------------------------------------------------
# Output writers
# ---------------------------------------------------------------------------


def _write_json(path: Path, payload: dict[str, Any]) -> None:
    path.write_text(json.dumps(payload, indent=2, sort_keys=False) + "\n", encoding="utf-8")


def _write_csv(path: Path, columns: Sequence[str], rows: Iterable[dict[str, Any]]) -> None:
    with path.open("w", newline="", encoding="utf-8") as fh:
        writer = csv.DictWriter(fh, fieldnames=list(columns), extrasaction="ignore")
        writer.writeheader()
        for row in rows:
            writer.writerow({k: row.get(k, "") for k in columns})


def write_outputs(
    outdir: Path,
    preset_name: str,
    preset: dict[str, Any],
    configs: list[dict[str, Any]],
    records: list[dict[str, Any]],
    started: float,
) -> dict[str, Any]:
    outdir.mkdir(parents=True, exist_ok=True)
    by_cell: dict[tuple[int, int, int, str, str], list[dict[str, Any]]] = {}
    for cfg, record in zip(configs, records):
        by_cell.setdefault(cell_key(cfg), []).append(_result_summary(cfg, record))

    expected_cells = {
        (int(n), int(f), int(s), str(a), str(t))
        for n in preset["n_clients"]
        for f in _fmap(preset)[int(n)]
        for s in preset["sybil_identities"]
        for a in preset["aggregators"]
        for t in preset["attacks"]
    }
    expected_seeds = len(preset["seeds"])
    # Baseline deltas: fedavg aggregator cell mean delta for the same n/f/Sybil/attack.
    delta_by_cell = {
        key: (cell.get("delta") or {}).get("mean")
        for key, cell in (
            (k, _cell_summary(k, v, expected_seeds, preset_name, None))
            for k, v in by_cell.items()
        )
    }
    # Per-seed attack=none deltas for the same aggregator/n/f/Sybil, used for
    # paired per-seed attack impact (delta_attack - delta_none).
    none_seed_delta: dict[tuple[int, int, int, str], dict[int, float]] = {}
    for key, records_for_cell in by_cell.items():
        n, f, s, agg, attack = key
        if attack != "none":
            continue
        none_seed_delta[(n, f, s, agg)] = {
            int(r["seed"]): float(r["delta"])
            for r in records_for_cell
            if r.get("ok") and r.get("delta") is not None
        }
    # Two-pass: first pass without baselines/impacts, then attach the fedavg
    # baseline and the paired attack impact.
    cells: list[dict[str, Any]] = []
    for key in sorted(by_cell, key=lambda k: (k[0], k[1], k[2], k[3], k[4])):
        n, f, s, agg, attack = key
        if attack == "none":
            impacts = [0.0] * sum(1 for r in by_cell[key] if r.get("ok"))
        else:
            none_map = none_seed_delta.get((n, f, s, agg), {})
            impacts = [
                float(r["delta"]) - none_map[int(r["seed"])]
                for r in by_cell[key]
                if r.get("ok") and r.get("delta") is not None
                and int(r["seed"]) in none_map
            ]
        agg_order = {name: i for i, name in enumerate(supported_aggregators())}
        baseline = delta_by_cell.get((n, f, s, "fedavg", attack))
        cells.append(
            _cell_summary(key, by_cell[key], expected_seeds, preset_name, baseline, impacts)
        )
    cells.sort(
        key=lambda c: (
            c["n_clients"],
            c["byzantine_f"],
            c["sybil_identities"],
            agg_order.get(c["aggregator"], 99),
            c["attack"],
        )
    )

    failures = [
        {
            "cell": cell_label(cell_key(cfg)),
            "seed": int(cfg["seed"]),
            "error": record.get("error"),
            "config": cfg,
            "stdout_tail": record.get("stdout_tail", ""),
        }
        for cfg, record in zip(configs, records)
        if not record.get("ok")
    ]
    ok_runs = sum(1 for r in records if r.get("ok"))
    failed_runs = len(records) - ok_runs
    complete = failed_runs == 0 and len(records) == len(configs)

    # Flat per-config CSV.
    run_rows: list[dict[str, Any]] = []
    for cfg, record in zip(configs, records):
        summary = _result_summary(cfg, record)
        run_rows.append(
            {
                "preset": preset_name,
                "n_clients": summary["n_clients"],
                "sybil_identities": summary["sybil_identities"],
                "byzantine_f": summary["byzantine_f"],
                "byzantine_total": summary["byzantine_total"],
                "honest_clients": summary["honest_clients"],
                "n_participants": summary["n_participants"],
                "aggregator": summary["aggregator"],
                "attack": summary["attack"],
                "seed": summary["seed"],
                "ok": summary["ok"],
                "error": summary["error"] or "",
                "val_nats_per_token": (
                    "" if summary["val_nats_per_token"] is None else summary["val_nats_per_token"]
                ),
                "delta": "" if summary["delta"] is None else summary["delta"],
                "central_val": (
                    "" if summary["central_val"] is None else summary["central_val"]
                ),
                "honest_participation_mean": (
                    "" if summary["honest_participation_mean"] is None else summary["honest_participation_mean"]
                ),
                "honest_participation_min": (
                    "" if summary["honest_participation_min"] is None else summary["honest_participation_min"]
                ),
                "honest_aggregation_retention_mean": (
                    "" if summary["honest_aggregation_retention_mean"] is None else summary["honest_aggregation_retention_mean"]
                ),
                "honest_aggregation_retention_min": (
                    "" if summary["honest_aggregation_retention_min"] is None else summary["honest_aggregation_retention_min"]
                ),
                "byz_included_mean": (
                    "" if summary["byz_included_mean"] is None else summary["byz_included_mean"]
                ),
                "byz_included_max": (
                    "" if summary["byz_included_max"] is None else summary["byz_included_max"]
                ),
                "aggregation": summary["aggregation"] or "",
                "effective_aggregation": summary["effective_aggregation"] or "",
                "wall_seconds": summary["wall_seconds"] if summary["wall_seconds"] is not None else "",
                "git_sha": summary["git_sha"] or "",
                "git_dirty": "" if summary["git_dirty"] is None else summary["git_dirty"],
                "config_json": json.dumps(cfg, sort_keys=True, separators=(",", ":")),
            }
        )
    _write_csv(outdir / "runs.csv", RUN_COLUMNS, run_rows)

    # Cell summary CSV.
    _write_csv(
        outdir / "summary.csv",
        SUMMARY_COLUMNS,
        [_summary_csv_row(c) for c in cells],
    )

    # Full per-config JSONL (the authoritative per-run artifact).
    with (outdir / "runs.jsonl").open("w", encoding="utf-8") as fh:
        for cfg, record in zip(configs, records):
            fh.write(
                json.dumps(
                    {
                        "cell": cell_label(cell_key(cfg)),
                        "seed": int(cfg["seed"]),
                        "ok": bool(record.get("ok")),
                        "error": record.get("error"),
                        "wall_seconds": record.get("wall_seconds"),
                        "config": cfg,
                        "result": record.get("result"),
                    },
                    ensure_ascii=False,
                )
                + "\n"
            )

    provenance = fed_eval._provenance(dict(preset["template"], seed=int(preset["seeds"][0])))
    meta = {
        "schema": SCHEMA,
        "preset": preset_name,
        "generated_at_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "git": fed_eval._git_info(),
        "environment": {
            "python": sys.version.split()[0],
            "torch": __import__("torch").__version__,
            "platform": platform.platform(),
            "processor": platform.processor(),
            "threads": int(preset["template"].get("threads", 1)),
            "device": str(preset["template"].get("device", "cpu")),
        },
        "matrix": {
            "n_clients": [int(x) for x in preset["n_clients"]],
            "byzantine_f": {str(k): [int(x) for x in v] for k, v in _fmap(preset).items()},
            "sybil_identities": [int(x) for x in preset["sybil_identities"]],
            "aggregators": [str(x) for x in preset["aggregators"]],
            "attacks": [str(x) for x in preset["attacks"]],
            "seeds": [int(x) for x in preset["seeds"]],
            "expected_cells": len(expected_cells),
            "actual_cells": len(cells),
            "expected_runs": len(configs),
            "actual_runs": len(records),
            "ok_runs": ok_runs,
            "failed_runs": failed_runs,
            "complete": complete,
        },
        "template": preset["template"],
        "limits": [
            "Toy single-process simulation; not a product FL/WAN deployment.",
            "Same-process clients; no network/transport/security/privacy guarantees.",
            "Multi-Krum/coordinate-median/trimmed-mean are synchronous toy rules; not a BFT proof.",
            "Sybil identities are extra cloned Byzantine participants; not a Sybil-resistance proof.",
            "Attacks are toy poisoning rules; alie is adaptive within a round but not an adversary-model proof.",
            "dp-mode=none/update-noise only; dp-sgd rejects attacks/BFT/Sybil by design.",
            "No real WAN, no production deployment, no convergence/robustness guarantee.",
        ],
        "reproduce": (
            "python experiments/fed_eval/run_byz_matrix.py "
            f"--preset {preset_name} --outdir {outdir} --parallel 12"
        ),
    }
    _write_json(outdir / "results.json", {
        "schema": SCHEMA,
        "preset": preset_name,
        "generated_at_utc": meta["generated_at_utc"],
        "git": meta["git"],
        "environment": meta["environment"],
        "matrix": meta["matrix"],
        "template": preset["template"],
        "cells": cells,
        "failures": failures,
        "limits": meta["limits"],
        "reproduce": meta["reproduce"],
    })
    _write_json(outdir / "matrix_meta.json", meta)
    print(
        f"[byz-matrix] {preset_name}: {ok_runs}/{len(records)} runs ok, "
        f"{len(cells)} cells, {len(failures)} failures -> {outdir} "
        f"({time.time() - started:.1f}s)",
        flush=True,
    )
    if not complete:
        print(
            f"[byz-matrix] WARNING: incomplete/failed matrix; "
            f"{failed_runs} failed run(s), see results.json failures",
            flush=True,
        )
    return meta


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


def _load_records(path: Path) -> list[dict[str, Any]]:
    if not path.exists():
        return []
    out: list[dict[str, Any]] = []
    with path.open(encoding="utf-8") as fh:
        for line in fh:
            line = line.strip()
            if line:
                out.append(json.loads(line))
    return out


def _run_key(cfg: dict[str, Any]) -> tuple[int, int, int, str, str, int]:
    return (
        int(cfg["clients"]), int(cfg["byzantine_f"]), int(cfg["sybil_identities"]),
        str(cfg["aggregator"]), str(cfg["attack"]), int(cfg["seed"]),
    )


def _result_key(item: dict[str, Any]) -> tuple[int, int, int, str, str, int] | None:
    cfg = item.get("config")
    if not isinstance(cfg, dict):
        result = item.get("result")
        cfg = result.get("config") if isinstance(result, dict) else None
    if not isinstance(cfg, dict):
        return None
    try:
        return (
            int(cfg["clients"]), int(cfg["byzantine_f"]), int(cfg["sybil_identities"]),
            str(cfg["aggregator"]), str(cfg["attack"]), int(item["seed"]),
        )
    except (KeyError, TypeError, ValueError):
        return None


def _align_records(
    outdir: Path, configs: list[dict[str, Any]]
) -> list[dict[str, Any]]:
    """Read runs.jsonl and align records to the config order (authoritative)."""
    path = outdir / "runs.jsonl"
    by_key: dict[tuple[int, int, int, str, str, int], dict[str, Any]] = {}
    if path.exists():
        for item in _load_records(path):
            key = _result_key(item)
            if key is not None:
                by_key[key] = item
    aligned: list[dict[str, Any]] = []
    for cfg in configs:
        item = by_key.get(_run_key(cfg))
        if item is None:
            aligned.append({
                "ok": False,
                "error": "missing from runs.jsonl",
                "wall_seconds": None,
                "result": None,
            })
        else:
            aligned.append({
                "ok": bool(item.get("ok")),
                "error": item.get("error"),
                "wall_seconds": item.get("wall_seconds"),
                "result": item.get("result"),
            })
    return aligned


def main() -> int:
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("--config", type=Path, default=Path(__file__).resolve().parent / "byz_matrix.json")
    p.add_argument("--preset", default="full",
                   help="Preset name in --config (built-in: full, smoke; custom presets are allowed).")
    p.add_argument("--outdir", type=Path, default=Path(__file__).resolve().parent / "results_p3_byz")
    p.add_argument("--parallel", type=int, default=8)
    p.add_argument("--resume", action="store_true",
                   help="Skip successful runs already present in runs.jsonl; retry failures.")
    p.add_argument("--max-configs", type=int, default=None,
                   help="Run only the first N configs (for smoke/CI checks).")
    p.add_argument("--quiet", action="store_true", help="Suppress per-config progress lines.")
    args = p.parse_args()
    if args.parallel < 1:
        print("[byz-matrix] --parallel must be >= 1", file=sys.stderr)
        return 1

    try:
        preset = load_preset(args.config, args.preset)
    except Exception as exc:  # noqa: BLE001
        print(f"[byz-matrix] config error: {exc}", file=sys.stderr)
        return 1

    configs = build_configs(preset)
    if args.max_configs is not None:
        configs = configs[: max(0, args.max_configs)]
    if not configs:
        print("[byz-matrix] empty grid", file=sys.stderr)
        return 1

    args.outdir.mkdir(parents=True, exist_ok=True)
    runs_path = args.outdir / "runs.jsonl"
    if args.resume and runs_path.exists():
        prior = _load_records(runs_path)
        done = {_result_key(item) for item in prior if _result_key(item) is not None}
        done = {k for k in done if k is not None}
        configs = [cfg for cfg in configs if _run_key(cfg) not in done]
    else:
        # Start a fresh JSONL; subsequent appends use "a" below.
        runs_path.write_text("", encoding="utf-8")
    write_mode = "a"

    started = time.time()
    ok_count = 0
    failed_count = 0
    # Process pool: the training loop is GIL-bound, so threads give little
    # throughput.  parallel=1 uses threads for a simple in-process smoke run.
    if args.parallel > 1:
        executor_cls: Any = ProcessPoolExecutor
    else:
        executor_cls = ThreadPoolExecutor
    with executor_cls(max_workers=max(1, args.parallel)) as pool:
        futures = {pool.submit(worker_run_one, cfg): cfg for cfg in configs}
        total = len(futures)
        for i, future in enumerate(as_completed(futures), 1):
            cfg = futures[future]
            record = future.result()
            if record.get("ok"):
                ok_count += 1
            else:
                failed_count += 1
            with runs_path.open(write_mode, encoding="utf-8") as fh:
                fh.write(
                    json.dumps(
                        {
                            "cell": cell_label(cell_key(cfg)),
                            "seed": int(cfg["seed"]),
                            "ok": bool(record.get("ok")),
                            "error": record.get("error"),
                            "wall_seconds": record.get("wall_seconds"),
                            "config": cfg,
                            "result": record.get("result"),
                        },
                        ensure_ascii=False,
                    )
                    + "\n"
                )
            if not args.quiet and (i % 25 == 0 or i == total):
                print(
                    f"[byz-matrix] {i}/{total} ok={ok_count} failed={failed_count} "
                    f"elapsed={time.time() - started:.1f}s",
                    flush=True,
                )

    aligned = _align_records(args.outdir, configs)
    meta = write_outputs(
        args.outdir, args.preset, preset, configs, aligned, started
    )
    return 0 if meta["matrix"]["complete"] else 2


if __name__ == "__main__":
    raise SystemExit(main())
