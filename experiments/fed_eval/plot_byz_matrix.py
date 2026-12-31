#!/usr/bin/env python3
"""Plot the Phase 3 Byzantine/Sybil matrix summary (dependency-free SVG).

Reads ``summary.csv`` produced by ``run_byz_matrix.py`` and writes:

* ``byz_delta_by_aggregator.svg`` -- delta (nats/token vs centralized) by
  aggregator and attack, one panel per (n, f, Sybil) group.
* ``byz_honest_retention.svg`` -- honest-client aggregation retention by
  aggregator/attack, same panel layout.
* ``byz_robust_gain.svg`` -- robust-vs-FedAvg-no-BFT delta difference, same
  layout.  Negative = the robust aggregator has a lower delta (better).
* ``summary.md`` -- a readable table of every cell plus a reading guide.

Scope: toy single-process simulation.  These figures are not a BFT proof,
Sybil-resistance proof, production deployment, or real WAN/DP guarantee.
"""

from __future__ import annotations

import argparse
import csv
import math
from collections import defaultdict
from pathlib import Path
from typing import Any, Iterable, Sequence


AGG_ORDER = ["fedavg", "multi-krum", "coordinate-median", "trimmed-mean"]
ATTACK_ORDER = ["none", "label-flip", "scale", "sign-flip", "gaussian", "alie"]
ATTACK_SHORT = {
    "none": "none",
    "label-flip": "label",
    "scale": "scale",
    "sign-flip": "sign",
    "gaussian": "gauss",
    "alie": "alie",
}
AGG_COLORS = {
    "fedavg": "#4a5568",
    "multi-krum": "#2b6cb0",
    "coordinate-median": "#2f855a",
    "trimmed-mean": "#b7791f",
}
AGG_LABELS = {
    "fedavg": "FedAvg (no-BFT baseline)",
    "multi-krum": "Multi-Krum",
    "coordinate-median": "Coordinate Median",
    "trimmed-mean": "Trimmed Mean",
}


def _fnum(value: Any, digits: int = 4) -> float | None:
    if value is None:
        return None
    try:
        out = float(value)
    except (TypeError, ValueError):
        return None
    return out if math.isfinite(out) else None


def _read_summary(path: Path) -> list[dict[str, str]]:
    if not path.exists():
        raise FileNotFoundError(f"summary.csv not found: {path}")
    with path.open(newline="", encoding="utf-8") as fh:
        return list(csv.DictReader(fh))


def _group_key(row: dict[str, str]) -> tuple[int, int, int]:
    return (
        int(float(row["n_clients"])),
        int(float(row["byzantine_f"])),
        int(float(row["sybil_identities"])),
    )


def _index_rows(
    rows: Sequence[dict[str, str]],
) -> dict[tuple[tuple[int, int, int], str, str], dict[str, str]]:
    out: dict[tuple[tuple[int, int, int], str, str], dict[str, str]] = {}
    for row in rows:
        key = (_group_key(row), row["aggregator"], row["attack"])
        out[key] = row
    return out


def _groups(rows: Sequence[dict[str, str]]) -> list[tuple[int, int, int]]:
    return sorted({_group_key(row) for row in rows})


def _svg_escape(text: str) -> str:
    return (
        str(text)
        .replace("&", "&amp;")
        .replace("<", "&lt;")
        .replace(">", "&gt;")
        .replace('"', "&quot;")
    )


def _text(
    x: float,
    y: float,
    value: str,
    size: int = 11,
    anchor: str = "start",
    weight: str = "normal",
    fill: str = "#222",
) -> str:
    return (
        f'<text x="{x:.1f}" y="{y:.1f}" font-family="sans-serif" '
        f'font-size="{size}" text-anchor="{anchor}" font-weight="{weight}" '
        f'fill="{fill}">{_svg_escape(value)}</text>'
    )


def _rect(x: float, y: float, w: float, h: float, fill: str, opacity: float = 0.9) -> str:
    return (
        f'<rect x="{x:.1f}" y="{y:.1f}" width="{max(0.0, w):.1f}" '
        f'height="{max(0.0, h):.1f}" fill="{fill}" opacity="{opacity}"/>'
    )


