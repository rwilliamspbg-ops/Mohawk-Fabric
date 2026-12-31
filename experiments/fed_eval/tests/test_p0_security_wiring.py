"""P0 hardening: attack wiring, no-BFT matrix, and bounded secure-vs-plain residual.

These tests cover harness wiring and regression bounds, not security proofs:

* attacks must be applied to *every* Byzantine client, not just client 0;
* the no-BFT runner matrix must keep non-Multi-Krum attack rows on the
  vulnerable aggregation while Multi-Krum stays robust;
* the toy pairwise-masked path must match plain FedAvg end to end within an
  explicit bound on a fixed tiny config (full-run residual includes RNG-stream
  divergence from mask generation, see CLAIM_BOUNDARY.md).

The exact mask-algebra gate is ``test_secure_agg_same_state_exact.py``; this
file deliberately does not claim bit-identical full runs.
"""

from __future__ import annotations

import contextlib
import io
import json
import subprocess
import sys
from pathlib import Path
from unittest import mock

import pytest
import torch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import fed_eval  # noqa: E402
import robust_aggregation  # noqa: E402

TINY = {
    "seed": 42,
    "alpha": 1.0,
    "method": "fedavg",
    "attack": "none",
    "rounds": 2,
    "clients": 5,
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
    "byzantine_clients": 0,
    "label_flip_frac": 0.2,
    "scale": 5.0,
    "bft_protection": False,
    "equal_clients": False,
}


def _run(cfg: dict) -> dict:
    """Run a config with harness progress output suppressed."""
    buffer = io.StringIO()
    with contextlib.redirect_stdout(buffer):
        return fed_eval.run_config(cfg)


class _Capture:
    """Records per-client training windows/states and the pre-aggregation states."""

    def __init__(self, clients: int, rounds: int) -> None:
        self.clients = clients
        self.rounds = rounds
        self.calls = 0
        self.windows: dict[tuple[int, int], torch.Tensor] = {}
        self.global_states: dict[tuple[int, int], dict] = {}
        self.post_states: dict[tuple[int, int], dict] = {}
        self.corrupted: dict[int, tuple[int, float]] = {}
        self.inputs: list[list[dict]] = []

    def train(self, orig):
        def wrapped(*args, **kwargs):
            model = args[0]
            windows = args[1]
            r, c = divmod(self.calls, self.clients)
            self.windows[(r, c)] = windows
            # Every client loads the global state at the start of its round, so
            # this is the pre-round global state used by the scale attack.
            self.global_states[(r, c)] = {
                k: v.detach().clone() for k, v in model.state_dict().items()
            }
            loss, updates = orig(*args, **kwargs)
            self.post_states[(r, c)] = {
                k: v.detach().clone() for k, v in model.state_dict().items()
            }
            self.calls += 1
            return loss, updates

        return wrapped

    def average(self, orig):
        def wrapped(states, weights=None):
            r = len(self.inputs)
            self.inputs.append(
                [{k: v.detach().clone() for k, v in s.items()} for s in states]
            )
            return orig(states, weights)

        return wrapped

    def corrupt(self, orig):
        def wrapped(windows, frac, seed, vocab):
            out = orig(windows, frac, seed, vocab)
            self.corrupted[id(out)] = (int(seed), float(frac))
            return out

        return wrapped


def _capture_run(cfg: dict) -> tuple[dict, _Capture]:
    capture = _Capture(int(cfg["clients"]), int(cfg["rounds"]))
    with mock.patch.object(
        fed_eval, "train_local", capture.train(fed_eval.train_local)
    ), mock.patch.object(
        robust_aggregation, "_average", capture.average(robust_aggregation._average)
    ), mock.patch.object(
        fed_eval, "corrupt_labels", capture.corrupt(fed_eval.corrupt_labels)
    ):
        result = _run(cfg)
    return result, capture


