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
import json
import math
import random
import sys
import time
from pathlib import Path
from typing import Any

import torch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "small_model_metrics"))
import train_small_lm as base  # noqa: E402


METHODS = ["fedavg", "fedprox:0.01", "fedprox:0.1", "fedprox:1.0", "scaffold", "fednova", "multi-krum"]
ATTACKS = ["none", "label-flip", "scale"]


def parse_method(name: str) -> tuple[str, float]:
    if name.startswith("fedprox:"):
        return "fedprox", float(name.split(":", 1)[1])
    return name, 0.0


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


def run_config(cfg: dict[str, Any]) -> dict[str, Any]:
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
    if attack != "none" and bft_requested:
        effective_agg = "multi-krum"
    else:
        effective_agg = algo_name if algo_name in {"fednova", "multi-krum"} else "fedavg"
    # Multi-Krum is the BFT-protected aggregation; FedAvg under attack with
    # bft_protection=true is therefore also evaluated with Multi-Krum.
    if algo_name == "multi-krum":
        effective_agg = "multi-krum"
    if attack != "none" and bft_requested and algo_name != "multi-krum":
        effective_agg = "multi-krum"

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
    client_windows = partition_clients(
        train_w, clients, alpha, seed, equal=bool(cfg.get("equal_clients", False))
    )
    byz_f = int(cfg.get("byzantine_clients", 1))
    sybil_n = int(cfg.get("sybil_clients", 0))
    if sybil_n > 0:
        if sybil_n >= clients:
            raise ValueError("sybil_clients must be smaller than clients")
        # Fake identities: duplicate client 0's shard on the last sybil_n slots.
        for c in range(clients - sybil_n, clients):
            client_windows[c] = client_windows[0]
        byz_f = max(byz_f, sybil_n)
    if byz_f >= clients:
        raise ValueError("byzantine_clients must be smaller than clients")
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
        for _ in range(clients)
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
            for _ in range(clients)
        ]

    round_metrics: list[dict[str, Any]] = []
    drift_values: list[float] = []
    t_fed = time.time()
    for r in range(rounds):
        round_attack = attack
        if cfg.get("adaptive_attack") and attack != "none":
            round_attack = "label-flip" if r % 2 == 0 else "scale"
        global_before = {k: v.detach().clone() for k, v in global_model.state_dict().items()}
        client_states: list[dict[str, torch.Tensor]] = []
        client_losses: list[dict[str, Any]] = []
        for c in range(clients):
            client_models[c].load_state_dict(global_model.state_dict())
            windows_c = client_windows[c]
            if round_attack == "label-flip" and c < byz_f:
                windows_c = corrupt_labels(
                    windows_c, frac=float(cfg.get("label_flip_frac", 0.2)),
                    seed=seed * 100003 + r * 101 + c, vocab=tokenizer.vocab_size,
                )
            train_local(
                client_models[c], windows_c, global_model, client_opts[c],
                epochs=int(cfg.get("local_epochs", 1)), lr=float(cfg["lr"]),
                device=device, batch_size=int(cfg["batch_size"]), algo=algo_name, mu=mu,
                global_c=global_c, client_c=client_cs[c] if scaffold_controls(algo_name) else None,
                corr_scale=float(cfg.get("scaffold_corr_scale", 0.003)),
            )
            state_c = {k: v.detach().clone() for k, v in client_models[c].state_dict().items()}
            if round_attack == "scale" and c < byz_f:
                scale = float(cfg.get("scale", 5.0))
                for k in state_c:
                    state_c[k] = global_before[k] + scale * (state_c[k] - global_before[k])
                client_models[c].load_state_dict(state_c)
            client_states.append(state_c)
            client_losses.append({
                "client": c, "windows": len(windows_c),
                "loss": None,
            })
        # Per-client losses are reported from the local train function below;
        # recompute the final client loss on its own shard for metrics.
        for c, cw in enumerate(client_windows):
            if round_attack == "label-flip" and c < byz_f:
                cw = corrupt_labels(
                    cw, frac=float(cfg.get("label_flip_frac", 0.2)),
                    seed=seed * 100003 + r * 101 + c, vocab=tokenizer.vocab_size,
                )
            m = base.evaluate(client_models[c], cw, int(cfg["batch_size"]), device, bytes_dev)
            client_losses[c]["loss"] = m["nats_per_token"]

        dp_clip = float(cfg.get("dp_clip", 0.0))
        dp_epsilon = float(cfg.get("dp_epsilon", 0.0))
        dp_delta = float(cfg.get("dp_delta", 1e-5))
        dp_sigma = float(cfg.get("dp_sigma", 0.0))
        if dp_epsilon > 0 and dp_clip > 0:
            # Gaussian-mechanism approximation for a clipped per-client update.
            dp_sigma = dp_clip * math.sqrt(2.0 * math.log(1.25 / dp_delta)) / dp_epsilon
        if dp_clip > 0:
            for c in range(clients):
                flat = torch.cat([client_states[c][k].reshape(-1) for k in client_states[c]])
                norm = flat.norm()
                if norm > dp_clip:
                    scale = dp_clip / norm
                    for k in client_states[c]:
                        client_states[c][k] = client_states[c][k] * scale
        if dp_sigma > 0:
            for c in range(clients):
                for k in client_states[c]:
                    client_states[c][k] = client_states[c][k] + torch.randn_like(client_states[c][k]) * dp_sigma

        if algo_name == "scaffold" and client_cs is not None:
            # Update controls once per round, after all clients train. Updating
            # inside the client loop would contaminate later clients in the round.
            for c in range(clients):
                for k in client_cs[c]:
                    client_cs[c][k] += global_before[k] - client_states[c][k]
            for k in global_c:  # type: ignore[index]
                global_c[k] = torch.stack([client_cs[i][k] for i in range(clients)]).mean(dim=0)

        wan_latency = float(cfg.get("wan_latency_ms", 0.0)) / 1000.0
        wan_bw = float(cfg.get("wan_bandwidth_mbps", 0.0))
        wan_loss = float(cfg.get("wan_loss", 0.0))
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
        native_mode = secagg_mode == "native_secagg"
        aggregated: dict[str, torch.Tensor] | None = None
        secagg_stats: dict[str, Any] = (
            {"mode": secagg_mode} if secagg_mode != "none" else {}
        )
        delay = 0.0
        active = list(range(clients))

        if native_mode and wan_loss > 0:
            # WAN-excluded clients never register in native mode: they are dropped
            # before any mask exists, so the aggregate is the plaintext mean over
            # the clients that complete the round.
            active = [c for c in range(clients) if torch.rand(()) >= wan_loss]
            if not active:
                active = [int(torch.randint(0, clients, (1,)).item())]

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

                drop_before = [c for c in range(clients) if c not in set(active)]
                result = native_secagg_aggregate(
                    [client_states[c] for c in range(clients)],
                    round_id=r,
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
                for c in range(clients):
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
                active = [c for c in range(clients) if torch.rand(()) >= wan_loss]
                if not active:
                    active = [int(torch.randint(0, clients, (1,)).item())]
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

        selected_idx: list[int] = []
        if aggregated is not None:
            avg = aggregated
        else:
            if effective_agg == "multi-krum":
                selected_idx = multi_krum_select([client_states[c] for c in active], f=min(byz_f, len(active) - 1))
                weights = [1.0 / len(selected_idx) if c in selected_idx else 0.0 for c in active]
            elif effective_agg == "fednova":
                weights = [len(client_windows[c]) / len(train_w) for c in active]
            else:
                weights = [1.0 / len(active)] * len(active)
            avg = average_states([client_states[c] for c in active], weights)
        global_model.load_state_dict(avg)
        val = base.evaluate(global_model, val_w, int(cfg["batch_size"]), device, bytes_dev)
        drift = sum(state_distance(global_before, client_states[c]) for c in active) / max(1, len(active))
        drift_values.append(drift)
        round_metrics.append({
            "round": r + 1, "val": val, "clients": client_losses,
            "client_drift_norm": drift, "aggregation": effective_agg,
            "multi_krum_selected": selected_idx,
            "wan_active_clients": active,
            "wan_delay_seconds": round(delay, 6) if (wan_latency > 0 or wan_bw > 0) else 0.0,
            "secagg": secagg_stats,
            "secagg_bytes_total": int(
                secagg_stats.get("bytes_payload", 0)
                + secagg_stats.get("bytes_handshake", 0)
                + sum(v.numel() for v in client_states[0].values()) * 4
            ),
        })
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
        comm_mb = params * 4 * (clients + 1) * rounds / 1e6
    return {
        "config": {
            **cfg,
            "dp_sigma_effective": dp_sigma,
            "dp_clip": dp_clip,
            "dp_epsilon": dp_epsilon,
            "algorithm_requested": algo_name,
            "mu": mu,
            "effective_aggregation": effective_agg,
            "bft_protection": bool(bft_requested),
            "byzantine_clients": byz_f,
            "sybil_clients": sybil_n,
            "secagg_mode": secagg_mode,
            "secagg_dropout_rate": float(cfg.get("secagg_dropout_rate", 0.0)),
            "secagg_max_attempts": int(cfg.get("secagg_max_attempts", 5)),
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
        "delta": round(fed_val["nats_per_token"] - central_val["nats_per_token"], 6),
        "is_product_claim": False,
        "is_federated_deployment": False,
        "limits": [
            "Toy single-process simulation; not a product FL/WAN deployment.",
            "Same-process clients, no network/transport/security/privacy.",
            "No secure aggregation, differential privacy, or robustness guarantees.",
            "SCAFFOLD is a control-variate approximation; FedNova uses data-size weights.",
            "Multi-Krum is synchronous weight-space Krum with f=1; not a full BFT proof.",
            "Native secure aggregation is a single-process protocol skeleton: "
            "abort-and-retry dropout, no malicious-client defense, no DP.",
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
    p.add_argument("--label-flip-frac", type=float, default=0.2)
    p.add_argument("--scale", type=float, default=5.0)
    p.add_argument("--byzantine-clients", type=int, default=1)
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
    p.add_argument("--out", type=Path, default=None)
    args = p.parse_args()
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