def _panel(
    x0: float,
    y0: float,
    width: float,
    height: float,
    title: str,
    values: dict[tuple[str, str], float | None],
    *,
    kind: str,
    ymax: float,
    zero: bool,
) -> list[str]:
    """Draw one small multiples panel.

    ``kind`` is "delta" (grouped bars by aggregator, x=attack), "retention"
    (grouped bars, y 0..1), or "gain" (grouped bars, zero line).
    """
    left, right, top, bottom = 48.0, 10.0, 30.0, 46.0
    plot_w = width - left - right
    plot_h = height - top - bottom
    attacks = [a for a in ATTACK_ORDER if any(k[1] == a for k in values)]
    if not attacks:
        return [
            _text(x0 + 8, y0 + 20, title, size=12, weight="bold"),
            _text(x0 + 8, y0 + 42, "no data", size=11),
        ]
    n_agg = len(AGG_ORDER)
    slot = plot_w / len(attacks)
    bar_slot = slot / n_agg
    bar_w = max(2.0, bar_slot * 0.78)
    out = [
        _text(x0 + 6, y0 + 17, title, size=12, weight="bold"),
        _rect(x0 + left, y0 + top, plot_w, plot_h, "#ffffff", 1.0),
        # frame
        f'<rect x="{x0+left:.1f}" y="{y0+top:.1f}" width="{plot_w:.1f}" '
        f'height="{plot_h:.1f}" fill="none" stroke="#cbd5e0" stroke-width="1"/>',
    ]
    # horizontal grid + y labels
    for i in range(5):
        yv = ymax * i / 4.0
        y = y0 + top + plot_h - (yv / ymax) * plot_h
        out.append(f'<line x1="{x0+left:.1f}" y1="{y:.1f}" x2="{x0+left+plot_w:.1f}" y2="{y:.1f}" stroke="#e2e8f0" stroke-width="1"/>')
        out.append(_text(x0 + left - 5, y + 4, f"{yv:.2f}", size=8, anchor="end", fill="#4a5568"))
    if zero:
        y_zero = y0 + top + plot_h - (0.0 / ymax) * plot_h
        out.append(f'<line x1="{x0+left:.1f}" y1="{y_zero:.1f}" x2="{x0+left+plot_w:.1f}" y2="{y_zero:.1f}" stroke="#718096" stroke-width="1.2" stroke-dasharray="3,2"/>')
    # bars
    for xi, attack in enumerate(attacks):
        for yi, agg in enumerate(AGG_ORDER):
            val = _fnum(values.get((agg, attack)))
            if val is None:
                continue
            if kind == "retention":
                h = max(0.0, (val / ymax) * plot_h)
                y = y0 + top + plot_h - h
                fill = AGG_COLORS.get(agg, "#718096")
                out.append(_rect(x0 + left + xi * slot + yi * bar_slot + 1.0, y, bar_w, h, fill, 0.9))
            else:
                h = (val / ymax) * plot_h
                y = y0 + top + plot_h - h if val >= 0 else y0 + top + plot_h
                fill = AGG_COLORS.get(agg, "#718096")
                out.append(_rect(x0 + left + xi * slot + yi * bar_slot + 1.0, y, bar_w, h, fill, 0.9))
    # x labels
    for xi, attack in enumerate(attacks):
        cx = x0 + left + xi * slot + slot / 2.0
        out.append(_text(cx, y0 + top + plot_h + 15, ATTACK_SHORT.get(attack, attack), size=8, anchor="middle"))
    # y axis title (rotated)
    ylabel = {"delta": "delta", "retention": "honest retention", "gain": "robust − baseline"}[kind]
    yc = y0 + top + plot_h / 2.0
    out.append(
        f'<text x="{x0+10:.1f}" y="{yc:.1f}" font-family="sans-serif" '
        f'font-size="8" text-anchor="middle" fill="#4a5568" '
        f'transform="rotate(-90 {x0+10:.1f} {yc:.1f})">{_svg_escape(ylabel)}</text>'
    )
    return out


