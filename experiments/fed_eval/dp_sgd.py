#!/usr/bin/env python3
"""Client-side DP-SGD for the fed_eval toy harness.

This module implements the mechanism actually used by ``--dp-mode=dp-sgd``:

* per-example gradients are computed with ``torch.func`` (vmap over examples),
* each per-example gradient is clipped to L2 norm ``C``,
* the clipped per-example gradients are summed,
* Gaussian noise with std ``sigma * C`` is added to the sum,
* the noisy sum is handed to the optimizer (divided by the sampled batch size).

The accountant in :mod:`dp_accountant` is applied to that exact mechanism: a
Poisson-sampled batch with probability ``q`` and ``steps`` Gaussian mechanisms.
The per-client shard size determines ``q = batch_size / N`` (or an explicit
``--dp-sample-rate`` override), and the number of steps is
``local_epochs * rounds * steps_per_epoch``.

Scope and limits
----------------
* This is a toy single-process simulation, not a product FL deployment.
* DP-SGD is implemented for FedAvg aggregation only. FedProx/SCAFFOLD/FedNova
  proximal/control terms and Multi-Krum robust aggregation are rejected because
  their per-round objectives or selection rules are not the clipped-sum
  mechanism being accounted for.
* Attacks are rejected in ``dp-sgd`` mode: a Byzantine update applied after the
  client's noise is outside the accounted mechanism. The DP guarantee covers
  honest clients' data under the stated mechanism, not Byzantine robustness.
* Dropout is rejected because ``torch.func`` per-example gradients assume a
  deterministic forward pass (dropout would add unaccounted randomness). Set
  ``--dropout 0`` for ``dp-sgd``.
* The DP guarantee is conditional on the implementation actually clipping every
  example, adding noise to the sum (not to a post-hoc clipped update), using
  Poisson sampling with the reported ``q``, and composing the reported number
  of steps. It is not a claim about the toy mask path, native SecAgg's
  quantization, or a production deployment.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any, Iterable, Sequence

import torch
from torch.func import functional_call, grad, vmap

try:  # package import (experiments.fed_eval.dp_sgd)
    from .dp_accountant import account
except ImportError:  # direct script / sys.path insertion (experiments/fed_eval)
    from dp_accountant import account


_DP_SGD_SALT = 0xD3F00D


# ---------------------------------------------------------------------------
# Configuration / plan
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class ClientDPPlan:
    """Accounting/step plan for one client's shard."""

    client: int
    n_examples: int
    q: float
    steps_per_epoch: int
    steps: int
    expected_batch_size: float
    epsilon: float
    optimal_order: int

    def as_dict(self) -> dict[str, Any]:
        return {
            "client": self.client,
            "n_examples": self.n_examples,
            "q": self.q,
            "steps_per_epoch": self.steps_per_epoch,
            "steps": self.steps,
            "expected_batch_size": self.expected_batch_size,
            "epsilon": self.epsilon,
            "optimal_order": self.optimal_order,
        }


@dataclass(frozen=True)
class DPPlan:
    """Full DP-SGD plan for one run (all clients share sigma/clip/delta)."""

    mode: str
    sigma: float
    clip_norm: float
    delta: float
    batch_size: int | None
    sample_rate: float | None
    clients: list[ClientDPPlan]
    epsilon: float
    optimal_order: int
    accountant: str = "rdp-sampled-gaussian-integer-orders"
    sampling: str = "poisson-per-example"
    clipping: str = "per-example-L2"
    noise_target: str = "sum-of-clipped-per-example-gradients"
    epsilon_target: float | None = None
    sigma_source: str = "user"  # "user" or "solved-from-epsilon"

    def as_dict(self) -> dict[str, Any]:
        return {
            "mode": self.mode,
            "mechanism": "per-example-clipped-sum-plus-gaussian-noise",
            "per_example_clipping": True,
            "noise_added_to": self.noise_target,
            "accountant": self.accountant,
            "sampling": self.sampling,
            "sampling_assumption": (
                "Each local step draws every example independently with probability "
                "q (Poisson sampling); the accountant uses this q and the exact "
                "number of steps. Fixed-size/shuffled batches are not used in "
                "dp-sgd mode, so no without-replacement amplification claim is made."
            ),
            "clipping": self.clipping,
            "sigma": self.sigma,
            "clip_norm": self.clip_norm,
            "delta": self.delta,
            "batch_size": self.batch_size,
            "sample_rate_override": self.sample_rate,
            "epsilon_target": self.epsilon_target,
            "sigma_source": self.sigma_source,
            "epsilon": self.epsilon,
            "optimal_order": self.optimal_order,
            "clients": [c.as_dict() for c in self.clients],
        }


