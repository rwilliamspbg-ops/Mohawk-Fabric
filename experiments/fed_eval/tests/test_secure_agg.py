"""Secure aggregation mask unit test.

Checks the toy pairwise masking invariant: masks sum to zero across clients and
the FedAvg average of masked states equals the plain average on the same inputs.
This is a mask-algebra test, not a secure-multiparty computation proof.
"""

from __future__ import annotations

import copy
import sys
from pathlib import Path

import pytest
import torch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import fed_eval  # noqa: E402


@pytest.mark.parametrize("clients", [2, 3, 5])
def test_secure_masks_cancel_and_aggregate_matches_plain(clients: int) -> None:
    torch.manual_seed(0)
    states = [
        {"w": torch.randn(4, 3), "b": torch.randn(3)}
        for _ in range(clients)
    ]
    plain_avg = fed_eval.average_states(states)

    masked = copy.deepcopy(states)
    masks = fed_eval.secure_agg_masks(masked, seed=42, r=0)
    assert len(masks) == clients

    for c in range(clients):
        for k in states[c]:
            total = sum(masks[i][k] for i in range(clients))
            assert torch.allclose(total, torch.zeros_like(total), atol=1e-6)

    for c in range(clients):
        for k in states[c]:
            masked[c][k] = masked[c][k] + masks[c][k]

    masked_avg = fed_eval.average_states(masked)
    for k in plain_avg:
        assert torch.allclose(plain_avg[k], masked_avg[k], atol=1e-6)