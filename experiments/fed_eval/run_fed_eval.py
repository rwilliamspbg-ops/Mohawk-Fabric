#!/usr/bin/env python3
"""Run the 63-configuration FedAvg variant matrix and aggregate results."""

from __future__ import annotations

import argparse
import csv
import json
import statistics
import sys
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))
import fed_eval  # noqa: E402
from robust_aggregation import supported_aggregators


METHODS = ["fedavg", "fedprox:0.01", "fedprox:0.1", "fedprox:1.0", "scaffold", "fednova", "multi-krum"]
ATTACKS = ["none", "label-flip", "scale"]
DEFAULT_SEEDS = [42, 43, 44]


def stats(values: list[float]) -> dict[str, Any]:
    if not values:
        return {"count": 0}
    return {
        "count": len(values),
        "mean": round(statistics.fmean(values), 6),
        "std": round(statistics.stdev(values), 6) if len(values) > 1 else 0.0,
        "min": round(min(values), 6),
        "max": round(max(values), 6),
    }


def svg_chart(aggregate: list[dict[str, Any]], path: Path) -> None:
    """Small dependency-free SVG bar chart of signed delta by method/attack."""
    methods = fed_eval.METHODS
    attacks = fed_eval.ATTACKS
    width, height = 1100, 560
    left, top, row_h, bar_w, gap = 190, 80, 90, 55, 25
    def delta_mean(r: dict) -> float:
        if "delta" in r and isinstance(r["delta"], dict):
            return float(r["delta"].get("mean", 0.0))
        return float(r.get("delta_mean", 0.0))

    max_abs = max(0.05, max(abs(delta_mean(r)) for r in aggregate))
    lines = [
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}" viewBox="0 0 {width} {height}">',
        '<rect width="100%" height="100%" fill="white"/>',
        '<text x="20" y="32" font-family="sans-serif" font-size="22">FedAvg variants: signed delta vs centralized (alpha=1.0, 10 rounds, 3 seeds)</text>',
        f'<line x1="{left}" y1="{top}" x2="{left}" y2="{top+row_h*len(attacks)+40}" stroke="#333"/>',
        f'<line x1="{left}" y1="{top+row_h*len(attacks)+40}" x2="{width-40}" y2="{top+row_h*len(attacks)+40}" stroke="#333"/>',
    ]
    for yi, attack in enumerate(attacks):
        y = top + yi * row_h
        lines.append(f'<text x="{left-12}" y="{y+18}" text-anchor="end" font-family="sans-serif" font-size="15">{attack}</text>')
        for xi, method in enumerate(methods):
            matches = [r for r in aggregate if r["method"] == method and r["attack"] == attack]
            if not matches:
                continue
            val = delta_mean(matches[0])
            h = (val / max_abs) * (row_h - 30)
            x = left + 30 + xi * 120
            y0 = y + 35
            y1 = y0 - h if val >= 0 else y0
            hh = abs(h)
            color = "#2b6cb0" if val >= 0 else "#c53030"
            lines.append(
                f'<rect x="{x}" y="{y1}" width="{bar_w}" height="{hh}" fill="{color}" opacity="0.85"/>'
            )
            lines.append(
                f'<text x="{x+bar_w/2}" y="{y1-6 if val>=0 else y1+hh+16}" text-anchor="middle" '
                f'font-family="sans-serif" font-size="11">{val:+.3f}</text>'
            )
    lines.append(f'<text x="{left}" y="{height-24}" font-family="sans-serif" font-size="14">Negative = better than centralized; bars are mean delta across seeds.</text>')
    lines.append("</svg>")
    path.write_text("\n".join(lines), encoding="utf-8")