def _validate_positive(name: str, value: float) -> None:
    if value is None or not math.isfinite(float(value)) or float(value) <= 0.0:
        raise ValueError(f"{name} must be a finite positive number, got {value!r}")


def _resolve_sigma_and_steps(
    *,
    client_sizes: Sequence[int],
    sigma: float | None,
    clip_norm: float,
    delta: float,
    batch_size: int | None,
    sample_rate: float | None,
    local_epochs: int,
    rounds: int,
    epsilon_target: float | None,
    max_order: int,
) -> tuple[float, str, list[tuple[int, int, float, int, int]]]:
    """Return (sigma, sigma_source, per-client (id, n, q, steps_per_epoch, steps))."""
    if sample_rate is not None:
        q_global: float | None = float(sample_rate)
        batch_eff: int | None = None
    else:
        q_global = None
        batch_eff = int(batch_size)  # type: ignore[arg-type]

    spec: list[tuple[int, int, float, int, int]] = []
    for c, n in enumerate(client_sizes):
        n = int(n)
        if q_global is not None:
            q_c = q_global
            steps_per_epoch = max(1, math.ceil(1.0 / q_c)) if q_c < 1.0 else 1
        else:
            q_c = min(1.0, batch_eff / n)  # type: ignore[operator]
            steps_per_epoch = max(1, math.ceil(n / batch_eff))  # type: ignore[operator]
        steps = int(local_epochs) * int(rounds) * steps_per_epoch
        spec.append((c, n, q_c, steps_per_epoch, steps))

    orders = range(2, int(max_order) + 1)

    def worst_eps(sig: float) -> float:
        return max(
            account(sig, q_c, steps, float(delta), orders).epsilon
            for _, _, q_c, _, steps in spec
        )

    if sigma is None or float(sigma) <= 0.0:
        if epsilon_target is None or float(epsilon_target) <= 0.0:
            raise ValueError(
                "dp-sgd requires --dp-noise-multiplier > 0 or --dp-epsilon > 0"
            )
        lo, hi = 1e-12, 1e-3
        for _ in range(200):
            if worst_eps(hi) <= float(epsilon_target):
                break
            hi *= 4.0
        else:
            raise RuntimeError(
                "could not bracket a sigma meeting the target epsilon; "
                "the target may be too small for the configured q/steps"
            )
        if worst_eps(lo) <= float(epsilon_target):
            sigma_eff = lo
        else:
            for _ in range(200):
                mid = math.sqrt(lo * hi)
                if worst_eps(mid) <= float(epsilon_target):
                    hi = mid
                else:
                    lo = mid
                if hi / lo - 1.0 < 1e-12 or hi - lo <= 1e-14 * max(1.0, hi):
                    break
            sigma_eff = hi
        return sigma_eff, "solved-from-epsilon", spec

    sigma_eff = float(sigma)
    if epsilon_target is not None and float(epsilon_target) > 0.0:
        achieved = worst_eps(sigma_eff)
        if achieved > float(epsilon_target) + 1e-12:
            raise ValueError(
                "--dp-noise-multiplier does not meet --dp-epsilon: "
                f"achieved epsilon {achieved:.6g} > target {float(epsilon_target):.6g}. "
                "Increase the noise multiplier or relax the target."
            )
    return sigma_eff, "user", spec


