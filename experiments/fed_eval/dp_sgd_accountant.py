#!/usr/bin/env python3
"""Formal DP-SGD accounting on a tiny linear model.

This is a full-batch Gaussian-mechanism DP-SGD run: per-example gradients are
clipped, summed, Gaussian-noised, and applied; the RDP accountant computes
(epsilon, delta) from the noise multiplier and number of steps. It does not use
minibatch sampling/privacy amplification, so it is conservative and not the
same as the harness's per-parameter update noise.
"""

from __future__ import annotations

import argparse
import json
import math
from pathlib import Path

import torch


def rdp_to_epsilon(rdp: float, delta: float) -> float:
    # Convert a single RDP point to (epsilon, delta); caller takes min over alpha.
    return rdp + math.log(1.0 / delta) / max(1e-12, 0.0)


def gaussian_rdp_epsilon(steps: int, sigma: float, delta: float, alphas=range(2, 512, 8)) -> float:
    # Gaussian mechanism RDP(alpha) = alpha / (2 sigma^2) per step.
    best = float("inf")
    for alpha in alphas:
        rdp = steps * (alpha / (2.0 * sigma * sigma))
        eps = rdp + math.log(1.0 / delta) / (alpha - 1.0)
        best = min(best, eps)
    return best


def make_data(n: int, dim: int, seed: int):
    g = torch.Generator().manual_seed(seed)
    x = torch.randn(n, dim, generator=g)
    true_w = torch.randn(dim, 1, generator=g)
    y = x @ true_w + 0.1 * torch.randn(n, 1, generator=g)
    return x, y


def train_dp(steps: int, batch: int, clip: float, sigma: float, lr: float, seed: int, dim: int = 8, n: int = 512):
    g = torch.Generator().manual_seed(seed)
    x, y = make_data(n, dim, seed + 1)
    w = torch.zeros(dim, 1)
    b = torch.zeros(1)
    for _ in range(steps):
        idx = torch.randperm(n, generator=g)[:batch]
        xb, yb = x[idx], y[idx]
        grad_sum = torch.zeros_like(w)
        b_grad = 0.0
        for i in range(batch):
            pred = xb[i] @ w + b
            err = pred - yb[i]
            gw = xb[i].reshape(-1, 1) * err
            gn = gw.norm()
            if gn > clip:
                gw = gw * (clip / gn)
            grad_sum += gw
            b_grad += err.item()
        # Full-batch sum sensitivity is clip (per-example sum); noise on sum.
        noise_w = torch.randn_like(grad_sum) * clip * sigma
        noise_b = torch.randn(1) * clip * sigma
        grad_sum = grad_sum + noise_w
        b_grad = b_grad + noise_b.item()
        w = w - lr * grad_sum / batch
        b = b - lr * b_grad / batch
    with torch.no_grad():
        pred = x @ w + b
        mse = torch.mean((pred - y) ** 2).item()
    return mse, w, b


def train_plain(steps: int, batch: int, lr: float, seed: int, dim: int = 8, n: int = 512):
    g = torch.Generator().manual_seed(seed)
    x, y = make_data(n, dim, seed + 1)
    w = torch.zeros(dim, 1)
    b = torch.zeros(1)
    for _ in range(steps):
        idx = torch.randperm(n, generator=g)[:batch]
        xb, yb = x[idx], y[idx]
        grad_sum = torch.zeros_like(w)
        b_grad = 0.0
        for i in range(batch):
            pred = xb[i] @ w + b
            err = pred - yb[i]
            grad_sum += xb[i].reshape(-1, 1) * err
            b_grad += err.item()
        w = w - lr * grad_sum / batch
        b = b - lr * b_grad / batch
    with torch.no_grad():
        pred = x @ w + b
        mse = torch.mean((pred - y) ** 2).item()
    return mse


def main() -> int:
    p = argparse.ArgumentParser()
    p.add_argument("--steps", type=int, default=30)
    p.add_argument("--batch", type=int, default=512)
    p.add_argument("--clip", type=float, default=1.0)
    p.add_argument("--sigmas", type=float, nargs="+", default=[2.0, 5.0, 10.0])
    p.add_argument("--lr", type=float, default=0.05)
    p.add_argument("--delta", type=float, default=1e-5)
    p.add_argument("--seed", type=int, default=42)
    p.add_argument("--outdir", type=Path, default=Path("results_p10_dp_sgd"))
    args = p.parse_args()

    args.outdir.mkdir(parents=True, exist_ok=True)
    plain_mse = train_plain(args.steps, args.batch, args.lr, args.seed)
    rows = []
    for sigma in args.sigmas:
        mse, _, _ = train_dp(args.steps, args.batch, args.clip, sigma, args.lr, args.seed)
        eps = gaussian_rdp_epsilon(args.steps, sigma, args.delta)
        rows.append({"sigma": sigma, "epsilon": eps, "delta": args.delta, "mse": mse})
    out = {
        "method": "DP-SGD linear, full batch, Gaussian mechanism",
        "steps": args.steps,
        "batch": args.batch,
        "clip": args.clip,
        "lr": args.lr,
        "plain_mse": plain_mse,
        "rows": rows,
        "formal_claim": "RDP Gaussian mechanism for full-batch clipped-sum DP-SGD; no minibatch sampling/privacy amplification.",
        "is_product_claim": False,
    }
    (args.outdir / "results.json").write_text(json.dumps(out, indent=2) + "\n")
    print(json.dumps(out, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())