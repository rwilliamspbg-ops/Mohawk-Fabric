#!/usr/bin/env python3
"""Standalone FedAvg variant evaluation for the Mohawk-Fabric experiment.

Toy single-process simulation. Not a product FL deployment, WAN claim, or
full-model training claim. All methods use the same data partition, model
initialization, seeds, and 6 centralized epochs; only the FedAvg variant,
attack, and (where enabled) aggregation change.
"""

from __future__ import annotations

import argparse
import copy
import functools
import json
import math
import platform
import random
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import torch

try:  # package import
    from .dp_sgd import train_local_dp_sgd, validate_dp_sgd_config
except ImportError:  # direct script / sys.path insertion
    from dp_sgd import train_local_dp_sgd, validate_dp_sgd_config

try:  # package import
    from .robust_aggregation import (
        Aggregator,
        AggregationResult,
        get_aggregator,
        supported_aggregators,
    )
    from .byz_attacks import corrupt_update, corrupt_windows, validate_attack
except ImportError:  # direct script / sys.path insertion
    from robust_aggregation import (  # type: ignore
        Aggregator,
        AggregationResult,
        get_aggregator,
        supported_aggregators,
    )
    from byz_attacks import corrupt_update, corrupt_windows, validate_attack  # type: ignore

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "small_model_metrics"))
import train_small_lm as base  # noqa: E402


METHODS = ["fedavg", "fedprox:0.01", "fedprox:0.1", "fedprox:1.0", "scaffold", "fednova", "multi-krum"]
# Phase 3 attacks.  The 63-run matrix runner keeps its own legacy 3-attack
# default so that baseline is not mutated.
ATTACKS = ["none", "label-flip", "scale", "sign-flip", "gaussian", "alie"]
ATTACKS_LEGACY = ["none", "label-flip", "scale"]
ROBUST_AGGREGATORS = {"multi-krum", "coordinate-median", "trimmed-mean"}


def parse_method(name: str) -> tuple[str, float]:
    if name.startswith("fedprox:"):
        return "fedprox", float(name.split(":", 1)[1])
    return name, 0.0


def _dp_noise_multiplier(cfg: dict[str, Any]) -> float:
    """Canonical DP-SGD sigma, accepting the legacy --dp-sigma alias."""
    value = cfg.get("dp_noise_multiplier")
    if value is None:
        value = cfg.get("dp_sigma", 0.0)
    try:
        return float(value or 0.0)
    except (TypeError, ValueError):
        raise ValueError(f"dp noise multiplier must be numeric, got {value!r}") from None


def _dp_secagg_metadata(secagg_mode: str, dp_mode: str) -> dict[str, Any]:
    """State where DP noise sits relative to secure aggregation.

    The DP guarantee is client-side; aggregation/masking is post-processing of
    each client's noisy update (for the toy/native paths whose arithmetic is
    exact up to documented quantization).  This is metadata for the claim, not
    a proof about a production protocol.
    """
    if dp_mode == "none":
        return {
            "mode": secagg_mode,
            "noise_added_before": None,
            "granularity": None,
            "claim": "No DP noise; no DP claim.",
            "security_claim": "No DP/secure-aggregation DP claim.",
        }
    base = {
        "mode": secagg_mode,
        "noise_added_before": (
            "client-side local step, before masking/quantization"
            if dp_mode == "dp-sgd"
            else "client-side per-client update, before masking/quantization"
        ),
        "granularity": "per client per local step (dp-sgd) or per client per round (update-noise)",
        "composition": (
            "The aggregation/masking step is a deterministic post-processing of "
            "each client's noisy update (sum/average/mask); the per-client "
            "epsilon is unchanged by exact averaging. SecAgg hides individual "
            "updates from the coordinator but is not a DP mechanism by itself."
        ),
    }
    if secagg_mode == "none":
        base.update(
            {
                "claim": (
                    "Plain FedAvg averaging of client updates. DP noise is added "
                    "client-side before averaging; averaging is post-processing."
                ),
                "security_claim": (
                    "No secure aggregation: the coordinator sees the averaged "
                    "noisy update, not individual updates (unless it inspects "
                    "traffic, which this toy does not model)."
                ),
            }
        )
    elif secagg_mode == "toy":
        base.update(
            {
                "claim": (
                    "Toy pairwise additive masks sum to zero, so the masked average "
                    "equals the plain average of the noisy updates. DP holds for the "
                    "same mechanism if the toy aggregation is exact; the toy path "
                    "is not secure aggregation, SMPC, or a production privacy mechanism."
                ),
                "security_claim": (
                    "Toy masks are an in-process algebraic baseline, not SMPC; "
                    "no security against a real adversary is claimed."
                ),
            }
        )
    elif secagg_mode == "native_secagg":
        base.update(
            {
                "claim": (
                    "Native SecAgg quantizes each client's noisy update and adds "
                    "pairwise masks; the coordinator sees only the modular sum. "
                    "The sum is a deterministic function of each client's noisy "
                    "update, so the per-client DP guarantee is preserved by "
                    "post-processing, up to the documented fixed-point quantization "
                    "error. This is a single-process protocol skeleton, not production "
                    "SecAgg; there is no malicious-client defense."
                ),
                "security_claim": (
                        "Semi-honest, single-process protocol skeleton. SecAgg hides "
                        "individual updates from the coordinator under its stated "
                        "assumptions; it is not a production SMPC/SecAgg deployment, "
                        "no malicious-client defense is claimed, and it does not by "
                        "itself provide a DP guarantee."
                                ),
                "dropout_note": (
                    "Dropout before masks changes the live set/average; dropout "
                    "after masks aborts and retries. Participation/identity patterns "
                    "can leak separately from data; the DP claim is per client's "
                    "data under the mechanism, not a participation-privacy claim."
                ),
            }
        )
    else:  # flower_secagg (not implemented)
        base.update(
            {
                "claim": "flower_secagg is not implemented; no DP/SecAgg claim is made.",
                "security_claim": "Not implemented.",
            }
        )
    return base