def plan_dp_sgd(
    *,
    client_sizes: Sequence[int],
    sigma: float | None,
    clip_norm: float,
    delta: float,
    batch_size: int | None,
    sample_rate: float | None,
    local_epochs: int,
    rounds: int,
    epsilon_target: float | None = None,
    max_order: int = 256,
) -> DPPlan:
    """Build the per-client DP-SGD plan and the worst-case epsilon.

    Either ``batch_size`` or ``sample_rate`` must be provided.  With
    ``sample_rate``, every client uses that Poisson rate and
    ``steps_per_epoch = max(1, ceil(1/q))``; with ``batch_size``, each client
    uses ``q = min(1, batch_size / N)`` and ``steps_per_epoch =
    max(1, ceil(N / batch_size))``.  The accountant is run per client with that
    client's q and step count; the reported epsilon is the maximum over clients
    (the guarantee for any one client's data).
    """
    if not client_sizes:
        raise ValueError("at least one client shard is required")
    if any(int(n) <= 0 for n in client_sizes):
        raise ValueError(
            "dp-sgd requires every client shard to be non-empty; "
            f"got sizes {list(client_sizes)}"
        )
    _validate_positive("clip_norm", clip_norm)
    if not (0.0 < delta < 1.0):
        raise ValueError(f"delta must be in (0, 1), got {delta}")
    if local_epochs <= 0 or rounds <= 0:
        raise ValueError("dp-sgd requires local_epochs > 0 and rounds > 0")
    if batch_size is None and sample_rate is None:
        raise ValueError("provide --dp-batch-size or --dp-sample-rate for dp-sgd")
    if batch_size is not None and int(batch_size) <= 0:
        raise ValueError(f"--dp-batch-size must be positive, got {batch_size}")
    if sample_rate is not None and not (0.0 < float(sample_rate) <= 1.0):
        raise ValueError(f"--dp-sample-rate must be in (0, 1], got {sample_rate}")

    sigma_eff, sigma_source, spec = _resolve_sigma_and_steps(
        client_sizes=client_sizes,
        sigma=sigma,
        clip_norm=float(clip_norm),
        delta=float(delta),
        batch_size=batch_size,
        sample_rate=sample_rate,
        local_epochs=int(local_epochs),
        rounds=int(rounds),
        epsilon_target=None if epsilon_target is None else float(epsilon_target),
        max_order=int(max_order),
    )

    clients: list[ClientDPPlan] = []
    for c, n, q_c, steps_per_epoch, steps in spec:
        expected_batch = q_c * n if sample_rate is not None else float(batch_size)  # type: ignore[arg-type]
        res = account(sigma_eff, q_c, steps, float(delta), range(2, int(max_order) + 1))
        clients.append(
            ClientDPPlan(
                client=c,
                n_examples=n,
                q=q_c,
                steps_per_epoch=steps_per_epoch,
                steps=steps,
                expected_batch_size=expected_batch,
                epsilon=res.epsilon,
                optimal_order=res.optimal_order,
            )
        )
    worst = max(clients, key=lambda c: c.epsilon)
    return DPPlan(
        mode="dp-sgd",
        sigma=sigma_eff,
        clip_norm=float(clip_norm),
        delta=float(delta),
        batch_size=None if sample_rate is not None else int(batch_size),  # type: ignore[arg-type]
        sample_rate=None if sample_rate is None else float(sample_rate),
        clients=clients,
        epsilon=worst.epsilon,
        optimal_order=worst.optimal_order,
        epsilon_target=None if epsilon_target is None else float(epsilon_target),
        sigma_source=sigma_source,
    )