@pytest.mark.parametrize("attack", ["label-flip", "scale"])
@pytest.mark.parametrize("byz_f", [1, 2, 3])
def test_attacks_apply_to_every_byzantine_client(attack: str, byz_f: int) -> None:
    """Every Byzantine client must receive the attack each round.

    label-flip: the exact per-(round, client) corruption seed is checked.
    scale: that client's pre-aggregation update must equal
    ``global + scale * (local_update - global)``.
    """
    clients, rounds = 5, 2
    cfg = {
        **TINY,
        "clients": clients,
        "rounds": rounds,
        "byzantine_clients": byz_f,
        "attack": attack,
        "bft_protection": False,
    }
    result, cap = _capture_run(cfg)
    assert "error" not in result, result.get("error")
    assert cap.calls == rounds * clients
    assert len(cap.inputs) == rounds

    for r in range(rounds):
        for c in range(clients):
            key = (r, c)
            assert key in cap.windows and key in cap.post_states
            if c < byz_f:
                if attack == "label-flip":
                    assert id(cap.windows[key]) in cap.corrupted, (r, c)
                    seed, frac = cap.corrupted[id(cap.windows[key])]
                    assert seed == cfg["seed"] * 100003 + r * 101 + c
                    assert frac == pytest.approx(0.2)
                else:
                    expected = {
                        k: cap.global_states[key][k] + cfg["scale"]
                        * (cap.post_states[key][k] - cap.global_states[key][k])
                        for k in cap.post_states[key]
                    }
                    for k in expected:
                        assert torch.allclose(
                            cap.inputs[r][c][k], expected[k], rtol=0.0, atol=1e-6
                        ), (attack, r, c, k)
            else:
                if attack == "label-flip":
                    assert id(cap.windows[key]) not in cap.corrupted, (r, c)
                else:
                    for k in cap.post_states[key]:
                        assert torch.allclose(
                            cap.inputs[r][c][k], cap.post_states[key][k],
                            rtol=0.0, atol=1e-6,
                        ), (attack, r, c, k)

    if attack == "label-flip":
        expected_seeds = {
            cfg["seed"] * 100003 + r * 101 + c
            for r in range(rounds)
            for c in range(byz_f)
        }
        observed_seeds = {
            seed for (rid, (seed, _frac)) in cap.corrupted.items() if rid in {
                id(cap.windows[(r, c)]) for r in range(rounds) for c in range(byz_f)
            }
        }
        assert observed_seeds == expected_seeds


@pytest.mark.parametrize("clients", [2, 3, 4, 5])
def test_secure_masks_are_non_vacuous(clients: int) -> None:
    """The toy mask path must perturb paired clients and still sum to zero."""
    torch.manual_seed(123)
    states = [{"w": torch.randn(8, 4), "b": torch.randn(4)} for _ in range(clients)]
    plain_avg = fed_eval.average_states(states)
    masks = fed_eval.secure_agg_masks(states, seed=7, r=0)
    pairs = [(c, c + 1) for c in range(0, clients - 1, 2)]

    for c in range(clients):
        for k in states[c]:
            total = sum(masks[i][k] for i in range(clients))
            assert torch.equal(total, torch.zeros_like(total)), (clients, c, k)

    for c, d in pairs:
        for k in states[c]:
            assert torch.any(masks[c][k] != 0), (clients, c, k)
            assert torch.any(masks[d][k] != 0), (clients, d, k)

    masked = [
        {k: states[c][k] + masks[c][k] for k in states[c]} for c in range(clients)
    ]
    for c, d in pairs:
        for k in states[c]:
            assert not torch.equal(masked[c][k], states[c][k]), (clients, c, k)
            assert not torch.equal(masked[d][k], states[d][k]), (clients, d, k)
    if clients % 2 == 1:
        # Toy limitation: the unpaired last client has an all-zero mask.
        for k in states[-1]:
            assert torch.count_nonzero(masks[-1][k]) == 0

    secure_avg = fed_eval.average_states(masked)
    for k in plain_avg:
        assert torch.allclose(plain_avg[k], secure_avg[k], rtol=0.0, atol=1e-6)


@pytest.mark.parametrize("clients", [3, 5])
def test_toy_mask_pairs_only_and_leaves_last_client_unmasked(clients: int) -> None:
    """Characterization of the toy construction: disjoint pairs, last client zero.

    The toy path pairs (0,1), (2,3), ... and leaves an odd-count last client
    with an all-zero mask. The aggregate still matches plain because the pairs
    cancel, but this is not a secure protocol and does not hide every client.
    """
    torch.manual_seed(5)
    states = [{"w": torch.randn(6), "b": torch.randn(2)} for _ in range(clients)]
    masks = fed_eval.secure_agg_masks(states, seed=11, r=0)
    pairs = [(c, c + 1) for c in range(0, clients - 1, 2)]
    for c, d in pairs:
        assert torch.any(masks[c]["w"] != 0)
        assert torch.any(masks[d]["w"] != 0)
    if clients % 2 == 1:
        assert torch.count_nonzero(masks[-1]["w"]) == 0


