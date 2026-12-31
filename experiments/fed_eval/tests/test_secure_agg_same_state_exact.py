"""Exact same-state secure aggregation test.

Fixed client states, pairwise toy masks, plain vs secure FedAvg on the identical
inputs. This is the aggregation-level exactness gate; it is not an SMPC/DP/BFT
proof and does not cover training nondeterminism.
"""

from __future__ import annotations

import copy
import sys
from pathlib import Path

import pytest
import torch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import fed_eval  # noqa: E402


@pytest.mark.parametrize("clients", [2, 3, 4, 5])
def test_secure_aggregation_exact_same_state(clients: int) -> None:
    torch.manual_seed(123)
    states = [
        {"w": torch.randn(8, 4), "b": torch.randn(4), "num_batches_tracked": torch.tensor(3)}
        for _ in range(clients)
    ]
    plain_avg = fed_eval.average_states(states)

    masked = copy.deepcopy(states)
    masks = fed_eval.secure_agg_masks(masked, seed=7, r=0)
    for c in range(clients):
        for k in states[c]:
            masked[c][k] = masked[c][k] + masks[c][k]

    # Mask sums must be exactly zero in the test's deterministic construction.
    for c in range(clients):
        for k in states[c]:
            total = sum(masks[i][k] for i in range(clients))
            assert torch.equal(total, torch.zeros_like(total)), (clients, c, k)

    secure_avg = fed_eval.average_states(masked)
    # Bitwise equality is not guaranteed by finite-precision weighted averaging;
    # the same-state gate is exact mask cancellation plus tight numerical equality.
    for k in plain_avg:
        assert torch.allclose(plain_avg[k], secure_avg[k], rtol=0.0, atol=1e-6), (clients, k)