def validate_dp_sgd_config(
    *,
    method: str,
    effective_aggregation: str,
    attack: str,
    bft_requested: bool,
    dropout: float,
    client_sizes: Sequence[int],
    sigma: float | None,
    clip_norm: float,
    delta: float,
    batch_size: int | None,
    sample_rate: float | None,
    epsilon_target: float | None,
    local_epochs: int,
    rounds: int,
    max_order: int = 256,
) -> DPPlan:
    """Validate a dp-sgd configuration and build the plan.

    Raises ValueError with a specific message for unsupported combinations.  The
    checks are intentional failure modes, not warnings: a silent fallback to
    non-DP or update-noise would mislabel the mechanism.
    """
    if method != "fedavg" or effective_aggregation != "fedavg":
        raise ValueError(
            "--dp-mode=dp-sgd supports FedAvg aggregation only; "
            f"got method={method!r}, effective_aggregation={effective_aggregation!r}. "
            "FedProx/SCAFFOLD/FedNova proximal/control terms and Multi-Krum "
            "selection are not the accounted clipped-sum mechanism."
        )
    if attack != "none":
        raise ValueError(
            "--dp-mode=dp-sgd requires --attack=none; Byzantine updates applied "
            f"after client noise (attack={attack!r}) are outside the accounted mechanism."
        )
    if bft_requested:
        raise ValueError(
            "--dp-mode=dp-sgd requires no BFT protection; Multi-Krum/robust "
            "selection is not the accounted mechanism."
        )
    if dropout != 0.0:
        raise ValueError(
            "--dp-mode=dp-sgd requires --dropout=0 (per-example gradients assume "
            "a deterministic forward pass; dropout would add unaccounted randomness)."
        )
    if int(rounds) <= 0 or int(local_epochs) <= 0:
        raise ValueError("dp-sgd requires rounds > 0 and local_epochs > 0")
    if any(int(n) <= 0 for n in client_sizes):
        raise ValueError(
            "dp-sgd requires every client shard to be non-empty; "
            f"got sizes {list(client_sizes)}"
        )
    if clip_norm is None or not math.isfinite(float(clip_norm)) or float(clip_norm) <= 0:
        raise ValueError(f"--dp-clip must be a finite positive number, got {clip_norm!r}")
    if not (0.0 < float(delta) < 1.0):
        raise ValueError(f"--dp-delta must be in (0, 1), got {delta!r}")
    if batch_size is None and sample_rate is None:
        raise ValueError("provide --dp-batch-size or --dp-sample-rate for dp-sgd")
    if batch_size is not None and int(batch_size) <= 0:
        raise ValueError(f"--dp-batch-size must be positive, got {batch_size}")
    if sample_rate is not None and not (0.0 < float(sample_rate) <= 1.0):
        raise ValueError(f"--dp-sample-rate must be in (0, 1], got {sample_rate}")
    if (sigma is None or float(sigma) <= 0.0) and (
        epsilon_target is None or float(epsilon_target) <= 0.0
    ):
        raise ValueError(
            "dp-sgd requires --dp-noise-multiplier > 0 or --dp-epsilon > 0"
        )
    return plan_dp_sgd(
        client_sizes=client_sizes,
        sigma=sigma,
        clip_norm=float(clip_norm),
        delta=float(delta),
        batch_size=batch_size,
        sample_rate=sample_rate,
        local_epochs=int(local_epochs),
        rounds=int(rounds),
        epsilon_target=None if epsilon_target is None else float(epsilon_target),
        max_order=int(max_order),
    )


# ---------------------------------------------------------------------------
# Per-example gradients / mechanism step
# ---------------------------------------------------------------------------


def _stable_seed(*parts: int) -> int:
    """Deterministic 63-bit seed from integer parts (no Python hash randomness)."""
    x = 0x9E3779B97F4A7C15
    mask = (1 << 64) - 1
    for p in parts:
        x = (x ^ (int(p) + 0x9E3779B97F4A7C15 + (x << 6) + (x >> 2))) & mask
        x = ((x ^ (x >> 30)) * 0xBF58476D1CE4E5B9) & mask
        x = ((x ^ (x >> 27)) * 0x94D049BB133111EB) & mask
        x = x ^ (x >> 31)
    return int(x % (2**63 - 1))