def _resolve_counts(args: argparse.Namespace) -> tuple[int, int]:
    """Resolve Byzantine/Sybil counts from the primary and legacy flags.

    Primary flags (``--byzantine-f``/``--sybil-identities``) win; legacy flags
    (``--byzantine-clients``/``--sybil-clients``) default to None and resolve
    to 1/0.  Passing both with different values is an error.
    """
    bf, bc = args.byzantine_f, args.byzantine_clients
    if bf is not None and bc is not None and bf != bc:
        raise ValueError(
            "--byzantine-f and --byzantine-clients conflict; use one flag "
            f"(got f={bf}, clients={bc})"
        )
    resolved_bf = bf if bf is not None else (bc if bc is not None else 1)
    ss, sc = args.sybil_identities, args.sybil_clients
    if ss is not None and sc is not None and ss != sc:
        raise ValueError(
            "--sybil-identities and --sybil-clients conflict; use one flag "
            f"(got s={ss}, clients={sc})"
        )
    resolved_s = ss if ss is not None else (sc if sc is not None else 0)
    if resolved_bf < 0:
        raise ValueError(f"--byzantine-f must be >= 0 (got {resolved_bf})")
    if resolved_s < 0:
        raise ValueError(f"--sybil-identities must be >= 0 (got {resolved_s})")
    return resolved_bf, resolved_s


