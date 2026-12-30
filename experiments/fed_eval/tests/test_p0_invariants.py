"""P0 correctness invariants for the FedAvg variant harness.

These tests are intentionally small: they check algebraic identities, not
accuracy. If an invariant fails, fix the implementation before using the
63-run/sweep results to compare algorithms.
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest
import torch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import fed_eval  # noqa: E402


BASE = {
    "seed": 42,
    "method": "fedavg",
    "attack": "none",
    "rounds": 2,
    "alpha": 1.0,
    "clients": 3,
    "central_epochs": 1,
    "local_epochs": 1,
    "batch_size": 32,
    "lr": 1e-3,
    "weight_decay": 0.01,
    "seq_len": 64,
    "d_model": 64,
    "n_layers": 2,
    "n_heads": 4,
    "ffn_dim": 128,
    "dropout": 0.0,
    "val_fraction": 0.1,
    "label_flip_frac": 0.2,
    "scale": 5.0,
    "byzantine_clients": 1,
    "bft_protection": False,
    "device": "cpu",
    "threads": 2,
    "data_limit": None,
    "equal_clients": False,
}


def run(**overrides):
    cfg = dict(BASE)
    cfg.update(overrides)
    return fed_eval.run_config(cfg)


def fed_val(result):
    return float(result["fedavg"]["val"]["nats_per_token"])


def test_fedprox_mu0_matches_fedavg():
    """The proximal term must be a no-op when mu=0."""
    base = dict(rounds=2)
    ref = run(method="fedavg", **base)
    test = run(method="fedprox:0", **base)
    assert fed_val(test) == pytest.approx(fed_val(ref), abs=1e-6)


def test_scaffold_zero_controls_first_round_matches_fedavg():
    """With zero controls and one round, SCAFFOLD must reduce to FedAvg."""
    base = dict(rounds=1)
    ref = run(method="fedavg", **base)
    test = run(method="scaffold", **base)
    assert fed_val(test) == pytest.approx(fed_val(ref), abs=1e-6)


def test_multi_krum_f0_matches_fedavg():
    """With f=0, Multi-Krum must aggregate every client, like FedAvg."""
    base = dict(rounds=2, byzantine_clients=0)
    ref = run(method="fedavg", **base)
    test = run(method="multi-krum", **base)
    assert fed_val(test) == pytest.approx(fed_val(ref), abs=1e-6)


def test_fednova_equal_shards_matches_fedavg():
    """FedNova with equal client sizes must equal FedAvg."""
    base = dict(rounds=2, data_limit=900, equal_clients=True)
    ref = run(method="fedavg", **base)
    test = run(method="fednova", **base)
    assert fed_val(test) == pytest.approx(fed_val(ref), abs=1e-6)


def test_scaffold_iid_stays_near_fedavg():
    """SCAFFOLD should not blow up on IID/equal shards over several rounds."""
    base = dict(rounds=3, alpha=0.0, data_limit=900, equal_clients=True)
    ref = run(method="fedavg", **base)
    test = run(method="scaffold", **base)
    assert abs(fed_val(test) - fed_val(ref)) < 0.5


def test_multi_krum_select_excludes_byzantine():
    """Synthetic Krum: three close honest models and one far outlier."""
    honest = [
        {"w": torch.tensor([0.0, 0.0])},
        {"w": torch.tensor([0.1, 0.0])},
        {"w": torch.tensor([0.0, 0.1])},
    ]
    byzantine = {"w": torch.tensor([100.0, 100.0])}
    selected = fed_eval.multi_krum_select(honest + [byzantine], f=1)
    assert set(selected) == {0, 1, 2}


def test_same_seed_is_deterministic():
    """Repeated runs with the same seed/config must match."""
    cfg = dict(rounds=1, data_limit=900, equal_clients=True)
    first = run(method="fedavg", **cfg)
    second = run(method="fedavg", **cfg)
    assert first["centralized"]["val"]["nats_per_token"] == pytest.approx(
        second["centralized"]["val"]["nats_per_token"], abs=1e-6
    )
    assert fed_val(first) == pytest.approx(fed_val(second), abs=1e-6)