def _native_q_bounds(plan: Any, n_clients: int) -> tuple[float, int]:
    """Pick native SecAgg quantization bounds that cover the DP noise.

    The native path quantizes each client's update with ``q_scale`` and clamps
    to ``q_max`` (float units ``q_max / q_scale``).  DP-SGD noise is Gaussian
    with std ``sigma * C``; use a 6-sigma tail plus a small model-update margin,
    then respect the native modular-sum bound ``n * q_max < 2**31``.  Defaults
    (65536, 2**24) are unchanged when this helper is not used.
    """
    q_scale = 65536.0
    margin = 6.0 * float(plan.sigma) * float(plan.clip_norm) + 10.0
    q_max = int(q_scale * math.ceil(margin))
    q_max = min(q_max, (1 << 31) // max(1, n_clients) - 1)
    return q_scale, max(1, q_max)


@functools.lru_cache(maxsize=1)
def _git_info_cached() -> dict[str, Any]:
    root = Path(__file__).resolve().parents[2]
    try:
        sha = subprocess.check_output(
            ["git", "-C", str(root), "rev-parse", "HEAD"], text=True
        ).strip()
        dirty = bool(
            subprocess.check_output(
                ["git", "-C", str(root), "status", "--porcelain"], text=True
            ).strip()
        )
    except Exception:
        return {"git_sha": "unknown", "git_dirty": None}
    return {"git_sha": sha, "git_dirty": dirty}


def _git_info() -> dict[str, Any]:
    # Cache per process: a matrix run must not shell out to git once per config,
    # and the working tree does not change during a single runner process.
    return _git_info_cached()


def _provenance(cfg: dict[str, Any]) -> dict[str, Any]:
    """Record the provenance required for any new numeric artifact."""
    return {
        "seed": int(cfg.get("seed", 0)),
        "status": "toy single-process simulation; not a product/deployment",
        "git": _git_info(),
        "hardware": {
            "platform": platform.platform(),
            "processor": platform.processor(),
            "python": sys.version.split()[0],
            "torch": torch.__version__,
            "threads": int(cfg.get("threads", 0) or 0),
            "device": str(cfg.get("device", "cpu")),
        },
        "timestamp_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "config": dict(cfg),
    }


def make_model(cfg: dict | argparse.Namespace, vocab: int) -> torch.nn.Module:
    args = cfg if isinstance(cfg, dict) else vars(cfg)
    return base.TinyCausalLM(
        vocab_size=vocab,
        d_model=int(args["d_model"]),
        n_layers=int(args["n_layers"]),
        n_heads=int(args["n_heads"]),
        ffn_dim=int(args["ffn_dim"]),
        max_len=int(args["seq_len"]),
        dropout=float(args.get("dropout", 0.0)),
    )


def partition_clients(
    train_w: torch.Tensor, clients: int, alpha: float, seed: int, equal: bool = False
) -> list[torch.Tensor]:
    g = torch.Generator().manual_seed(seed + 1)
    perm = torch.randperm(len(train_w), generator=g)
    if equal:
        n = len(train_w)
        base_n, rem = divmod(n, clients)
        counts = [base_n + (1 if i < rem else 0) for i in range(clients)]
        chunks = torch.split(perm, counts)
    elif alpha <= 0:
        chunks = torch.chunk(perm, clients)
    else:
        counts = base.dirichlet_counts(
            len(train_w), clients, alpha, min(50, len(train_w) // clients), seed + 1
        )
        chunks = torch.split(perm, counts)
    return [train_w[c].contiguous() for c in chunks]


def corrupt_labels(windows: torch.Tensor, frac: float, seed: int, vocab: int) -> torch.Tensor:
    """Deterministic label noise: replace a fraction of target tokens."""
    g = torch.Generator().manual_seed(seed)
    y = windows[:, 1:].clone()
    mask = torch.rand(y.shape, generator=g) < frac
    random_tokens = torch.randint(0, vocab, y.shape, generator=g)
    y = torch.where(mask, random_tokens, y)
    out = windows.clone()
    out[:, 1:] = y
    return out


def flat_state(state: dict[str, torch.Tensor]) -> torch.Tensor:
    return torch.cat([v.detach().reshape(-1) for v in state.values()])


def state_distance(a: dict[str, torch.Tensor], b: dict[str, torch.Tensor]) -> float:
    return torch.norm(flat_state(a) - flat_state(b)).item()


def multi_krum_select(models: list[dict[str, torch.Tensor]], f: int = 1) -> list[int]:
    n = len(models)
    k = max(1, n - f)
    scores = []
    for i in range(n):
        dists = sorted(
            state_distance(models[i], models[j]) for j in range(n) if j != i
        )
        # Krum score: sum of distances to the n-k+1 nearest neighbours.
        scores.append(sum(dists[: max(1, n - k + 1)]))
    order = sorted(range(n), key=lambda i: scores[i])
    return order[:k]


def secure_agg_masks(client_states: list[dict[str, torch.Tensor]], seed: int, r: int) -> list[dict[str, torch.Tensor]]:
    """Pairwise additive masks whose sum over clients is zero for every key."""
    clients = len(client_states)
    masks = [
        {k: torch.zeros_like(v) for k, v in client_states[0].items()}
        for _ in range(clients)
    ]
    # Disjoint pairs cancel exactly in the deterministic test construction.
    for c in range(0, clients - 1, 2):
        d = c + 1
        for k in client_states[c]:
            if not client_states[c][k].is_floating_point():
                continue
            m = torch.randn(
                client_states[c][k].shape,
                device=client_states[c][k].device,
                dtype=client_states[c][k].dtype,
            )
            masks[c][k] = masks[c][k] + m
            masks[d][k] = masks[d][k] - m
    return masks


def average_states(states: list[dict[str, torch.Tensor]], weights: list[float] | None = None) -> dict[str, torch.Tensor]:
    if weights is None:
        weights = [1.0 / len(states)] * len(states)
    out: dict[str, torch.Tensor] = {}
    for key in states[0]:
        acc = torch.zeros_like(states[0][key], dtype=torch.float32)
        for w, s in zip(weights, states):
            acc += w * s[key].to(torch.float32)
        out[key] = acc.to(states[0][key].dtype)
    return out


def train_local(
    model: torch.nn.Module,
    windows: torch.Tensor,
    global_model: torch.nn.Module | None,
    optimizer: torch.optim.Optimizer,
    epochs: int,
    lr: float,
    device: torch.device,
    batch_size: int,
    algo: str,
    mu: float,
    global_c: dict[str, torch.Tensor] | None = None,
    client_c: dict[str, torch.Tensor] | None = None,
    corr_scale: float = 0.003,
) -> tuple[float, int]:
    """One client's local epochs. Returns (mean loss, updates)."""
    model.train()
    total_updates = 0
    last_loss = float("nan")
    for _ in range(epochs):
        order = torch.randperm(len(windows))
        epoch_nats, epoch_tokens = 0.0, 0
        for start in range(0, len(order), batch_size):
            batch = order[start : start + batch_size]
            x = windows[batch][:, :-1].to(device)
            y = windows[batch][:, 1:].to(device)
            _, loss = model(x, y)
            if algo == "fedprox" and global_model is not None and mu > 0:
                prox = torch.zeros((), device=device)
                for p, gp in zip(model.parameters(), global_model.parameters()):
                    prox = prox + ((p - gp) ** 2).sum()
                loss = loss + 0.5 * mu * prox
            if algo == "scaffold" and global_c is not None and client_c is not None:
                corr = torch.zeros((), device=device)
                for k, p in model.named_parameters():
                    if k in global_c and k in client_c:
                        corr = corr + ((global_c[k] - client_c[k]) * p).sum()
                corr = corr * corr_scale
                loss = loss + corr
            optimizer.zero_grad(set_to_none=True)
            loss.backward()
            torch.nn.utils.clip_grad_norm_(model.parameters(), 1.0)
            optimizer.step()
            epoch_nats += loss.item() * y.numel()
            epoch_tokens += y.numel()
            total_updates += 1
        last_loss = epoch_nats / max(1, epoch_tokens)
    return last_loss, total_updates


def _resolve_aggregator(
    cfg: dict[str, Any],
    algo_name: str,
    attack: str,
    bft_requested: bool,
) -> str:
    """Resolve the aggregation rule.

    Explicit ``aggregator`` wins (the Phase 3 matrix path).  Otherwise the
    legacy behavior is preserved exactly: ``multi-krum`` method, or any attack
    with BFT protection requested, selects Multi-Krum; FedNova keeps its
    data-size weights; everything else is FedAvg.
    """
    explicit = cfg.get("aggregator")
    if explicit is not None and str(explicit).strip() != "":
        agg = str(explicit).strip().lower()
        get_aggregator(agg)  # fail fast with the supported-name list
        if algo_name == "multi-krum" and agg != "multi-krum":
            raise ValueError(
                "method=multi-krum implies aggregator=multi-krum; "
                f"got aggregator={agg!r}. Use method=fedavg with an explicit "
                "robust aggregator instead."
            )
        return agg
    if algo_name == "multi-krum":
        return "multi-krum"
    if attack != "none" and bft_requested:
        return "multi-krum"
    if algo_name == "fednova":
        return "fednova"
    return "fedavg"


def _resolve_byz(
    cfg: dict[str, Any],
) -> tuple[int, int, int, int, list[int], list[int], list[str]]:
    """Resolve (n_nominal, byzantine_f, sybil_identities, n_participants,
    byzantine_indices, honest_indices, roles).

    Sybil identities are **extra** participants: they are cloned client IDs
    appended after the nominal clients and are always Byzantine/colluding.
    They are not substituted for honest clients and are not silently counted
    as the nominal f.  The nominal Byzantine set is ``0 .. byzantine_f-1``;
    the honest set is ``byzantine_f .. n_nominal-1``.
    """
    n_nominal = int(cfg["clients"])
    byz_f_raw = cfg.get("byzantine_f")
    if byz_f_raw is None:
        byz_f_raw = cfg.get("byzantine_clients", 1)
    sybil_raw = cfg.get("sybil_identities")
    if sybil_raw is None:
        sybil_raw = cfg.get("sybil_clients", 0)
    byz_f = int(byz_f_raw)
    sybil_n = int(sybil_raw)
    if byz_f < 0:
        raise ValueError(f"byzantine_f must be non-negative, got {byz_f}")
    if sybil_n < 0:
        raise ValueError(f"sybil_identities must be non-negative, got {sybil_n}")
    if byz_f >= n_nominal:
        raise ValueError(
            "byzantine_f must be smaller than n_clients "
            f"(got byzantine_f={byz_f}, n_clients={n_nominal})"
        )
    n_participants = n_nominal + sybil_n
    byz_indices = list(range(byz_f)) + list(range(n_nominal, n_participants))
    honest_indices = list(range(byz_f, n_nominal))
    roles = (
        ["byzantine"] * byz_f
        + ["honest"] * (n_nominal - byz_f)
        + ["sybil"] * sybil_n
    )
    return n_nominal, byz_f, sybil_n, n_participants, byz_indices, honest_indices, roles


def _partition_with_sybil(
    train_w: torch.Tensor,
    n_nominal: int,
    sybil_n: int,
    alpha: float,
    seed: int,
    equal: bool,
) -> list[torch.Tensor]:
    """Nominal shards plus extra cloned client IDs (Sybil) at the end."""
    chunks = partition_clients(train_w, n_nominal, alpha, seed, equal=equal)
    if sybil_n > 0:
        # Extra colluding/cloned IDs: duplicate client 0's shard.  They are
        # appended, so the honest shards are not replaced or dropped.
        chunks = chunks + [chunks[0].clone() for _ in range(sybil_n)]
    return chunks


def run_config(cfg: dict[str, Any], verbose: bool = True) -> dict[str, Any]:
    seed = int(cfg["seed"])
    algo_name, mu = parse_method(str(cfg["method"]))
    attack = str(cfg["attack"])
    rounds = int(cfg["rounds"])
    alpha = float(cfg["alpha"])
    clients = int(cfg["clients"])
    epochs = int(cfg["central_epochs"])
    bft_requested = bool(cfg.get("bft_protection", False))
    if algo_name == "multi-krum":
        bft_requested = True
    # Phase 3: explicit aggregator wins; otherwise preserve the legacy rule.
    effective_agg = _resolve_aggregator(cfg, algo_name, attack, bft_requested)
    # Multi-Krum is the BFT-protected aggregation; FedAvg under attack with
    # bft_protection=true is therefore also evaluated with Multi-Krum.

    random.seed(seed)
    torch.manual_seed(seed)
    if torch.cuda.is_available() and cfg.get("device") == "cuda":
        device = torch.device("cuda")
    else:
        device = torch.device("cpu")
    torch.set_num_threads(int(cfg.get("threads", 1)))

    script_dir = Path(__file__).resolve().parents[1] / "small_model_metrics"
    data_path = script_dir / "data" / "tinyshakespeare.txt"
    data_path, _ = base.ensure_dataset(data_path)
    text = data_path.read_text(encoding="utf-8")
    tokenizer = base.CharTokenizer(text)
    ids = tokenizer.encode(text)
    windows = base.make_windows(ids, int(cfg["seq_len"]))
    if cfg.get("data_limit"):
        windows = windows[: int(cfg["data_limit"])]
    train_w, val_w = base.split_windows(windows, float(cfg["val_fraction"]), seed)
    n_nominal, byz_f, sybil_n, n_participants, byz_indices, honest_indices, client_roles = _resolve_byz(cfg)
    byz_total = byz_f + sybil_n
    client_windows = _partition_with_sybil(
        train_w, n_nominal, sybil_n, alpha, seed, equal=bool(cfg.get("equal_clients", False))
    )

    # Secure-aggregation mode is resolved once, before any DP planning/metadata,
    # so the DP/SecAgg composition claim is recorded for the actual path.
    secagg_mode = str(
        cfg.get("secagg_mode") or ("toy" if cfg.get("secure_agg") else "none")
    )
    if secagg_mode == "flower_secagg":
        raise NotImplementedError(
            "flower_secagg is not implemented: flwr 1.47.0 provides "
            "SecAggPlusWorkflow/secaggplus_mod but does not wire the workflow "
            "into the public ServerApp API (see P11_SECURE_AGGREGATION.md). "
            "Use native_secagg or toy."
        )

    # DP mode configuration.  Defaults preserve the pre-Phase-2 behavior:
    # dp-mode=none means no DP noise/accounting.  update-noise keeps the legacy
    # non-accounting Gaussian update-noise path; dp-sgd uses per-example clipping,
    # calibrated noise on the clipped sum, and the sampled-RDP accountant.
    dp_mode = str(cfg.get("dp_mode", "none"))
    dp_noise_multiplier = _dp_noise_multiplier(cfg)
    dp_clip = float(cfg.get("dp_clip", 0.0) or 0.0)
    dp_delta = float(cfg.get("dp_delta", 1e-5))
    dp_epsilon = float(cfg.get("dp_epsilon", 0.0) or 0.0)
    dp_batch_size = cfg.get("dp_batch_size")
    dp_batch_size = None if dp_batch_size is None else int(dp_batch_size)
    dp_sample_rate = cfg.get("dp_sample_rate")
    dp_sample_rate = None if dp_sample_rate is None else float(dp_sample_rate)
    dp_chunk = int(cfg.get("dp_grad_chunk_size", 8))
    dp_max_order = int(cfg.get("dp_max_order", 256))
    if dp_chunk <= 0:
        raise ValueError(f"--dp-grad-chunk-size must be positive, got {dp_chunk}")
    if dp_max_order < 2:
        raise ValueError(f"--dp-max-order must be >= 2, got {dp_max_order}")
    if cfg.get("dp_mode") is None:
        # Backward compatibility: direct callers that pass the legacy
        # --dp-sigma/--dp-clip/--dp-epsilon keys but no mode get the legacy
        # non-accounting update-noise path.  An explicit dp-mode=none wins.
        legacy_sigma = float(cfg.get("dp_sigma", 0.0) or 0.0)
        legacy_clip = float(cfg.get("dp_clip", 0.0) or 0.0)
        legacy_epsilon = float(cfg.get("dp_epsilon", 0.0) or 0.0)
        has_legacy_noise = (
            legacy_sigma > 0.0
            or cfg.get("dp_noise_multiplier") is not None
            or legacy_clip > 0.0
            or legacy_epsilon > 0.0
        )
        cfg = dict(cfg)
        cfg["dp_mode"] = "update-noise" if has_legacy_noise else "none"
    dp_mode = str(cfg.get("dp_mode", "none"))
    dp_sigma_effective = 0.0
    dp_plan: Any = None
    dp_meta: dict[str, Any] = {}
    dp_executed_steps = 0
    if dp_mode == "dp-sgd":
        if sybil_n > 0:
            raise ValueError(
                "--dp-mode=dp-sgd does not support Sybil identities: extra cloned "
                "clients are Byzantine/colluding and are outside the accounted "
                "clipped-sum mechanism. Use dp-mode=none or update-noise for a "
                "Byzantine/Sybil matrix run."
            )
        dp_plan = validate_dp_sgd_config(
            method=algo_name,
            effective_aggregation=effective_agg,
            attack=attack,
            bft_requested=bft_requested,
            dropout=float(cfg.get("dropout", 0.0)),
            client_sizes=[len(w) for w in client_windows],
            sigma=dp_noise_multiplier if dp_noise_multiplier > 0 else None,
            clip_norm=dp_clip,
            delta=dp_delta,
            batch_size=dp_batch_size,
            sample_rate=dp_sample_rate,
            epsilon_target=dp_epsilon if dp_epsilon > 0 else None,
            local_epochs=int(cfg.get("local_epochs", 1)),
            rounds=rounds,
            max_order=dp_max_order,
        )
        dp_sigma_effective = float(dp_plan.sigma)
        dp_meta = dp_plan.as_dict()
        dp_meta.update(
            {
                "enabled": True,
                "is_formal_dp": True,
                "formal_claim": (
                    "RDP (epsilon, delta) for the sampled Gaussian mechanism actually "
                    "run: per-example L2 clipping to C, sum, Gaussian noise std "
                    "sigma*C, Poisson sampling with the reported q, and the reported "
                    "number of steps. Conditional on FedAvg-only, attack=none, "
                    "dropout=0, and the accountant's integer-order assumptions; not a "
                    "product/deployment guarantee."
                ),
                "limits": [
                    "Toy single-process simulation; the RDP statement covers the mechanism, not a product FL deployment.",
                    "DP-SGD supports FedAvg only; attacks and BFT protection are rejected in this mode.",
                    "The accountant is an integer-order sampled-Gaussian RDP bound; it does not model SecAgg quantization error, dropout participation leakage, or malicious clients.",
                    "Per-example gradient memory scales with the model size and DP batch/chunk size; dp-sgd is intended for tiny fixed configs, not the full 2.78M model at scale.",
                ],
                "secagg": _dp_secagg_metadata(secagg_mode, dp_mode),
                "executed_optimizer_steps": 0,
                "empty_steps": 0,
            }
        )
    elif dp_mode == "update-noise":
        if dp_epsilon > 0 and dp_clip > 0:
            # Legacy Gaussian-mechanism approximation for a clipped per-client
            # update.  This is not composed and is not a DP guarantee.
            dp_sigma_effective = (
                dp_clip * math.sqrt(2.0 * math.log(1.25 / dp_delta)) / dp_epsilon
            )
            derivation = "legacy_gaussian_sigma_from_epsilon"
        else:
            dp_sigma_effective = dp_noise_multiplier
            derivation = "none"
        dp_meta = {
            "mode": "update-noise",
            "enabled": True,
            "mechanism": "gaussian-update-noise",
            "per_example_clipping": False,
            "noise_added_to": "per-client update vector (after clipping the full update)",
            "accountant": "none",
            "epsilon": None,
            "delta": None,
            "is_formal_dp": False,
            "formal_claim": (
                "None. Non-accounting Gaussian update noise; --dp-epsilon is a "
                "legacy single-mechanism sigma heuristic, not a DP guarantee."
            ),
            "sampling": (
                "existing fixed-shuffle/without-replacement batches; not used for accounting"
            ),
            "sampling_assumption": "No sampling amplification claim.",
            "sigma": dp_sigma_effective,
            "clip": dp_clip,
            "epsilon_derivation": derivation,
            "secagg": _dp_secagg_metadata(secagg_mode, dp_mode),
            "limits": [
                "Non-accounting Gaussian update noise; not formal DP and no epsilon guarantee.",
                "The legacy sigma heuristic is a single-mechanism Gaussian approximation, not composed over rounds/steps.",
                "Toy/simulation only; no product/deployment DP claim.",
            ],
        }
    else:  # none
        dp_meta = {
            "mode": "none",
            "enabled": False,
            "is_formal_dp": False,
            "epsilon": None,
            "delta": None,
            "secagg": _dp_secagg_metadata(secagg_mode, "none"),
            "limits": ["No DP noise or accounting (dp-mode=none)."],
        }
    bytes_dev = tokenizer.token_bytes.to(device)

    torch.manual_seed(seed)
    init_model = make_model(cfg, tokenizer.vocab_size).to(device)
    init_state = {k: v.detach().clone() for k, v in init_model.state_dict().items()}

    # Centralized baseline: same initialization and data, 6 epochs.
    central = make_model(cfg, tokenizer.vocab_size).to(device)
    central.load_state_dict(init_state)
    opt = torch.optim.AdamW(central.parameters(), lr=float(cfg["lr"]), weight_decay=float(cfg["weight_decay"]))
    t0 = time.time()
    base.train_epochs(
        central, train_w, epochs=epochs, batch_size=int(cfg["batch_size"]),
        lr=float(cfg["lr"]), device=device, optimizer=opt, deadline=None,
        log_every=0, tag="centralized", eval_set=None, token_bytes=None,
    )
    central_val = base.evaluate(central, val_w, int(cfg["batch_size"]), device, bytes_dev)
    central_time = time.time() - t0

    # FedAvg/variant state.
    global_model = make_model(cfg, tokenizer.vocab_size).to(device)
    global_model.load_state_dict(init_state)
    client_models = [
        make_model(cfg, tokenizer.vocab_size).to(device)
        for _ in range(n_participants)
    ]
    client_opts = [
        torch.optim.AdamW(m.parameters(), lr=float(cfg["lr"]), weight_decay=float(cfg["weight_decay"]))
        for m in client_models
    ]
    global_c = None
    client_cs = None
    if algo_name == "scaffold":
        global_c = {k: torch.zeros_like(v) for k, v in global_model.state_dict().items()}
        client_cs = [
            {k: torch.zeros_like(v) for k, v in global_model.state_dict().items()}
            for _ in range(n_participants)
        ]

    round_metrics: list[dict[str, Any]] = []
    drift_values: list[float] = []
    t_fed = time.time()
    for r in range(rounds):
        round_attack = attack
        if cfg.get("adaptive_attack") and attack != "none":
            if attack == "alie":
                raise ValueError(
                    "--adaptive-attack cannot be combined with the alie attack; "
                    "use alie alone (it is already adaptive per round)."
                )
            round_attack = "label-flip" if r % 2 == 0 else "scale"
        validate_attack(round_attack)
        global_before = {k: v.detach().clone() for k, v in global_model.state_dict().items()}
        client_states: list[dict[str, torch.Tensor]] = []
        client_losses: list[dict[str, Any]] = []
        windows_used: list[torch.Tensor] = []
        # Phase 1: train every client.  Label-flip is the only data-space attack.
        for c in range(n_participants):
            client_models[c].load_state_dict(global_model.state_dict())
            windows_c = client_windows[c]
            if round_attack == "label-flip" and c in byz_indices:
                windows_c = corrupt_labels(
                    windows_c, frac=float(cfg.get("label_flip_frac", 0.2)),
                    seed=seed * 100003 + r * 101 + c, vocab=tokenizer.vocab_size,
                )
            windows_used.append(windows_c)
            if dp_mode == "dp-sgd":
                _, updates_c = train_local_dp_sgd(
                    client_models[c],
                    windows_c,
                    client_opts[c],
                    epochs=int(cfg.get("local_epochs", 1)),
                    lr=float(cfg["lr"]),
                    device=device,
                    plan_client=dp_plan.clients[c],
                    sigma=dp_sigma_effective,
                    clip_norm=dp_clip,
                    seed=seed,
                    round_id=r,
                    client_id=c,
                    chunk_size=dp_chunk,
                )
                dp_executed_steps += int(updates_c)
            else:
                train_local(
                    client_models[c], windows_c, global_model, client_opts[c],
                    epochs=int(cfg.get("local_epochs", 1)), lr=float(cfg["lr"]),
                    device=device, batch_size=int(cfg["batch_size"]), algo=algo_name, mu=mu,
                    global_c=global_c, client_c=client_cs[c] if scaffold_controls(algo_name) else None,
                    corr_scale=float(cfg.get("scaffold_corr_scale", 0.003)),
                )
            state_c = {k: v.detach().clone() for k, v in client_models[c].state_dict().items()}
            client_states.append(state_c)
            client_losses.append({
                "client": c, "windows": len(windows_c),
                "loss": None,
            })
        # Clean honest updates (state - global) for the adaptive ALIE direction.
        honest_updates = [
            {k: client_states[c][k] - global_before[k] for k in global_before}
            for c in honest_indices
        ]
        # Phase 2: apply the update-space attack to every Byzantine client
        # (nominal f plus Sybil identities).  Skip update-space attacks for
        # attack=none (bit-identical baseline) and label-flip (already applied
        # as data corruption in Phase 1; the trained state is clean).
        if round_attack not in {"none", "label-flip"}:
            for c in byz_indices:
                update = {k: client_states[c][k] - global_before[k] for k in global_before}
                corrupted = corrupt_update(
                    round_attack, cfg, update, r, c, global_before, honest_updates, init_state,
                )
                new_state = {k: global_before[k] + corrupted[k] for k in global_before}
                client_states[c] = new_state
                client_models[c].load_state_dict(new_state)
        # Phase 3: per-client losses on the used shard and the (attacked) model.
        for c, cw in enumerate(windows_used):
            m = base.evaluate(client_models[c], cw, int(cfg["batch_size"]), device, bytes_dev)
            client_losses[c]["loss"] = m["nats_per_token"]

        # DP post-processing.  In dp-sgd mode the noise was already added inside
        # each local step (to the clipped per-example sum); do not clip or noise
        # the finished client update again.  update-noise keeps the legacy
        # non-accounting per-client clip + Gaussian update noise.  none is a no-op.
        if dp_mode == "update-noise":
            if dp_clip > 0:
                for c in range(n_participants):
                    flat = torch.cat([client_states[c][k].reshape(-1) for k in client_states[c]])
                    norm = flat.norm()
                    if norm > dp_clip:
                        scale = dp_clip / norm
                        for k in client_states[c]:
                            client_states[c][k] = client_states[c][k] * scale
            if dp_sigma_effective > 0:
                for c in range(n_participants):
                    for k in client_states[c]:
                        client_states[c][k] = (
                            client_states[c][k]
                            + torch.randn_like(client_states[c][k]) * dp_sigma_effective
                        )

        if algo_name == "scaffold" and client_cs is not None:
            # Update controls once per round, after all clients train. Updating
            # inside the client loop would contaminate later clients in the round.
            for c in range(n_participants):
                for k in client_cs[c]:
                    client_cs[c][k] += global_before[k] - client_states[c][k]
            for k in global_c:  # type: ignore[index]
                global_c[k] = torch.stack([client_cs[i][k] for i in range(n_participants)]).mean(dim=0)

        wan_latency = float(cfg.get("wan_latency_ms", 0.0)) / 1000.0
        wan_bw = float(cfg.get("wan_bandwidth_mbps", 0.0))
        wan_loss = float(cfg.get("wan_loss", 0.0))
        native_mode = secagg_mode == "native_secagg"
        aggregated: dict[str, torch.Tensor] | None = None
        secagg_stats: dict[str, Any] = (
            {"mode": secagg_mode} if secagg_mode != "none" else {}
        )
        delay = 0.0
        active = list(range(n_participants))

        if native_mode and wan_loss > 0:
            # WAN-excluded clients never register in native mode: they are dropped
            # before any mask exists, so the aggregate is the plaintext mean over
            # the clients that complete the round.
            active = [c for c in range(n_participants) if torch.rand(()) >= wan_loss]
            if not active:
                active = [int(torch.randint(0, n_participants, (1,)).item())]

        if secagg_mode != "none":
            if effective_agg != "fedavg":
                raise ValueError(
                    f"secure aggregation (mode={secagg_mode}) is only supported "
                    "with FedAvg aggregation in this toy harness"
                )
            if native_mode:
                from secagg_native import native_secagg_aggregate

                dropout_rate = float(cfg.get("secagg_dropout_rate", 0.0))
                max_attempts = int(cfg.get("secagg_max_attempts", 5))

                def dropout_fn(round_id: int, attempt: int, live: list[int]) -> set[int]:
                    if dropout_rate <= 0:
                        return set()
                    rng = random.Random(f"{seed}:{round_id}:{attempt}")
                    drop = {c for c in live if rng.random() < dropout_rate}
                    if len(drop) == len(live):
                        # Keep the attempt budget usable: one survivor remains.
                        drop = {live[0]}
                    return drop

                drop_before = [c for c in range(n_participants) if c not in set(active)]
                q_scale, q_max = (
                    _native_q_bounds(dp_plan, n_participants)
                    if dp_mode == "dp-sgd" and dp_plan is not None
                    else (65536.0, 1 << 24)
                )
                result = native_secagg_aggregate(
                    [client_states[c] for c in range(n_participants)],
                    round_id=r,
                    q_scale=q_scale,
                    q_max=q_max,
                    drop_before_masks=drop_before,
                    dropout_fn=dropout_fn if dropout_rate > 0 else None,
                    max_attempts=max_attempts,
                    verify=True,
                )
                aggregated = result.aggregate
                active = list(result.live_ids)
                secagg_stats.update(
                    {
                        "attempts": result.attempts,
                        "live_ids": list(result.live_ids),
                        "dropped_before_masks": list(result.dropped_before_masks),
                        "dropped_after_masks": list(result.dropped_after_masks),
                        "bytes_payload": result.bytes_payload,
                        "bytes_handshake": result.bytes_handshake,
                        "mask_sum_is_zero_modulus": result.mask_sum_is_zero_modulus,
                        "verified_against_plaintext": result.verified_against_plaintext,
                        "quantization_max_abs_error": result.quantization_max_abs_error,
                        "elapsed_seconds": round(result.elapsed_seconds, 6),
                        "protocol": result.metadata.get("protocol"),
                        "q_scale": q_scale,
                        "q_max": q_max,
                    }
                )
            else:
                if float(cfg.get("secagg_dropout_rate", 0.0)) > 0:
                    raise ValueError(
                        "toy mode has no mid-round dropout handling; use "
                        "--secagg-mode=native_secagg for abort-and-retry dropout"
                    )
                t0 = time.perf_counter()
                masks = secure_agg_masks(client_states, seed, r)
                for c in range(n_participants):
                    for k in client_states[c]:
                        client_states[c][k] = client_states[c][k] + masks[c][k]
                secagg_stats.update(
                    {
                        "elapsed_seconds": round(time.perf_counter() - t0, 6),
                        "attempts": 1,
                        "live_ids": list(active),
                        "dropped_before_masks": [],
                        "dropped_after_masks": [],
                        "bytes_payload": sum(
                            client_states[c][k].numel() * client_states[c][k].element_size()
                            for c in active
                            for k in client_states[c]
                        ),
                        "bytes_handshake": 0,
                    }
                )

        if not native_mode:
            # Existing ordering: toy masks are applied before WAN loss, so the
            # default toy path keeps its exact RNG stream and results.
            if wan_loss > 0:
                active = [c for c in range(n_participants) if torch.rand(()) >= wan_loss]
                if not active:
                    active = [int(torch.randint(0, n_participants, (1,)).item())]
            if wan_latency > 0 or wan_bw > 0:
                bytes_total = sum(
                    client_states[c][k].numel() * client_states[c][k].element_size()
                    for c in active for k in client_states[c]
                )
                delay = wan_latency + (bytes_total * 8.0 / (wan_bw * 1e6) if wan_bw > 0 else 0.0)
                if delay > 0:
                    time.sleep(delay)
        else:
            if wan_latency > 0 or wan_bw > 0:
                bytes_total = sum(
                    v.numel() * v.element_size() for v in aggregated.values()
                ) + int(secagg_stats.get("bytes_handshake", 0))
                delay = wan_latency + (bytes_total * 8.0 / (wan_bw * 1e6) if wan_bw > 0 else 0.0)
                if delay > 0:
                    time.sleep(delay)

        # Aggregation through the extensible robust-aggregation interface.
        selected_idx: list[int] = []
        aggregation_used: list[int] = []
        aggregation_dropped: list[int] = []
        if aggregated is not None:
            avg = aggregated
            aggregation_used = list(active)
            aggregation_dropped = []
        else:
            aggregator = get_aggregator(effective_agg)
            if effective_agg == "multi-krum":
                krum_f = min(byz_total, len(active) - 1)
            else:
                krum_f = byz_total
            if effective_agg == "fednova":
                total_windows = sum(len(client_windows[c]) for c in active)
                weights = [len(client_windows[c]) / total_windows for c in active]
                result = aggregator.aggregate(
                    [client_states[c] for c in active], krum_f, weights=weights
                )
            else:
                result = aggregator.aggregate(
                    [client_states[c] for c in active], krum_f
                )
            avg = result.avg
            positions = list(result.selected)
            aggregation_used = [active[i] for i in positions]
            aggregation_dropped = [active[i] for i in result.dropped]
            if effective_agg == "multi-krum":
                # The average used the sorted selected (legacy summation order);
                # record the legacy score order for the multi_krum_selected field.
                selected_idx = list(
                    getattr(result, "selected_score_order", result.selected)
                )
        # Retention accounting: honest vs Byzantine/Sybil, active vs used.
        active_set = set(active)
        used_set = set(aggregation_used)
        honest_active = sum(1 for c in honest_indices if c in active_set)
        honest_used = sum(1 for c in honest_indices if c in used_set)
        byz_active = sum(1 for c in byz_indices if c in active_set)
        byz_used = sum(1 for c in byz_indices if c in used_set)
        honest_participation = honest_active / max(1, len(honest_indices))
        honest_aggregation_retention = (
            honest_used / honest_active if honest_active else 0.0
        )
        global_model.load_state_dict(avg)
        val = base.evaluate(global_model, val_w, int(cfg["batch_size"]), device, bytes_dev)
        drift = sum(state_distance(global_before, client_states[c]) for c in active) / max(1, len(active))
        drift_values.append(drift)
        round_metrics.append({
            "round": r + 1, "val": val, "clients": client_losses,
            "client_drift_norm": drift, "aggregation": effective_agg,
            "aggregation_selected": aggregation_used,
            "aggregation_dropped": aggregation_dropped,
            "multi_krum_selected": selected_idx,
            "clients_total": n_participants,
            "clients_nominal": n_nominal,
            "byzantine_f": byz_f,
            "sybil_identities": sybil_n,
            "byzantine_total": byz_total,
            "honest_clients": len(honest_indices),
            "client_roles": list(client_roles),
            "wan_active_clients": active,
            "honest_active": honest_active,
            "honest_used": honest_used,
            "byz_active": byz_active,
            "byz_used": byz_used,
            "honest_participation": round(honest_participation, 6),
            "honest_aggregation_retention": round(honest_aggregation_retention, 6),
            "byz_included": byz_used,
            "wan_delay_seconds": round(delay, 6) if (wan_latency > 0 or wan_bw > 0) else 0.0,
            "secagg": secagg_stats,
            "secagg_bytes_total": int(
                secagg_stats.get("bytes_payload", 0)
                + secagg_stats.get("bytes_handshake", 0)
                + sum(v.numel() for v in client_states[0].values()) * 4
            ),
        })

        if verbose:
            print(
                f"  seed={seed} {algo_name} {attack} round {r+1}/{rounds} "
                f"val={val['nats_per_token']:.6f} drift={drift:.4g}",
                flush=True,
            )

    fed_val = base.evaluate(global_model, val_w, int(cfg["batch_size"]), device, bytes_dev)
    elapsed = time.time() - t0
    params = sum(p.numel() for p in global_model.parameters())
    if secagg_stats.get("mode") == "native_secagg":
        comm_mb = sum(int(m.get("secagg_bytes_total", 0)) for m in round_metrics) / 1e6
    else:
        comm_mb = params * 4 * (n_participants + 1) * rounds / 1e6
    honest_parts = [float(m["honest_participation"]) for m in round_metrics]
    retention_parts = [float(m["honest_aggregation_retention"]) for m in round_metrics]
    byz_included_parts = [int(m["byz_included"]) for m in round_metrics]
    if dp_plan is not None:
        dp_meta["executed_optimizer_steps"] = int(dp_executed_steps)
        dp_meta["empty_steps"] = int(
            sum(int(p.steps) for p in dp_plan.clients) - int(dp_executed_steps)
        )
    return {
            "provenance": _provenance(cfg),
            "config": {
                **cfg,
                "dp_sigma_effective": dp_sigma_effective,
                "dp_clip": dp_clip,
                "dp_epsilon": dp_epsilon,
                "dp_mode": dp_mode,
                "dp_noise_multiplier": dp_noise_multiplier,
                "dp_delta": dp_delta,
                "dp_batch_size": dp_batch_size,
                "dp_sample_rate": dp_sample_rate,
                "dp_grad_chunk_size": dp_chunk,
                "dp_max_order": dp_max_order,
                "dp_epsilon_effective": dp_meta.get("epsilon"),
                "algorithm_requested": algo_name,
                "mu": mu,
                "effective_aggregation": effective_agg,
                "aggregator": effective_agg,
                "bft_protection": bool(bft_requested),
                "n_clients": n_nominal,
                "n_participants": n_participants,
                "byzantine_f": byz_f,
                "sybil_identities": sybil_n,
                "byzantine_total": byz_total,
                "honest_clients": len(honest_indices),
                "client_roles": list(client_roles),
                "byzantine_clients": byz_f,
                "sybil_clients": sybil_n,
                "gaussian_sigma": float(cfg.get("gaussian_sigma", 0.01)),
                "alie_scale": float(cfg.get("alie_scale", 1.0)),
                "alie_target": str(cfg.get("alie_target", "global")),
                "secagg_mode": secagg_mode,
                "secagg_dropout_rate": float(cfg.get("secagg_dropout_rate", 0.0)),
                "secagg_max_attempts": int(cfg.get("secagg_max_attempts", 5)),
            },
            "byz_summary": {
                "n_clients": n_nominal,
                "n_participants": n_participants,
                "byzantine_f": byz_f,
                "sybil_identities": sybil_n,
                "byzantine_total": byz_total,
                "honest_clients": len(honest_indices),
                "client_roles": list(client_roles),
                "honest_participation_mean": round(sum(honest_parts) / max(1, len(honest_parts)), 6),
                "honest_participation_min": round(min(honest_parts), 6) if honest_parts else 0.0,
                "honest_aggregation_retention_mean": round(
                    sum(retention_parts) / max(1, len(retention_parts)), 6
                ),
                "honest_aggregation_retention_min": round(min(retention_parts), 6) if retention_parts else 0.0,
                "byz_included_mean": round(sum(byz_included_parts) / max(1, len(byz_included_parts)), 6),
                "byz_included_max": max(byz_included_parts) if byz_included_parts else 0,
            },
            "wan_active_clients": active,
            "wan_delay_seconds": round(delay, 6) if (wan_latency > 0 or wan_bw > 0) else 0.0,
            "centralized": {"val": central_val, "wall_seconds": round(central_time, 3)},
            "fedavg": {
                "val": fed_val,
                "wall_seconds": round(elapsed, 3),
                "round_metrics": round_metrics,
                "client_drift_mean": round(sum(drift_values) / max(1, len(drift_values)), 6),
                "client_drift_final": round(drift_values[-1], 6) if drift_values else 0.0,
                "communication_mb": round(comm_mb, 3),
                "parameters": params,
            },
            "dp": dp_meta,
            "delta": round(fed_val["nats_per_token"] - central_val["nats_per_token"], 6),
            "is_product_claim": False,
            "is_federated_deployment": False,
            "limits": [
                "Toy single-process simulation; not a product FL/WAN deployment.",
                "Same-process clients, no network/transport/security/privacy.",
                (
                    "DP limit: no DP noise or accounting (dp-mode=none)."
                    if dp_mode == "none"
                    else (
                        "DP limit: non-accounting Gaussian update noise; not formal DP, "
                        "no epsilon guarantee, and the legacy sigma heuristic is not "
                        "composed over rounds/steps."
                        if dp_mode == "update-noise"
                        else (
                            "DP limit: mechanism-level sampled-Gaussian RDP under the stated "
                            "assumptions (FedAvg-only, attack=none, dropout=0, Poisson q, "
                            "reported steps); not a product/deployment guarantee."
                        )
                    )
                ),
                "SCAFFOLD is a control-variate approximation; FedNova uses data-size weights.",
                "Multi-Krum/coordinate-median/trimmed-mean are synchronous toy weight-space rules; "
                "not a full BFT proof, and none provides Sybil resistance or a robustness guarantee.",
                "Sybil identities are extra cloned Byzantine participants appended after the nominal "
                "clients; they are not honest clients and are not a Sybil-resistance proof.",
                "Attacks (label-flip/scale/sign-flip/gaussian/alie) are toy poisoning rules; "
                "alie is adaptive within a round from honest updates but is not an adversary-model proof.",
                "Native secure aggregation is a single-process protocol skeleton: "
                "abort-and-retry dropout, no malicious-client defense, no DP by itself.",
            ],
        }


def scaffold_controls(algo: str) -> bool:
    return algo == "scaffold"


def main() -> int:
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("--seed", type=int, default=42)
    p.add_argument("--method", default="fedavg")
    p.add_argument("--attack", default="none", choices=ATTACKS)
    p.add_argument("--alpha", type=float, default=1.0)
    p.add_argument("--rounds", type=int, default=10)
    p.add_argument("--central-epochs", type=int, default=6)
    p.add_argument("--clients", type=int, default=3)
    p.add_argument("--local-epochs", type=int, default=1)
    p.add_argument("--batch-size", type=int, default=32)
    p.add_argument("--lr", type=float, default=1e-3)
    p.add_argument("--weight-decay", type=float, default=0.01)
    p.add_argument("--seq-len", type=int, default=128)
    p.add_argument("--d-model", type=int, default=224)
    p.add_argument("--n-layers", type=int, default=5)
    p.add_argument("--n-heads", type=int, default=4)
    p.add_argument("--ffn-dim", type=int, default=768)
    p.add_argument("--dropout", type=float, default=0.0)
    p.add_argument("--val-fraction", type=float, default=0.1)
    p.add_argument("--data-limit", type=int, default=None,
                   help="Limit the number of training windows (smoke/CI).")
    p.add_argument("--equal-clients", action="store_true",
                   help="Use equal client shards instead of Dirichlet counts.")
    p.add_argument("--label-flip-frac", type=float, default=0.2)
    p.add_argument("--scale", type=float, default=5.0)
    p.add_argument("--gaussian-sigma", type=float, default=0.01,
                   help="Gaussian attack: per-element noise std relative to the "
                        "Byzantine update's RMS (must be > 0 for --attack=gaussian).")
    p.add_argument("--alie-scale", type=float, default=1.0,
                   help="ALIE-style attack scale (multiples of the honest-update "
                        "std along the adaptive direction).")
    p.add_argument("--alie-target", choices=["global", "initial"], default="global",
                   help="ALIE target: global pulls away from the current honest "
                        "median (default); initial pulls toward the initialization.")
    p.add_argument("--byzantine-f", type=int, default=None,
                   help="Number of Byzantine clients among the nominal n clients "
                        "(indices 0..f-1). Supersedes --byzantine-clients when set.")
    p.add_argument("--sybil-identities", type=int, default=None,
                   help="Extra cloned/colluding client IDs appended after the "
                        "nominal clients; they are Byzantine and included in the "
                        "Byzantine set. Supersedes --sybil-clients when set.")
    p.add_argument("--byzantine-clients", type=int, default=1,
                   help="Deprecated alias for --byzantine-f (default 1).")
    p.add_argument("--sybil-clients", type=int, default=0,
                   help="Deprecated alias for --sybil-identities (default 0). "
                        "Sybil identities are extra Byzantine participants, not "
                        "honest clients.")
    p.add_argument("--aggregator", choices=supported_aggregators(), default=None,
                   help="Aggregation rule: fedavg (baseline/no-BFT), fednova, "
                        "multi-krum, coordinate-median, trimmed-mean. "
                        "Default: legacy method/BFT switch behavior.")
    p.add_argument("--bft-protection", action="store_true")
    p.add_argument("--device", choices=["auto", "cpu", "cuda"], default="auto")
    p.add_argument("--threads", type=int, default=1)
    p.add_argument(
        "--secagg-mode",
        choices=["none", "toy", "native_secagg", "flower_secagg"],
        default="toy",
        help="Secure aggregation path for single runs: toy (default; pairwise-mask "
             "baseline), native_secagg (single-process protocol skeleton; FedAvg only, "
             "abort-and-retry dropout), none (no masking), or flower_secagg "
             "(not implemented; raises). The matrix runner defaults to none to preserve "
             "the 63-run baseline.",
    )
    p.add_argument("--secagg-dropout-rate", type=float, default=0.0,
                   help="Per-client per-attempt mid-round dropout rate for native_secagg.")
    p.add_argument("--secagg-max-attempts", type=int, default=5,
                       help="Abort-and-retry budget for native_secagg rounds.")
    p.add_argument(
        "--dp-mode",
        choices=["none", "update-noise", "dp-sgd"],
        default=None,
        help="Differential-privacy mode. If omitted: update-noise when legacy "
             "--dp-sigma/--dp-clip/--dp-epsilon is set, otherwise none. "
             "update-noise: legacy non-accounting Gaussian noise added to the "
             "per-client update (epsilon is not a DP guarantee). dp-sgd: "
             "per-example clipping, Gaussian noise on the clipped sum, and a "
             "sampling-aware RDP accountant; FedAvg-only, attack=none, dropout=0.",
    )
    p.add_argument(
        "--dp-noise-multiplier",
        type=float,
        default=None,
        help="DP-SGD noise multiplier sigma (noise std / clip norm). "
             "For dp-sgd this is the sigma in the accountant; for update-noise "
             "it is the legacy update-noise std. If omitted, --dp-sigma is used.",
    )
    p.add_argument(
        "--dp-sigma",
        type=float,
        default=0.0,
        help="Deprecated alias for --dp-noise-multiplier (legacy update-noise std).",
    )
    p.add_argument(
        "--dp-clip",
        type=float,
        default=0.0,
        help="Clip norm C. In update-noise mode: per-client update L2 clip "
             "(legacy). In dp-sgd mode: per-example gradient L2 clip (required).",
    )
    p.add_argument(
        "--dp-epsilon",
        type=float,
        default=0.0,
        help="Target epsilon. In dp-sgd mode, solves for sigma from the "
             "sampling-aware accountant (or checks the supplied sigma). In "
             "update-noise mode, the legacy single-mechanism sigma heuristic "
             "(requires --dp-clip > 0); not a DP guarantee.",
    )
    p.add_argument("--dp-delta", type=float, default=1e-5,
                   help="DP delta for dp-sgd accounting / the legacy epsilon heuristic.")
    p.add_argument("--dp-batch-size", type=int, default=None,
                   help="dp-sgd local minibatch size; defaults to --batch-size. "
                        "Poisson sampling probability is batch_size / N per client.")
    p.add_argument("--dp-sample-rate", type=float, default=None,
                   help="Optional dp-sgd Poisson sampling-rate override q in (0,1]. "
                        "If set, it overrides --dp-batch-size for sampling and "
                        "steps_per_epoch = max(1, ceil(1/q)).")
    p.add_argument("--dp-grad-chunk-size", type=int, default=8,
                   help="dp-sgd per-example gradient chunk size (memory/perf).")
    p.add_argument("--dp-max-order", type=int, default=256,
                   help="dp-sgd accountant max integer RDP order (default 256).")
    p.add_argument("--out", type=Path, default=None)
    args = p.parse_args()
    if args.dp_mode is None:
        if (args.dp_noise_multiplier is not None
                or float(args.dp_sigma or 0.0) > 0.0
                or float(args.dp_clip or 0.0) > 0.0
                or float(args.dp_epsilon or 0.0) > 0.0):
            args.dp_mode = "update-noise"
        else:
            args.dp_mode = "none"
    cfg = vars(args)
    cfg["device"] = "cuda" if cfg["device"] == "cuda" or (
        cfg["device"] == "auto" and torch.cuda.is_available()
    ) else "cpu"
    out = cfg.pop("out", None)
    result = run_config(cfg)
    text = json.dumps(result, indent=2)
    if out is not None:
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(text + "\n", encoding="utf-8")
    else:
        print(text)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())