def test_secure_vs_plain_full_run_residual_bounded() -> None:
    """Bounded full-run residual on a fixed tiny config (3 seeds).

    The residual is a regression guard against accidental aggregation/routing
    changes. It is not bitwise equality: ``secure_agg_masks`` draws from the
    global RNG without a dedicated generator, so the RNG stream (and therefore
    later training batches) diverges after round 1. The exact aggregation gate
    lives in test_secure_agg_same_state_exact.py.
    """
    base = {
        "seed": 42,
        "alpha": 1.0,
        "method": "fedavg",
        "attack": "none",
        "rounds": 3,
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
        "byzantine_clients": 0,
    }
    bound = 2e-2
    per_seed: list[dict] = []
    max_final = 0.0
    max_round = 0.0
    max_round1 = 0.0
    for seed in (42, 43, 44):
        torch.manual_seed(seed)
        plain = _run({**base, "seed": seed, "secure_agg": False})
        torch.manual_seed(seed)
        secure = _run({**base, "seed": seed, "secure_agg": True})
        assert secure["config"]["effective_aggregation"] == "fedavg"
        plain_vals = [r["val"]["nats_per_token"] for r in plain["fedavg"]["round_metrics"]]
        secure_vals = [r["val"]["nats_per_token"] for r in secure["fedavg"]["round_metrics"]]
        assert len(plain_vals) == len(secure_vals) == base["rounds"]
        round_diffs = [abs(a - b) for a, b in zip(plain_vals, secure_vals)]
        final_diff = abs(
            plain["fedavg"]["val"]["nats_per_token"]
            - secure["fedavg"]["val"]["nats_per_token"]
        )
        max_round = max(max_round, max(round_diffs))
        max_final = max(max_final, final_diff)
        max_round1 = max(max_round1, round_diffs[0])
        per_seed.append(
            {
                "seed": seed,
                "final_abs_delta": final_diff,
                "max_round_abs_delta": max(round_diffs),
                "round1_abs_delta": round_diffs[0],
            }
        )

    assert max_final <= bound, (max_final, bound, per_seed)
    assert max_round <= bound, (max_round, bound, per_seed)
    # Round 1 must already agree: the divergence is RNG-stream driven, not a
    # first-round aggregation error. The tiny float32 run can differ by ~1e-7
    # across torch/CPU builds, so assert float noise, not bitwise equality.
    assert max_round1 <= 1e-6, (max_round1, per_seed)


def test_no_bft_matrix_smoke(tmp_path: Path) -> None:
    """Runner smoke: with BFT protection off, attack rows stay on FedAvg.

    Multi-Krum remains robust even when the global BFT switch is off because
    the method selects it itself. This is a wiring smoke, not a security claim.
    """
    repo = Path(__file__).resolve().parents[3]
    cmd = [
        sys.executable,
        str(repo / "experiments" / "fed_eval" / "run_fed_eval.py"),
        "--seeds", "42",
        "--methods", "fedavg,fednova,fedprox:0.1,scaffold,multi-krum",
        "--attacks", "none,label-flip,scale",
        "--alpha", "1.0",
        "--rounds", "2",
        "--clients", "4",
        "--central-epochs", "1",
        "--local-epochs", "1",
        "--batch-size", "16",
        "--lr", "0.01",
        "--weight-decay", "0.0",
        "--seq-len", "32",
        "--d-model", "32",
        "--n-layers", "1",
        "--n-heads", "2",
        "--ffn-dim", "64",
        "--dropout", "0.0",
        "--val-fraction", "0.1",
        "--byzantine-clients", "1",
        "--no-bft-protection",
        "--data-limit", "256",
        "--parallel", "2",
        "--threads", "1",
        "--device", "cpu",
        "--outdir", str(tmp_path),
    ]
    proc = subprocess.run(cmd, cwd=repo, capture_output=True, text=True, timeout=180)
    assert proc.returncode == 0, proc.stdout[-4000:] + proc.stderr[-4000:]
    payload = json.loads((tmp_path / "results.json").read_text(encoding="utf-8"))
    assert payload["failed"] == 0, payload["failed"]
    assert len(payload["configs"]) == 5 * 3 * 1

    for row in payload["configs"]:
        method = row["config"]["method"]
        attack = row["config"]["attack"]
        expected = "multi-krum" if method == "multi-krum" else (
            "fednova" if method == "fednova" else "fedavg"
        )
        assert row["config"]["effective_aggregation"] == expected, (
            method, attack, row["config"]["effective_aggregation"]
        )
        assert row["config"]["bft_protection"] is (method == "multi-krum")
        assert row["fedavg"]["round_metrics"]

    # The attack must actually change the FedAvg result, and the Multi-Krum row
    # must differ from the vulnerable FedAvg row for the same method/attack.
    vals = {
        (r["config"]["method"], r["config"]["attack"]): r["fedavg"]["val"]["nats_per_token"]
        for r in payload["configs"]
    }
    for method in ("fedavg", "fednova", "fedprox:0.1", "scaffold"):
        assert abs(vals[(method, "label-flip")] - vals[(method, "none")]) > 1e-6
        assert abs(vals[(method, "scale")] - vals[(method, "none")]) > 1e-6
    assert abs(vals[("fedavg", "label-flip")] - vals[("multi-krum", "label-flip")]) > 1e-6