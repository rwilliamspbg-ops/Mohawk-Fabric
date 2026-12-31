"""Deterministic secure-vs-plain FedAvg aggregation comparison.

Runs the real run_config twice on the same tiny fixed data/model/seed, once with
toy pairwise secure aggregation and once without, then compares every FedAvg
round and the final validation value. This tests the aggregation path, not a
secure-multiparty computation or privacy proof.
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
    "alpha": 1.0,
    "method": "fedavg",
    "attack": "none",
    "rounds": 2,
    "clients": 3,
    "central_epochs": 1,
    "local_epochs": 1,
    "batch_size": 16,
    "lr": 0.01,
    "weight_decay": 0.0,
    "seq_len": 32,
    "d_model": 32,
    "n_layers": 1,
    "n_heads": 2,
    "ffn_dim": 64,
    "dropout": 0.0,
    "val_fraction": 0.1,
    "threads": 1,
    "device": "cpu",
    "data_limit": 256,
    "secure_agg": False,
}


def _close(a: float, b: float) -> bool:
    return abs(float(a) - float(b)) <= 1e-6


def test_secure_aggregation_deterministic_end_to_end() -> None:
    torch.manual_seed(BASE["seed"])
    plain = fed_eval.run_config({**BASE, "secure_agg": False})
    torch.manual_seed(BASE["seed"])
    secure = fed_eval.run_config({**BASE, "secure_agg": True})

    assert secure["config"]["effective_aggregation"] == "fedavg"
    plain_final = plain["fedavg"]["val"]["nats_per_token"]
    secure_final = secure["fedavg"]["val"]["nats_per_token"]
    max_diff = abs(float(plain_final) - float(secure_final))
    # The toy mask sum is zero in exact arithmetic; finite-precision summation
    # can leave a tiny aggregation-order difference. Compare deterministically
    # at a small tolerance and report the max delta rather than hiding it.
    assert max_diff <= 1e-3, max_diff

    assert len(plain["fedavg"]["round_metrics"]) == len(secure["fedavg"]["round_metrics"])
    round_diffs = []
    for rp, rs in zip(plain["fedavg"]["round_metrics"], secure["fedavg"]["round_metrics"]):
        d = abs(float(rp["val"]["nats_per_token"]) - float(rs["val"]["nats_per_token"]))
        round_diffs.append(d)
        assert d <= 1e-3, d
    print(f"secure/plain final delta={max_diff:.3e} max_round_delta={max(round_diffs):.3e}")