def poisson_indices(n: int, q: float, generator: torch.Generator) -> torch.Tensor:
    """Return a Poisson-sampled subset of ``range(n)`` (each index prob q)."""
    if n <= 0:
        return torch.empty(0, dtype=torch.long)
    if q >= 1.0:
        return torch.arange(n)
    if q <= 0.0:
        return torch.empty(0, dtype=torch.long)
    mask = torch.rand(n, generator=generator) < q
    return torch.nonzero(mask, as_tuple=False).squeeze(1).long()


def per_example_grad_sum(
    model: torch.nn.Module,
    x: torch.Tensor,
    y: torch.Tensor,
    clip_norm: float,
    *,
    chunk_size: int = 8,
) -> tuple[dict[str, torch.Tensor], torch.Tensor]:
    """Sum of per-example gradients, each clipped to L2 norm ``clip_norm``.

    Uses ``torch.func`` vmap over the example dimension.  Returns the clipped
    sum and the per-example gradient norms (before clipping) in example order.
    The function is deterministic and does not modify ``model`` parameters.
    """
    if x.ndim != 2 or y.ndim != 2 or x.shape[0] != y.shape[0]:
        raise ValueError(f"expected matching 2D batches, got x={tuple(x.shape)} y={tuple(y.shape)}")
    if x.shape[0] == 0:
        raise ValueError("per_example_grad_sum received an empty batch")
    if not math.isfinite(float(clip_norm)) or float(clip_norm) <= 0:
        raise ValueError(f"clip_norm must be positive, got {clip_norm!r}")
    chunk_size = int(chunk_size)
    if chunk_size <= 0:
        raise ValueError(f"chunk_size must be positive, got {chunk_size}")

    params = dict(model.named_parameters())
    buffers = dict(model.named_buffers())

    def loss_one(p, b, idx, tgt):
        _, loss = functional_call(model, (p, b), (idx.unsqueeze(0), tgt.unsqueeze(0)))
        return loss.squeeze()

    total: dict[str, torch.Tensor] = {k: torch.zeros_like(v) for k, v in params.items()}
    norm_chunks: list[torch.Tensor] = []
    for start in range(0, x.shape[0], chunk_size):
        xc = x[start : start + chunk_size]
        yc = y[start : start + chunk_size]
        grads = vmap(
            grad(loss_one, argnums=0),
            in_dims=(None, None, 0, 0),
            chunk_size=min(chunk_size, xc.shape[0]),
        )(params, buffers, xc, yc)
        for k, g in grads.items():
            flat = g.reshape(g.shape[0], -1)
            norms = flat.norm(dim=1)
            scale = torch.clamp(float(clip_norm) / (norms + 1e-12), max=1.0)
            total[k] = total[k] + (flat * scale.unsqueeze(1)).sum(dim=0).reshape_as(params[k])
        norm_chunks.append(norms)
    all_norms = torch.cat(norm_chunks) if norm_chunks else torch.empty(0)
    return total, all_norms


def _noise_like(
    ref: dict[str, torch.Tensor],
    sigma: float,
    clip_norm: float,
    generator: torch.Generator,
    device: torch.device,
) -> dict[str, torch.Tensor]:
    std = float(sigma) * float(clip_norm)
    out: dict[str, torch.Tensor] = {}
    for k, v in ref.items():
        # Generate on CPU (a CPU generator is portable) and move to the param
        # device; the values are iid N(0, std^2) per element.
        n = torch.randn(v.shape, generator=generator, dtype=torch.float32)
        out[k] = n.to(device=device, dtype=v.dtype) * std
    return out