def _figure(
    path: Path,
    title: str,
    rows: Sequence[dict[str, str]],
    *,
    kind: str,
    ymax: float | None,
    zero: bool,
    ylabel: str,
) -> None:
    groups = _groups(rows)
    if ymax is None:
        vals = []
        for row in rows:
            if kind == "delta":
                val = _fnum(row.get("delta_mean"))
            elif kind == "gain":
                val = _fnum(row.get("robust_vs_baseline_mean"))
            else:
                val = None
            if val is not None:
                vals.append(abs(val))
        ymax = max(1.0, 1.15 * max(vals)) if vals else 1.0
    if not groups:
        path.write_text(
            f'<svg xmlns="http://www.w3.org/2000/svg" width="800" height="240">'
            f'<rect width="100%" height="100%" fill="white"/>'
            f'<text x="20" y="40" font-family="sans-serif" font-size="18">{_svg_escape(title)}</text>'
            f'<text x="20" y="70" font-family="sans-serif" font-size="13">No data rows.</text>'
            f"</svg>",
            encoding="utf-8",
        )
        return
    cols = min(3, len(groups))
    rows_n = math.ceil(len(groups) / cols)
    panel_w, panel_h = 380.0, 250.0
    width = 40 + cols * panel_w + 20
    height = 90 + rows_n * (panel_h + 20) + 60
    out = [
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{width:.0f}" height="{height:.0f}" '
        f'viewBox="0 0 {width:.0f} {height:.0f}">',
        '<rect width="100%" height="100%" fill="white"/>',
        _text(20, 32, title, size=18, weight="bold"),
        _text(20, 54, "Toy single-process simulation; not a BFT/Sybil proof or deployment claim.",
              size=11, fill="#4a5568"),
    ]
    # legend
    lx = 20
    ly = 74
    for agg in AGG_ORDER:
        out.append(_rect(lx, ly - 10, 12, 12, AGG_COLORS.get(agg, "#718096"), 0.9))
        out.append(_text(lx + 17, ly, AGG_LABELS.get(agg, agg), size=10))
        lx += 220
        if lx > 900:
            lx = 20
            ly += 18
    index = _index_rows(rows)
    for gi, group in enumerate(groups):
        r = gi // cols
        c = gi % cols
        x0 = 20 + c * panel_w
        y0 = 95 + r * (panel_h + 20)
        n, f, s = group
        title = f"n={n}  f={f}  Sybil={s}"
        values: dict[tuple[str, str], float | None] = {}
        for agg in AGG_ORDER:
            for attack in ATTACK_ORDER:
                row = index.get((group, agg, attack))
                if row is None:
                    continue
                if kind == "delta":
                    val = _fnum(row.get("delta_mean"))
                elif kind == "retention":
                    val = _fnum(row.get("honest_aggregation_retention_mean"))
                else:
                    val = _fnum(row.get("robust_vs_baseline_mean"))
                values[(agg, attack)] = val
        out.extend(
            _panel(
                x0, y0, panel_w, panel_h, title, values, kind=kind, ymax=ymax, zero=zero
            )
        )
    out.append(
        _text(20, height - 18,
              "Negative delta / robust gain = better than the centralized baseline; "
              "retention 1.0 = all active honest clients used. "
              "CM/TM use all active clients by construction; Krum reports selected clients.",
              size=10, fill="#4a5568"))
    out.append("</svg>")
    path.write_text("\n".join(out), encoding="utf-8")


def _markdown_table(rows: Sequence[dict[str, str]]) -> str:
    header = (
        "| n | f | Sybil | aggregator | attack | seeds | delta mean±std | "
        "honest retention | byz included | attack impact | baseline delta | robust−baseline | status |\n"
        "|---:|---:|---:|---|---|---|---:|---:|---:|---:|---:|---:|---:|---|"
    )
    lines = [header]
    for row in rows:
        def g(key: str, digits: int = 4) -> str:
            val = _fnum(row.get(key))
            return "" if val is None else f"{val:.{digits}f}"

        delta_std = _fnum(row.get("delta_std"))
        delta = g("delta_mean")
        delta_s = "" if delta == "" else f"{delta}±{delta_std if delta_std is not None else 0:.4f}"
        lines.append(
            "| {n} | {f} | {s} | {agg} | {atk} | {ns} | {delta} | {ret} | {bi} | {imp} | {base} | {rvb} | {status} |".format(
                n=row.get("n_clients", ""),
                f=row.get("byzantine_f", ""),
                s=row.get("sybil_identities", ""),
                agg=row.get("aggregator", ""),
                atk=row.get("attack", ""),
                ns=row.get("n_seeds", ""),
                delta=delta_s,
                ret=g("honest_aggregation_retention_mean"),
                bi=g("byz_included_mean", 2),
                imp=g("attack_impact_mean"),
                base=g("baseline_delta_mean"),
                rvb=g("robust_vs_baseline_mean"),
                status=row.get("status", ""),
            )
        )
    return "\n".join(lines) + "\n"


