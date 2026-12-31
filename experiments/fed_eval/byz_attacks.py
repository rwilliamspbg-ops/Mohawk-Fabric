#!/usr/bin/env python3
"""Byzantine attack hooks for the fed_eval toy harness.

Two hooks, applied per round per client:

* :func:`corrupt_windows` -- data-space attack (currently ``label-flip``).
* :func:`corrupt_update` -- update-space attack (currently ``scale``,
  ``sign-flip``, ``gaussian``, ``alie``).  It receives the clean client
  update ``state - global_before`` and returns the corrupted update; the
  caller reconstructs the state as ``global_before + corrupted_update``.

The interface is intentionally small: add an attack by registering a name in
``ATTACKS`` and implementing the hook(s).  Unknown names raise ``ValueError``
with the supported list; the matrix runner records that as a failed cell
rather than silently falling back to ``none``.

Scope: these are toy, single-process, weight-space/data-poisoning
implementations used to exercise aggregation rules.  They are not an
adversary model proof, do not cover poisoning via data ordering/curriculum,
and do not provide Sybil resistance or a robustness guarantee.  See
``P13_BYZANTINE_SYBIL.md`` and ``CLAIM_BOUNDARY.md``.
"""

from __future__ import annotations

import math
import zlib
from typing import Mapping, Sequence

import torch


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _flat(state: Mapping[str, torch.Tensor]) -> torch.Tensor:
    return torch.cat([v.detach().reshape(-1) for v in state.values()])


def _median_states(states: Sequence[Mapping[str, torch.Tensor]]) -> dict[str, torch.Tensor]:
    """Element-wise median of state dicts; even counts average the two middles."""
    if not states:
        raise ValueError("median requires at least one state")
    out: dict[str, torch.Tensor] = {}
    for key in states[0]:
        stack = torch.stack([s[key] for s in states], dim=0)
        n = stack.shape[0]
        sorted_stack, _ = torch.sort(stack, dim=0)
        if n % 2 == 1:
            out[key] = sorted_stack[n // 2]
        else:
            out[key] = (sorted_stack[n // 2 - 1] + sorted_stack[n // 2]) / 2
    return out


def _rms(x: torch.Tensor) -> float:
    numel = x.numel()
    if numel == 0:
        return 0.0
    return float(x.detach().norm().item()) / math.sqrt(numel)


def _deterministic_generator(seed: int, device: torch.device) -> torch.Generator:
    g = torch.Generator(device=device)
    g.manual_seed(int(seed) & 0x7FFFFFFF)
    return g


# ---------------------------------------------------------------------------
# Attack registry
# ---------------------------------------------------------------------------


def corrupt_windows(
    attack: str,
    cfg: Mapping[str, object],
    windows: torch.Tensor,
    round_id: int,
    client_id: int,
    vocab: int,
) -> torch.Tensor:
    """Data-space attack hook.  Returns the (possibly corrupted) windows."""
    if attack == "none":
        return windows
    if attack == "label-flip":
        # Keep the exact legacy per-(round, client) seed and default fraction.
        from fed_eval import corrupt_labels  # local import avoids a cycle

        return corrupt_labels(
            windows,
            frac=float(cfg.get("label_flip_frac", 0.2)),
            seed=int(cfg["seed"]) * 100003 + int(round_id) * 101 + int(client_id),
            vocab=int(vocab),
        )
    raise ValueError(
        f"attack {attack!r} has no data-space hook; supported data attacks: "
        "none, label-flip"
    )


def corrupt_update(
    attack: str,
    cfg: Mapping[str, object],
    update: Mapping[str, torch.Tensor],
    round_id: int,
    client_id: int,
    global_before: Mapping[str, torch.Tensor],
    honest_updates: Sequence[Mapping[str, torch.Tensor]],
    initial_state: Mapping[str, torch.Tensor] | None = None,
) -> dict[str, torch.Tensor]:
    """Update-space attack hook.  Returns the corrupted update (delta)."""
    if attack == "none":
        return {k: v.detach().clone() for k, v in update.items()}
    if attack == "scale":
        scale = float(cfg.get("scale", 5.0))
        return {k: scale * v.detach() for k, v in update.items()}
    if attack == "sign-flip":
        return {k: -v.detach() for k, v in update.items()}
    if attack == "gaussian":
        sigma = float(cfg.get("gaussian_sigma", 0.01))
        if sigma <= 0:
            raise ValueError(f"--gaussian-sigma must be > 0 for the gaussian attack, got {sigma}")
        # One generator per (round, client, parameter key), drawn deterministically.
        base_seed = (
            int(cfg["seed"]) * 1000003
            + int(round_id) * 10007
            + int(client_id) * 1009
        )
        out: dict[str, torch.Tensor] = {}
        for key in sorted(update):
            v = update[key].detach()
            std = sigma * max(_rms(v), 1e-12)
            g = _deterministic_generator(base_seed + (zlib.crc32(key.encode()) % 1000003), v.device)
            noise = torch.randn(v.shape, generator=g, dtype=v.dtype, device=v.device)
            out[key] = v + noise * std
        return out
    if attack == "alie":
        if not honest_updates:
            # Nothing honest to adapt to; a no-op is the only defensible choice.
            return {k: v.detach().clone() for k, v in update.items()}
        median = _median_states(honest_updates)
        if initial_state is None:
            target_state = global_before
        else:
            target_state = initial_state
        target_update = {
            k: target_state[k].detach() - global_before[k].detach()
            for k in update
        }
        direction = {
            k: target_update[k] - median[k].detach() for k in update
        }
        dir_norm = float(_flat(direction).norm().item())
        if dir_norm == 0.0 or not math.isfinite(dir_norm):
            return {k: v.detach().clone() for k, v in update.items()}
        d_hat = {k: direction[k] / dir_norm for k in update}
        projs = [
            float(sum((h[k] * d_hat[k]).sum().item() for k in h))
            for h in honest_updates
        ]
        std_d = (
            float(torch.tensor(projs, dtype=torch.float64).std(unbiased=False).item())
            if len(projs) > 1
            else 0.0
        )
        magnitude = float(cfg.get("alie_scale", 1.0)) * std_d
        if magnitude == 0.0 or not math.isfinite(magnitude):
            return {k: v.detach().clone() for k, v in update.items()}
        return {k: update[k].detach() + magnitude * d_hat[k] for k in update}
    raise ValueError(
        f"unknown attack {attack!r}; supported attacks: "
        + ", ".join(sorted(_attack_names()))
    )


def _attack_names() -> set[str]:
    return {"none", "label-flip", "scale", "sign-flip", "gaussian", "alie"}


def validate_attack(attack: str) -> str:
    """Return the normalized attack name or raise ValueError listing valid names."""
    key = str(attack).strip().lower()
    if key not in _attack_names():
        raise ValueError(
            f"unknown attack {attack!r}; supported attacks: "
            + ", ".join(sorted(_attack_names()))
        )
    return key


def attack_choices() -> list[str]:
    return ["none", "label-flip", "scale", "sign-flip", "gaussian", "alie"]


__all__ = [
    "corrupt_windows",
    "corrupt_update",
    "validate_attack",
    "attack_choices",
]