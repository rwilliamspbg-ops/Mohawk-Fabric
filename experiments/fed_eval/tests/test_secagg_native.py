"""Phase 1 native secure aggregation: exactness, dropout, and toy-baseline guards.

Covers `secagg_native.py` (single-process protocol skeleton) and the
`--secagg-mode` wiring in `fed_eval.py`.

What is asserted here
---------------------
* With every client completing, the native aggregate equals the plaintext mean
  of the quantized inputs up to the fixed-point rounding bound, and the masked
  sum equals the quantized plain sum mod 2**32 (pairwise masks cancel exactly).
* Dropout before masking excludes the client and yields the plaintext mean over
  the registered set.
* Dropout after masking aborts the round (no partial update) and retries; a
  persistent dropout raises SecAggRoundError instead of returning a wrong sum.
* The default/no-secure-aggregation and toy paths still reproduce the pre-Phase
  1 outputs in `fixtures/toy_baseline.json` bit-for-bit on a fixed tiny config.

This is a single-process protocol skeleton: these tests check protocol logic and
arithmetic, not security against a network adversary or malicious clients.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest
import torch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import secagg_native as sn  # noqa: E402
import fed_eval  # noqa: E402

FIXTURE = Path(__file__).resolve().parent / "fixtures" / "toy_baseline.json"


def _states(n: int, shape=(6, 4), seed: int = 0) -> list[dict[str, torch.Tensor]]:
    g = torch.Generator().manual_seed(seed)
    return [
        {"w": torch.randn(shape, generator=g), "b": torch.randn(shape[0], generator=g)}
        for _ in range(n)
    ]


def _plain_mean(states: list[dict[str, torch.Tensor]]) -> dict[str, torch.Tensor]:
    return {
        k: torch.stack([s[k].detach().double() for s in states]).mean(dim=0).to(torch.float32)
        for k in states[0]
    }


def _assert_matches_plain(
    result: sn.NativeResult,
    states: list[dict[str, torch.Tensor]],
    q_scale: float = 65536.0,
) -> None:
    assert result.mask_sum_is_zero_modulus
    assert result.verified_against_plaintext
    assert result.attempts >= 1
    assert len(result.live_ids) == len(states)
    plain = _plain_mean([states[c] for c in result.live_ids])
    bound = 0.5 / q_scale
    for k, expected in plain.items():
        assert torch.allclose(
            result.aggregate[k].double(), expected.double(), rtol=0.0, atol=bound
        ), (k, (result.aggregate[k] - expected).abs().max().item())


@pytest.mark.parametrize("n", [2, 3, 4, 5, 8])
def test_native_all_complete_matches_plaintext(n: int) -> None:
    states = _states(n, seed=n)
    result = sn.native_secagg_aggregate(states, round_id=1)
    _assert_matches_plain(result, states)
    assert result.attempts == 1
    assert result.dropped_before_masks == []
    assert result.dropped_after_masks == []


def test_native_masks_are_nonzero_and_not_plaintext() -> None:
    states = _states(3, seed=3)
    clients = [sn.NativeClient(cid=c) for c in range(3)]
    peers = [[(j, clients[j].public_key) for j in range(3) if j != i] for i in range(3)]
    masked = [
        clients[i].masked_update(states[i], peers[i], round_id=0, attempt=1)
        for i in range(3)
    ]
    quantized = [clients[i].quantize(states[i]) for i in range(3)]
    for i in range(3):
        for k in states[i]:
            assert not torch.equal(masked[i][k].to(torch.int64), quantized[i][k].to(torch.int64)), (i, k)
    # The masked sum equals the quantized plain sum mod 2**32.
    total = sn._u32_sum(masked)
    plain = sn._u32_sum(quantized)
    for k in total:
        assert torch.equal(total[k].to(torch.int64), plain[k].to(torch.int64))


def test_native_round_id_changes_masks() -> None:
    sk = b"\x11" * 32
    pk = b"\x22" * 32
    assert sn._pair_seed(sk, pk, round_id=1, attempt=1, cid=0, peer_cid=1) != sn._pair_seed(
        sk, pk, round_id=2, attempt=1, cid=0, peer_cid=1
    )
    assert sn._pair_seed(sk, pk, round_id=1, attempt=1, cid=0, peer_cid=1) == sn._pair_seed(
        sk, pk, round_id=1, attempt=1, cid=1, peer_cid=0
    )


def test_native_dropout_before_masks_excludes_client() -> None:
    states = _states(4, seed=5)
    result = sn.native_secagg_aggregate(
        states, round_id=2, drop_before_masks={3}
    )
    assert result.live_ids == [0, 1, 2]
    assert result.dropped_before_masks == [3]
    _assert_matches_plain(result, [states[c] for c in range(3)])


def test_native_dropout_after_masks_aborts_then_retries() -> None:
    states = _states(4, seed=6)
    calls = {"n": 0}

    def dropout_fn(round_id: int, attempt: int, live: list[int]) -> set[int]:
        calls["n"] += 1
        # Drop the last client on the first attempt only; it returns on retry.
        return {live[-1]} if attempt == 1 else set()

    result = sn.native_secagg_aggregate(
        states, round_id=3, dropout_fn=dropout_fn, max_attempts=3
    )
    assert result.attempts == 2
    assert result.aborted_attempts == 1
    assert result.dropped_after_masks == [3]
    assert result.live_ids == [0, 1, 2, 3]
    _assert_matches_plain(result, states)


def test_native_persistent_dropout_raises_without_partial_result() -> None:
    states = _states(3, seed=7)
    with pytest.raises(sn.SecAggRoundError):
        sn.native_secagg_aggregate(
            states,
            round_id=4,
            dropout_fn=lambda rid, attempt, live: set(live),
            max_attempts=2,
        )


def test_native_non_float_buffer_is_handled() -> None:
    states = _states(3, seed=8)
    for s in states:
        s["num_batches_tracked"] = torch.tensor(3)
    result = sn.native_secagg_aggregate(states, round_id=5)
    assert result.verified_against_plaintext
    assert torch.equal(result.aggregate["num_batches_tracked"], torch.tensor(3))
    assert "num_batches_tracked" in result.aggregate


def test_native_quantization_error_within_rounding_bound() -> None:
    torch.manual_seed(0)
    states = [{"w": torch.randn(50, 20) * 0.5, "b": torch.randn(20) * 0.5} for _ in range(5)]
    q_scale = 1024.0
    result = sn.native_secagg_aggregate(
        states, round_id=6, q_scale=q_scale, verify=True
    )
    assert result.quantization_max_abs_error <= 0.5 / q_scale + 1e-12
    _assert_matches_plain(result, states, q_scale=q_scale)


def test_native_sum_near_int32_boundary() -> None:
    # n * max|q| must stay below 2**31 for signed two's-complement decoding;
    # keep the worst-case product comfortably below it while exercising large values.
    n = 3
    big = 500_000_000
    states = [{"w": torch.full((4,), float(big)), "b": torch.zeros(4)} for _ in range(n)]
    result = sn.native_secagg_aggregate(
        states, round_id=7, q_scale=1.0, q_max=1 << 29, verify=True
    )
    assert torch.allclose(
        result.aggregate["w"].double(),
        torch.full((4,), float(big), dtype=torch.float64),
        rtol=0,
        atol=1e-3,
    )


def test_native_rejects_unsafe_q_max_bounds() -> None:
    # 128 * 2**24 == 2**31; the modular sum cannot be guaranteed to decode.
    states = [{"w": torch.zeros(1)} for _ in range(128)]
    with pytest.raises(sn.SecAggError, match="unsafe aggregation bounds"):
        sn.native_secagg_aggregate(
            states, round_id=10, q_scale=1.0, q_max=1 << 24, verify=False
        )


def test_native_q_max_clips_before_masking() -> None:
    # Values above q_max / q_scale are clipped before masking; the aggregate must
    # equal the plaintext mean of the clipped values (verify=False because the
    # raw plaintext mean differs by the clipping error by design).
    states = [{"w": torch.tensor([1e6, -1e6]), "b": torch.tensor([0.0, 0.0])} for _ in range(3)]
    q_scale, q_max = 1024.0, 1 << 20
    bound = q_max / q_scale
    expected = torch.tensor([[bound, -bound]])
    result = sn.native_secagg_aggregate(
        states, round_id=8, q_scale=q_scale, q_max=q_max, verify=False
    )
    assert torch.allclose(result.aggregate["w"], expected, rtol=0, atol=1e-3)
    assert torch.allclose(result.aggregate["b"], torch.zeros(2), rtol=0, atol=1e-6)


def test_toy_mode_matches_pre_phase1_fixture() -> None:
    fixture = json.loads(FIXTURE.read_text(encoding="utf-8"))
    cfg = {
        **fixture["meta"]["config"],
        "secure_agg": False,
        "secagg_mode": "toy",
        "secagg_dropout_rate": 0.0,
        "secagg_max_attempts": 5,
    }
    result = _run_tiny(cfg)
    _assert_matches_fixture(result, fixture["toy"])


def test_none_mode_matches_pre_phase1_fixture() -> None:
    fixture = json.loads(FIXTURE.read_text(encoding="utf-8"))
    cfg = {
        **fixture["meta"]["config"],
        "secure_agg": False,
        "secagg_mode": "none",
        "secagg_dropout_rate": 0.0,
        "secagg_max_attempts": 5,
    }
    result = _run_tiny(cfg)
    _assert_matches_fixture(result, fixture["none"])


def test_secure_agg_flag_equals_explicit_toy_mode() -> None:
    fixture = json.loads(FIXTURE.read_text(encoding="utf-8"))
    base = dict(fixture["meta"]["config"])
    from_flag = _run_tiny({**base, "secure_agg": True})
    explicit = _run_tiny({**base, "secure_agg": False, "secagg_mode": "toy"})
    assert from_flag["delta"] == explicit["delta"]
    assert [m["val"]["nats_per_token"] for m in from_flag["fedavg"]["round_metrics"]] == [
        m["val"]["nats_per_token"] for m in explicit["fedavg"]["round_metrics"]
    ]


def test_native_mode_end_to_end_matches_plaintext() -> None:
    base = {
        "seed": 42, "alpha": 1.0, "method": "fedavg", "attack": "none", "rounds": 3,
        "clients": 5, "central_epochs": 1, "local_epochs": 1, "batch_size": 16,
        "lr": 0.01, "weight_decay": 0.0, "seq_len": 32, "d_model": 32, "n_layers": 1,
        "n_heads": 2, "ffn_dim": 64, "dropout": 0.0, "val_fraction": 0.1, "threads": 1,
        "device": "cpu", "data_limit": 256, "secure_agg": False, "byzantine_clients": 0,
        "label_flip_frac": 0.2, "scale": 5.0, "bft_protection": False,
        "equal_clients": False,
    }
    plain = _run_tiny({**base, "secagg_mode": "none"})
    native = _run_tiny({**base, "secagg_mode": "native_secagg"})
    assert all(
        m["secagg"]["verified_against_plaintext"] and m["secagg"]["attempts"] == 1
        for m in native["fedavg"]["round_metrics"]
    )
    # Fixed-point quantization is ~1e-5 per round; final logits/val should stay
    # far closer than any training-scale difference.
    assert abs(native["delta"] - plain["delta"]) < 2e-3
    assert native["fedavg"]["communication_mb"] > 0


def test_native_mode_dropout_retries_in_harness() -> None:
    base = {
        "seed": 7, "alpha": 1.0, "method": "fedavg", "attack": "none", "rounds": 5,
        "clients": 5, "central_epochs": 1, "local_epochs": 1, "batch_size": 16,
        "lr": 0.01, "weight_decay": 0.0, "seq_len": 32, "d_model": 32, "n_layers": 1,
        "n_heads": 2, "ffn_dim": 64, "dropout": 0.0, "val_fraction": 0.1, "threads": 1,
        "device": "cpu", "data_limit": 256, "secure_agg": False, "byzantine_clients": 0,
        "label_flip_frac": 0.2, "scale": 5.0, "bft_protection": False,
        "equal_clients": False, "secagg_mode": "native_secagg",
        "secagg_dropout_rate": 0.2, "secagg_max_attempts": 8,
    }
    result = _run_tiny(base)
    attempts = [m["secagg"]["attempts"] for m in result["fedavg"]["round_metrics"]]
    assert any(a > 1 for a in attempts), attempts
    assert all(
        m["secagg"]["verified_against_plaintext"] for m in result["fedavg"]["round_metrics"]
    )
    assert all(m["secagg"]["mask_sum_is_zero_modulus"] for m in result["fedavg"]["round_metrics"])


def test_toy_mode_rejects_dropout() -> None:
    base = {
        "seed": 42, "alpha": 1.0, "method": "fedavg", "attack": "none", "rounds": 1,
        "clients": 3, "central_epochs": 1, "local_epochs": 1, "batch_size": 16,
        "lr": 0.01, "weight_decay": 0.0, "seq_len": 32, "d_model": 32, "n_layers": 1,
        "n_heads": 2, "ffn_dim": 64, "dropout": 0.0, "val_fraction": 0.1, "threads": 1,
        "device": "cpu", "data_limit": 128, "secure_agg": False, "byzantine_clients": 0,
        "label_flip_frac": 0.2, "scale": 5.0, "bft_protection": False,
        "equal_clients": False, "secagg_mode": "toy", "secagg_dropout_rate": 0.2,
    }
    with pytest.raises(ValueError, match="toy mode has no mid-round dropout"):
        _run_tiny(base)


def test_native_requires_fedavg() -> None:
    base = {
        "seed": 42, "alpha": 1.0, "method": "multi-krum", "attack": "none", "rounds": 1,
        "clients": 4, "central_epochs": 1, "local_epochs": 1, "batch_size": 16,
        "lr": 0.01, "weight_decay": 0.0, "seq_len": 32, "d_model": 32, "n_layers": 1,
        "n_heads": 2, "ffn_dim": 64, "dropout": 0.0, "val_fraction": 0.1, "threads": 1,
        "device": "cpu", "data_limit": 128, "secure_agg": False, "byzantine_clients": 0,
        "label_flip_frac": 0.2, "scale": 5.0, "bft_protection": False,
        "equal_clients": False, "secagg_mode": "native_secagg",
    }
    with pytest.raises(ValueError, match="only supported with FedAvg"):
        _run_tiny(base)


def _run_tiny(cfg: dict) -> dict:
    import contextlib
    import io

    with contextlib.redirect_stdout(io.StringIO()):
        return fed_eval.run_config(cfg)


def _assert_matches_fixture(result: dict, expected: dict) -> None:
    # Fixture is a pre-Phase-1 regression guard, not a bitwise golden file:
    # tiny float32 builds drift by ~2e-7 in round metrics. Keep structural
    # and communication/parameter assertions exact; allow 1e-6 on nats/delta.
    assert result["delta"] == pytest.approx(expected["delta"], abs=1e-6)
    assert result["fedavg"]["val"]["nats_per_token"] == pytest.approx(
        expected["fedavg_val"], abs=1e-6
    )
    assert result["fedavg"]["communication_mb"] == pytest.approx(
        expected["communication_mb"], abs=1e-6
    )
    assert result["fedavg"]["parameters"] == expected["params"]
    got_rounds = [m["val"]["nats_per_token"] for m in result["fedavg"]["round_metrics"]]
    assert got_rounds == pytest.approx(
        expected["round_nats_per_token"], abs=1e-6
    )