def main() -> int:
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("--seeds", type=int, nargs="+", default=DEFAULT_SEEDS)
    p.add_argument("--methods", default=",".join(METHODS))
    p.add_argument("--attacks", default=",".join(ATTACKS))
    p.add_argument("--alpha", type=float, default=1.0)
    p.add_argument("--rounds", type=int, default=10)
    p.add_argument("--clients", type=int, default=3)
    p.add_argument("--central-epochs", type=int, default=6)
    p.add_argument("--local-epochs", type=int, default=1)
    p.add_argument("--batch-size", type=int, default=32)
    p.add_argument("--lr", type=float, default=1e-3)
    p.add_argument("--scaffold-corr-scale", type=float, default=0.003)
    p.add_argument("--weight-decay", type=float, default=0.01)
    p.add_argument("--seq-len", type=int, default=128)
    p.add_argument("--d-model", type=int, default=224)
    p.add_argument("--n-layers", type=int, default=5)
    p.add_argument("--n-heads", type=int, default=4)
    p.add_argument("--ffn-dim", type=int, default=768)
    p.add_argument("--dropout", type=float, default=0.0)
    p.add_argument("--val-fraction", type=float, default=0.1)
    p.add_argument("--data-limit", type=int, default=None,
                   help="Limit the number of training windows (smoke/CI only).")
    p.add_argument("--label-flip-frac", type=float, default=0.2)
    p.add_argument("--scale", type=float, default=5.0)
    p.add_argument("--byzantine-f", type=int, default=None,
                   help="Number of Byzantine nominal clients (0 <= f < n). "
                        "Primary flag; overrides --byzantine-clients.")
    p.add_argument("--byzantine-clients", type=int, default=None,
                   help="Legacy alias for --byzantine-f (default 1).")
    p.add_argument("--bft-protection", action="store_true", default=True)
    p.add_argument("--no-bft-protection", dest="bft_protection", action="store_false")
    p.add_argument("--no-bft-attacks", action="store_true",
                   help="Allow vulnerable FedAvg/FedProx/SCAFFOLD/FedNova attack rows; Multi-Krum remains robust.")
    p.add_argument("--secure-agg", action="store_true",
                   help="Deprecated alias for --secagg-mode=toy (pairwise masks; no secure robust aggregation).")
    p.add_argument("--secagg-mode", choices=["none", "toy", "native_secagg"], default="none",
                   help="Secure aggregation mode. 'none' (default) preserves the 63-run baseline; "
                        "'toy' is the pairwise-mask baseline; 'native_secagg' is the single-process "
                        "protocol skeleton (FedAvg only, abort-and-retry dropout, no malicious-client defense).")
    p.add_argument("--secagg-dropout-rate", type=float, default=0.0,
                   help="Per-client per-attempt mid-round dropout rate for native_secagg (0 disables).")
    p.add_argument("--secagg-max-attempts", type=int, default=5,
                   help="Abort-and-retry budget for native_secagg rounds.")
    p.add_argument("--dp-mode", choices=["none", "update-noise", "dp-sgd"], default=None,
                           help="DP mode. If omitted: update-noise when legacy "
                                "--dp-sigma/--dp-clip/--dp-epsilon is set, otherwise none. "
                                "none (explicit) preserves the 63-run baseline; "
                                "update-noise is the legacy non-accounting Gaussian update "
                                "noise; dp-sgd is per-example clipping + Gaussian noise on "
                                "the clipped sum with a sampling-aware RDP accountant "
                                "(FedAvg only, attack=none, dropout=0).")
    p.add_argument("--dp-noise-multiplier", type=float, default=None,
                   help="DP-SGD sigma (noise std / clip norm); for update-noise, "
                        "the legacy update-noise std. If omitted, --dp-sigma is used.")
    p.add_argument("--dp-sigma", type=float, default=0.0,
                   help="Deprecated alias for --dp-noise-multiplier "
                        "(legacy update-noise std).")
    p.add_argument("--dp-clip", type=float, default=0.0,
                   help="Clip norm C. update-noise: per-client update L2 clip "
                        "(legacy). dp-sgd: per-example gradient L2 clip (required).")
    p.add_argument("--dp-epsilon", type=float, default=0.0,
                   help="Target epsilon. dp-sgd: solve sigma from the sampling-aware "
                        "accountant (or validate a supplied sigma). update-noise: "
                        "legacy sigma heuristic (requires --dp-clip > 0).")
    p.add_argument("--dp-delta", type=float, default=1e-5,
                   help="DP delta for dp-sgd accounting / the legacy sigma heuristic.")
    p.add_argument("--dp-batch-size", type=int, default=None,
                   help="dp-sgd local minibatch size; defaults to --batch-size.")
    p.add_argument("--dp-sample-rate", type=float, default=None,
                   help="Optional dp-sgd Poisson sampling-rate override q in (0,1]. "
                        "If set, overrides --dp-batch-size; steps_per_epoch=ceil(1/q).")
    p.add_argument("--dp-grad-chunk-size", type=int, default=8,
                   help="dp-sgd per-example gradient chunk size.")
    p.add_argument("--dp-max-order", type=int, default=256,
                   help="dp-sgd accountant max integer RDP order (default 256).")
    p.add_argument("--adaptive-attack", action="store_true",
                   help="Client 0 alternates label-flip/scale each round; BFT mode still depends on --no-bft-attacks.")
    p.add_argument("--sybil-identities", type=int, default=None,
                   help="Extra cloned client IDs (Sybil identities) appended after the nominal clients; "
                        "they are Byzantine/colluding and are NOT honest clients. Primary flag; "
                        "overrides --sybil-clients.")
    p.add_argument("--sybil-clients", type=int, default=None,
                   help="Legacy alias for --sybil-identities (default 0).")
    p.add_argument("--aggregator", choices=supported_aggregators(), default=None,
                   help="Robust aggregator: fedavg, multi-krum, coordinate-median, or trimmed-mean. "
                        "Omit to preserve the 63-run effective-aggregation rule.")
    p.add_argument("--wan-latency-ms", type=float, default=0.0,
                   help="Simulated per-round WAN latency.")
    p.add_argument("--wan-bandwidth-mbps", type=float, default=0.0,
                   help="Simulated WAN bandwidth; 0 disables bandwidth delay.")
    p.add_argument("--wan-loss", type=float, default=0.0,
                   help="Per-client round drop probability (0 disables).")
    p.add_argument("--device", choices=["auto", "cpu", "cuda"], default="auto")
    p.add_argument("--threads", type=int, default=2)
    p.add_argument("--parallel", type=int, default=1)
    p.add_argument("--outdir", type=Path, default=Path(__file__).resolve().parent / "results_63")
    p.add_argument("--dry-run", action="store_true",
                   help="Build the config grid and exit without running (print counts/config).")
    p.add_argument("--print-configs", action="store_true",
                   help="With --dry-run, print the full config JSON to stdout.")
    args = p.parse_args()
    if args.dp_mode is None:
        if (args.dp_noise_multiplier is not None or args.dp_sigma > 0
                or args.dp_clip > 0 or args.dp_epsilon > 0):
            args.dp_mode = "update-noise"
        else:
            args.dp_mode = "none"
    try:
        args.byzantine_f, args.sybil_identities = _resolve_counts(args)
    except ValueError as exc:
        print(f"[fed-eval] config error: {exc}", file=sys.stderr)
        return 1
    methods = [m.strip() for m in args.methods.split(",") if m.strip()]
    attacks = [a.strip() for a in args.attacks.split(",") if a.strip()]
    configs: list[dict[str, Any]] = []
    for seed in args.seeds:
        for method in methods:
            for attack in attacks:
                configs.append({
                    "seed": seed,
                    "method": method,
                    "attack": attack,
                    "alpha": args.alpha,
                    "rounds": args.rounds,
                    "clients": args.clients,
                    "central_epochs": args.central_epochs,
                    "local_epochs": args.local_epochs,
                    "batch_size": args.batch_size,
                    "lr": args.lr,
                    "scaffold_corr_scale": args.scaffold_corr_scale,
                    "secure_agg": bool(args.secure_agg),
                    "secagg_mode": args.secagg_mode,
                    "secagg_dropout_rate": float(args.secagg_dropout_rate),
                    "secagg_max_attempts": int(args.secagg_max_attempts),
                    "dp_mode": args.dp_mode,
                                        "dp_noise_multiplier": float(
                                            args.dp_noise_multiplier
                                            if args.dp_noise_multiplier is not None
                                            else args.dp_sigma
                                        ),
                                        "dp_sigma": float(
                                            args.dp_noise_multiplier
                                            if args.dp_noise_multiplier is not None
                                            else args.dp_sigma
                                        ),
                                        "adaptive_attack": bool(args.adaptive_attack),
                                                            "dp_clip": float(args.dp_clip),
                                        "dp_epsilon": float(args.dp_epsilon),
                                        "dp_delta": float(args.dp_delta),
                                        "dp_batch_size": None if args.dp_batch_size is None else int(args.dp_batch_size),
                                        "dp_sample_rate": None if args.dp_sample_rate is None else float(args.dp_sample_rate),
                                        "dp_grad_chunk_size": int(args.dp_grad_chunk_size),
                                        "dp_max_order": int(args.dp_max_order),
                    "wan_latency_ms": float(args.wan_latency_ms),
                    "wan_bandwidth_mbps": float(args.wan_bandwidth_mbps),
                    "wan_loss": float(args.wan_loss),
                    "weight_decay": args.weight_decay,
                    "seq_len": args.seq_len,
                    "d_model": args.d_model,
                    "n_layers": args.n_layers,
                    "n_heads": args.n_heads,
                    "ffn_dim": args.ffn_dim,
                    "dropout": args.dropout,
                    "val_fraction": args.val_fraction,
                    "data_limit": args.data_limit,
                    "label_flip_frac": args.label_flip_frac,
                    "scale": args.scale,
                    "byzantine_f": args.byzantine_f,
                    "sybil_identities": args.sybil_identities,
                    "byzantine_clients": args.byzantine_f,
                    "sybil_clients": args.sybil_identities,
                    "aggregator": args.aggregator,
                    "bft_protection": ((args.bft_protection and not (args.no_bft_attacks and attack != "none"))
                                      or method == "multi-krum"),
                    "device": args.device,
                    "threads": args.threads,
                })

    if args.secure_agg and args.secagg_mode == "none":
        args.secagg_mode = "toy"

    if args.dry_run:
        if args.print_configs:
            print(json.dumps(configs, indent=2))
        else:
            print(f"[fed-eval] dry-run: {len(configs)} configs -> {args.outdir}")
            print("first:", json.dumps(configs[0], sort_keys=True))
            print("last: ", json.dumps(configs[-1], sort_keys=True))
        return 0

    args.outdir.mkdir(parents=True, exist_ok=True)
    print(f"[fed-eval] {len(configs)} configs -> {args.outdir}", flush=True)
    started = time.time()
    results: list[dict[str, Any]] = []
    with ThreadPoolExecutor(max_workers=max(1, args.parallel)) as pool:
        futures = {pool.submit(fed_eval.run_config, cfg): cfg for cfg in configs}
        for i, future in enumerate(as_completed(futures), 1):
            cfg = futures[future]
            try:
                result = future.result()
            except Exception as exc:
                result = {"config": cfg, "error": repr(exc)}
            results.append(result)
            safe = f"{cfg['method']}__{cfg['attack']}__{cfg['seed']}".replace(":", "_")
            if str(cfg.get("dp_mode", "none")) != "none":
                safe += f"__{cfg['dp_mode']}"
            (args.outdir / f"{safe}.json").write_text(
                json.dumps(result, indent=2) + "\n", encoding="utf-8"
            )
            print(f"[{i}/{len(configs)}] {cfg['method']} {cfg['attack']} seed={cfg['seed']} "
                  f"done={time.time()-started:.1f}s", flush=True)

    ok = [r for r in results if "error" not in r]
    failed = [r for r in results if "error" in r]
    include_dp_mode = any(str(r["config"]["dp_mode"]) != "none" for r in ok)
    groups: dict[tuple[str, ...], list[dict[str, Any]]] = {}
    for r in ok:
        dp_mode = str(r["config"]["dp_mode"])
        key = ((str(r["config"]["method"]), str(r["config"]["attack"]), dp_mode)
               if include_dp_mode else (str(r["config"]["method"]), str(r["config"]["attack"])))
        groups.setdefault(key, []).append(r)
    aggregate = []
    for key, rows in sorted(groups.items()):
        method, attack = key[0], key[1]
        eps_values = [
            float(r["dp"]["epsilon"]) for r in rows
            if r["dp"].get("epsilon") is not None
        ]
        sigma_values = [
            float(r["dp"]["sigma"]) for r in rows
            if r["dp"].get("sigma") is not None
        ]
        aggregate.append({
            "method": method,
            "attack": attack,
            **({"dp_mode": key[2]} if include_dp_mode else {}),
            "effective_aggregations": sorted({str(r["config"]["effective_aggregation"]) for r in rows}),
            "n_seeds": len(rows),
            "centralized": stats([float(r["centralized"]["val"]["nats_per_token"]) for r in rows]),
            "fedavg": stats([float(r["fedavg"]["val"]["nats_per_token"]) for r in rows]),
            "delta": stats([float(r["delta"]) for r in rows]),
            "wall_seconds": stats([float(r["fedavg"]["wall_seconds"]) for r in rows]),
            "communication_mb": stats([float(r["fedavg"]["communication_mb"]) for r in rows]),
            "client_drift_mean": stats([float(r["fedavg"]["client_drift_mean"]) for r in rows]),
            **({"dp_epsilon": (sum(eps_values) / len(eps_values)) if eps_values else None,
                "dp_sigma": (sum(sigma_values) / len(sigma_values)) if sigma_values else None}
               if include_dp_mode else {}),
        })
    payload = {
        "schema": "fedavg-eval/1",
        "provenance": fed_eval._provenance({
            "seed": args.seeds[0] if args.seeds else 0,
            "threads": args.threads,
            "device": args.device,
        }),
        "is_product_claim": False,
        "is_federated_deployment": False,
        "limits": [
            "Toy single-process simulation; not a product FL/WAN deployment.",
            "Same-process clients; no network/transport/security/privacy.",
            "No secure aggregation, differential privacy, or BFT proof.",
            "SCAFFOLD is a control-variate approximation; FedNova uses data-size weights.",
            "Multi-Krum is synchronous weight-space Krum with f=1; not a full BFT proof.",
            "With bft_protection on and a Byzantine attack, FedAvg/FedProx/SCAFFOLD/FedNova rows use Multi-Krum aggregation.",
            "--no-bft-attacks makes non-Multi-Krum attack rows vulnerable (FedAvg/FedNova/FedProx/SCAFFOLD aggregation); Multi-Krum stays robust.",
            "Secure aggregation: --secagg-mode=none (default) or toy is the toy pairwise-masked FedAvg baseline, not secure robust aggregation or a privacy proof; native_secagg is a single-process protocol skeleton with abort-and-retry dropout and no malicious-client defense.",
            "DP modes: none (default) is no DP; update-noise is non-accounting Gaussian update noise and not formal DP; dp-sgd is client-side per-example DP-SGD with an integer-order sampled-Gaussian RDP accountant, FedAvg-only, attack=none, dropout=0. The accountant covers the mechanism, not SecAgg quantization, dropout participation, or malicious clients.",
            "Adaptive attack alternates label-flip/scale for all Byzantine clients; Sybil duplicates client 0's shard on fake identities and includes them in the Byzantine set.",
            "dp-sgd epsilon/delta are computed from the actual mechanism/config (sigma, q, steps, delta) and reported per client/overall; update-noise epsilon is None by design.",
            "WAN is an in-process delay/loss simulation, not a real network; WAN loss drops clients before aggregation.",
            "Results are for the stated 2.78M model, 3 clients, alpha=1.0, 10 rounds, 3 seeds only.",
        ],
        "configs": results,
        "aggregate": aggregate,
        "failed": len(failed),
        "reproduce": "python experiments/fed_eval/run_fed_eval.py --seeds 42 43 44 "
                     "--methods fedavg,fedprox:0.01,fedprox:0.1,fedprox:1.0,scaffold,fednova,multi-krum "
                     "--attacks none,label-flip,scale --alpha 1.0 --rounds 10 --clients 3 "
                     "--central-epochs 6 --device cuda --outdir results_63",
    }
    (args.outdir / "results.json").write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    with (args.outdir / "summary.csv").open("w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh)
        header = ["method", "attack"]
        if include_dp_mode:
            header.extend(["dp_mode", "dp_epsilon_mean", "dp_sigma_mean"])
        header += [
            "effective_aggregations", "n_seeds",
            "central_mean", "fedavg_mean", "delta_mean", "delta_std",
            "wall_mean_s", "communication_mb_mean", "client_drift_mean",
        ]
        w.writerow(header)
        for r in aggregate:
            row = [r["method"], r["attack"]]
            if include_dp_mode:
                row.extend([
                    r.get("dp_mode", ""),
                    r.get("dp_epsilon", ""),
                    r.get("dp_sigma", ""),
                ])
            row += [
                ";".join(r["effective_aggregations"]), r["n_seeds"],
                r["centralized"].get("mean", ""), r["fedavg"].get("mean", ""),
                r["delta"].get("mean", ""), r["delta"].get("std", ""),
                r["wall_seconds"].get("mean", ""), r["communication_mb"].get("mean", ""),
                r["client_drift_mean"].get("mean", ""),
            ]
            w.writerow(row)
    if aggregate:
        svg_chart(aggregate, args.outdir / "summary_chart.svg")
    else:
        print("[fed-eval] no successful configs; skipped summary_chart.svg", flush=True)
    print(f"[fed-eval] wrote {args.outdir/'results.json'}, summary.csv; "
          f"ok={len(ok)} failed={len(failed)}", flush=True)
    return 0 if not failed else 2


if __name__ == "__main__":
    raise SystemExit(main())