def dp_sgd_step(
    model: torch.nn.Module,
    optimizer: torch.optim.Optimizer,
    x: torch.Tensor,
    y: torch.Tensor,
    *,
    sigma: float,
    clip_norm: float,
    generator: torch.Generator,
    device: torch.device,
    chunk_size: int = 8,
) -> dict[str, float]:
    """One DP-SGD step: clip per example, sum, add noise to the sum, step.

    The noisy sum is divided by the sampled batch size before being assigned to
    ``.grad``.  The accountant's sigma is defined on the sum (noise std
    ``sigma * C``), not on the divided gradient.
    """
    clipped_sum, norms = per_example_grad_sum(
        model, x, y, clip_norm, chunk_size=chunk_size
    )
    noise = _noise_like(clipped_sum, sigma, clip_norm, generator, device)
    noisy = {k: clipped_sum[k] + noise[k] for k in clipped_sum}
    batch_size = int(x.shape[0])
    optimizer.zero_grad(set_to_none=True)
    for name, p in model.named_parameters():
        if name not in noisy:
            raise RuntimeError(f"missing noisy gradient for parameter {name!r}")
        p.grad = (noisy[name] / batch_size).detach()
    optimizer.step()
    clipped_norm = math.sqrt(
        sum(float(v.norm().item() ** 2) for v in clipped_sum.values())
    )
    noise_norm = math.sqrt(
        sum(float(noise[k].norm().item() ** 2) for k in noise)
    )
    return {
        "batch_size": float(batch_size),
        "clipped_sum_l2": clipped_norm,
        "noise_l2": noise_norm,
        "max_per_example_norm": float(norms.max().item()) if norms.numel() else 0.0,
        "n_clipped_examples": float((norms > float(clip_norm)).sum().item()),
    }


# ---------------------------------------------------------------------------
# Local training loop
# ---------------------------------------------------------------------------


def train_local_dp_sgd(
    model: torch.nn.Module,
    windows: torch.Tensor,
    optimizer: torch.optim.Optimizer,
    *,
    epochs: int,
    lr: float,
    device: torch.device,
    plan_client: ClientDPPlan,
    sigma: float,
    clip_norm: float,
    seed: int,
    round_id: int,
    client_id: int,
    chunk_size: int = 8,
) -> tuple[float, int]:
    """FedAvg local training with per-example clipping and sum noise.

    ``plan_client`` supplies the Poisson rate and steps-per-epoch for this
    client.  A fresh deterministic generator is used per local step, so the
    sampling/noise sequence depends only on (seed, round, client, epoch, step),
    not on how many empty steps were skipped.  ``lr`` is accepted for signature
    symmetry with the non-DP trainer; the optimizer already carries its lr.
    """
    n = int(len(windows))
    if n <= 0:
        return float("nan"), 0
    q = float(plan_client.q)
    if not (0.0 < q <= 1.0):
        raise ValueError(f"invalid client q={q!r}")
    steps_per_epoch = int(plan_client.steps_per_epoch)
    if steps_per_epoch <= 0:
        raise ValueError(f"invalid steps_per_epoch={steps_per_epoch!r}")
    model.train()
    last_loss = float("nan")
    optimizer_steps = 0
    for epoch in range(int(epochs)):
        for step in range(steps_per_epoch):
            g = torch.Generator(device="cpu")
            g.manual_seed(
                _stable_seed(seed, _DP_SGD_SALT, round_id, client_id, epoch, step)
            )
            idx = poisson_indices(n, q, g)
            if idx.numel() == 0:
                # Empty Poisson batch: skip the optimizer update.  The accountant
                # still counts this nominal step (conservative upper bound).
                continue
            x = windows[idx][:, :-1].to(device)
            y = windows[idx][:, 1:].to(device)
            _, loss = model(x, y)
            last_loss = float(loss.item())
            dp_sgd_step(
                model,
                optimizer,
                x,
                y,
                sigma=float(sigma),
                clip_norm=float(clip_norm),
                generator=g,
                device=device,
                chunk_size=int(chunk_size),
            )
            optimizer_steps += 1
    return last_loss, optimizer_steps