def main() -> int:
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("--summary", type=Path, default=Path(__file__).resolve().parent / "results_p3_byz" / "summary.csv")
    p.add_argument("--outdir", type=Path, default=None)
    p.add_argument("--title", default="Phase 3 Byzantine/Sybil matrix")
    args = p.parse_args()
    outdir = args.outdir or args.summary.parent
    outdir.mkdir(parents=True, exist_ok=True)
    rows = _read_summary(args.summary)
    if not rows:
        print(f"[plot] no rows in {args.summary}; writing empty figures", flush=True)
    _figure(
        outdir / "byz_delta_by_aggregator.svg",
        f"{args.title}: delta vs centralized by aggregator/attack",
        rows, kind="delta", ymax=1.0, zero=True, ylabel="delta",
    )
    _figure(
        outdir / "byz_honest_retention.svg",
        f"{args.title}: honest-client aggregation retention",
        rows, kind="retention", ymax=1.05, zero=False, ylabel="retention",
    )
    _figure(
        outdir / "byz_robust_gain.svg",
        f"{args.title}: robust aggregator minus FedAvg no-BFT baseline",
        rows, kind="gain", ymax=1.0, zero=True, ylabel="robust − baseline",
    )
    (outdir / "summary.md").write_text(
        "# Phase 3 Byzantine/Sybil matrix — summary\n\n"
        "_Toy single-process simulation; not a BFT proof, Sybil-resistance proof, "
        "production deployment, or real WAN/DP guarantee._\n\n"
        "## How to read\n\n"
        "- `delta` = federated val − centralized val (nats/token); lower is better "
        "(negative beats centralized).\n"
        "- `attack impact` = delta(attack) − delta(none) for the same "
        "aggregator/n/f/Sybil; positive = the attack hurt.\n"
        "- `baseline delta` = the `fedavg` aggregator row for the same n/f/Sybil/attack "
        "(the vulnerable/no-BFT baseline).\n"
        "- `robust − baseline` = delta(robust) − baseline delta; negative = the robust "
        "aggregator has a lower delta (better) than the no-BFT FedAvg baseline.\n"
        "- `honest retention` = honest clients used by the aggregator / honest clients "
        "active; 1.0 = all active honest clients used. Krum reports selected clients; "
        "CM/TM/FedAvg use all active clients by construction.\n"
        "- `byz included` = Byzantine/Sybil clients whose states enter the aggregator "
        "computation. Krum counts selected Byzantine (0 under successful exclusion); "
        "CM/TM/FedAvg count all active Byzantine (they are in the computation, but "
        "median/trimming reduces their influence). This is transparency, not a guarantee.\n"
        "- `status` = ok / partial / failed; failed cells are recorded, not silently dropped.\n\n"
        "## Cells\n\n"
        + _markdown_table(rows)
        + "\n## Reproduce\n\n"
        "```bash\n"
        "python experiments/fed_eval/run_byz_matrix.py --preset full "
        "--outdir experiments/fed_eval/results_p3_byz --parallel 12\n"
        "python experiments/fed_eval/plot_byz_matrix.py "
        "--summary experiments/fed_eval/results_p3_byz/summary.csv "
        "--outdir experiments/fed_eval/results_p3_byz\n"
        "```\n",
        encoding="utf-8",
    )
    print(f"[plot] wrote 3 SVGs + summary.md to {outdir} ({len(rows)} cell rows)", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())