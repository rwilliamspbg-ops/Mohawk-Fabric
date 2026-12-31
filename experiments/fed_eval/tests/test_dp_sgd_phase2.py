"""Phase 2 DP-SGD tests: mechanism, accountant, modes, failure modes, pins.

The fast CPU tests use tiny fixed configs.  They cover the sampled-Gaussian
RDP accountant (including a TensorFlow Privacy reference example), per-example
clipping against a loop reference, the clipped-sum-plus-noise step, dp-sgd vs
the non-accounting update-noise path, epsilon solving, SecAgg composition, and
the matrix runner's default/none regression pin.
"""

from __future__ import annotations

import copy
import csv
import json
import math
import re
import subprocess
import sys
from pathlib import Path

import pytest
import torch

FEED_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(FEED_DIR))
sys.path.insert(0, str(FEED_DIR / "small_model_metrics"))

import dp_accountant  # noqa: E402
import dp_sgd  # noqa: E402
import fed_eval  # noqa: E402
from dp_accountant import (  # noqa: E402
    account,
    dp_sgd_epsilon,
    rdp_sampled_gaussian,
    solve_sigma_for_epsilon,
)
from dp_sgd import (  # noqa: E402
    dp_sgd_step,
    per_example_grad_sum,
    plan_dp_sgd,
    validate_dp_sgd_config,
)
from train_small_lm import TinyCausalLM  # noqa: E402


def base_cfg(**overrides) -> dict:
    cfg = {
        "seed": 42,
        "alpha": 1.0,
        "method": "fedavg",
        "attack": "none",
        "rounds": 1,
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
        "data_limit": 64,
        "secure_agg": False,
        "byzantine_clients": 0,
        "label_flip_frac": 0.2,
        "scale": 5.0,
        "bft_protection": False,
        "equal_clients": False,
        "secagg_mode": "none",
        "dp_mode": "none",
        "dp_noise_multiplier": 0.0,
        "dp_clip": 0.0,
        "dp_delta": 1e-5,
        "dp_batch_size": None,
        "dp_sample_rate": None,
        "dp_epsilon": 0.0,
        "dp_grad_chunk_size": 8,
        "dp_max_order": 64,
        "adaptive_attack": False,
        "sybil_clients": 0,
        "wan_latency_ms": 0.0,
        "wan_bandwidth_mbps": 0.0,
        "wan_loss": 0.0,
    }
    cfg.update(overrides)
    return cfg


def run(cfg: dict) -> dict:
    return fed_eval.run_config(cfg)


def tiny_model(seed: int = 0) -> TinyCausalLM:
    torch.manual_seed(seed)
    return TinyCausalLM(
        vocab_size=100,
        d_model=32,
        n_layers=1,
        n_heads=2,
        ffn_dim=64,
        max_len=32,
    )


def loss_one(model, params, buffers, idx, tgt):
    from torch.func import functional_call

    _, loss = functional_call(model, (params, buffers), (idx.unsqueeze(0), tgt.unsqueeze(0)))
    return loss.squeeze()


# ---------------------------------------------------------------------------
# Accountant
# ---------------------------------------------------------------------------


def test_accountant_matches_tensorflow_privacy_reference_example():
    # TensorFlow Privacy RDPAccountant docstring example:
    # events (sample_rate, noise_multiplier, steps), delta=1e-5, orders 2..32.
    params = [(1e-5, 1.0, 10), (1e-4, 3.0, 4)]
    delta = 1e-5
    best = math.inf
    best_order = None
    for alpha in range(2, 33):
        rdp = sum(steps * rdp_sampled_gaussian(q, sigma, alpha) for q, sigma, steps in params)
        eps = (
            rdp
            - (math.log(delta) + math.log(alpha)) / (alpha - 1.0)
            + math.log((alpha - 1.0) / alpha)
        )
        if eps < best:
            best = eps
            best_order = alpha
    assert best_order == 23
    assert best == pytest.approx(0.33634406339259515, abs=1e-12)


def test_accountant_q1_closed_form_monotonicity_and_reproducibility():
    assert rdp_sampled_gaussian(1.0, 10.0, 2) == pytest.approx(0.01, rel=1e-12)
    assert rdp_sampled_gaussian(1.0, 10.0, 8) == pytest.approx(0.04, rel=1e-12)
    eps2, order2 = dp_sgd_epsilon(1.0, 1.0, 2, 1e-5)
    assert eps2 == pytest.approx(7.087861628831665, rel=1e-12)
    assert order2 > 0

    # Solving for sigma inverts the accountant.
    sigma = solve_sigma_for_epsilon(1.0, 0.01, 100, 1e-5)
    assert sigma == pytest.approx(1.0972419669066398, rel=1e-12)
    assert dp_sgd_epsilon(sigma, 0.01, 100, 1e-5)[0] == pytest.approx(1.0, abs=1e-9)

    # Epsilon increases with steps and decreases with sigma.
    eps_steps = [dp_sgd_epsilon(1.0, 0.1, s, 1e-5)[0] for s in (1, 2, 4, 8)]
    assert all(b >= a for a, b in zip(eps_steps, eps_steps[1:]))
    eps_sigmas = [dp_sgd_epsilon(s, 0.1, 100, 1e-5)[0] for s in (0.5, 1.0, 2.0, 4.0)]
    assert all(b <= a for a, b in zip(eps_sigmas, eps_sigmas[1:]))

    # Reproducible for identical inputs.
    assert account(1.0, 0.1, 50, 1e-5) == account(1.0, 0.1, 50, 1e-5)
    assert account(1.0, 0.1, 50, 1e-5).epsilon == pytest.approx(
        dp_sgd_epsilon(1.0, 0.1, 50, 1e-5)[0]
    )


# ---------------------------------------------------------------------------
# Clipping / noise mechanism
# ---------------------------------------------------------------------------


def test_per_example_clipping_matches_loop_reference():
    model = tiny_model(0)
    x = torch.randint(0, 100, (7, 16))
    y = torch.randint(0, 100, (7, 16))
    clip = 0.01  # small enough that clipping is active

    total, norms = per_example_grad_sum(model, x, y, clip, chunk_size=3)

    params = dict(model.named_parameters())
    buffers = dict(model.named_buffers())
    ref = {k: torch.zeros_like(v) for k, v in params.items()}
    ref_norms = []
    for i in range(x.shape[0]):
        g = torch.func.grad(loss_one, argnums=1)(model, params, buffers, x[i], y[i])
        for k, v in g.items():
            flat = v.reshape(1, -1)
            n = flat.norm()
            scale = min(1.0, clip / (n.item() + 1e-12))
            ref[k] = ref[k] + (flat * scale).reshape_as(ref[k])
        ref_norms.append(flat.norm().item())

    max_diff = max((total[k] - ref[k]).abs().max().item() for k in ref)
    assert max_diff < 1e-5
    assert torch.allclose(norms, torch.tensor(ref_norms), atol=1e-6)
    assert any(n > clip for n in ref_norms)


def test_dp_sgd_step_sigma_zero_is_clipped_sum_and_sigma_positive_adds_noise():
    model = tiny_model(1)
    x = torch.randint(0, 100, (16, 32))
    y = torch.randint(0, 100, (16, 32))
    clip = 0.5
    batch = x.shape[0]

    clipped, norms = per_example_grad_sum(model, x, y, clip, chunk_size=8)
    clipped_norm = math.sqrt(sum(float(v.norm().item() ** 2) for v in clipped.values()))
    expected_noise_norm = clip * math.sqrt(sum(v.numel() for v in clipped.values()))

    # sigma=0 must equal a manual SGD step on the clipped sum / batch.
    ref_model = copy.deepcopy(model)
    ref_opt = torch.optim.SGD(ref_model.parameters(), lr=0.1)
    ref_opt.zero_grad(set_to_none=True)
    for name, p in ref_model.named_parameters():
        p.grad = (clipped[name] / batch).detach()
    ref_opt.step()

    dp_model = copy.deepcopy(model)
    dp_opt = torch.optim.SGD(dp_model.parameters(), lr=0.1)
    stats0 = dp_sgd_step(
        dp_model,
        dp_opt,
        x,
        y,
        sigma=0.0,
        clip_norm=clip,
        generator=torch.Generator().manual_seed(0),
        device=torch.device("cpu"),
        chunk_size=8,
    )
    for k in ref_model.state_dict():
        assert torch.allclose(dp_model.state_dict()[k], ref_model.state_dict()[k], atol=1e-7), k
    assert stats0["noise_l2"] == pytest.approx(0.0, abs=1e-12)
    assert stats0["clipped_sum_l2"] == pytest.approx(clipped_norm, rel=1e-5)
    assert stats0["n_clipped_examples"] == float((norms > clip).sum())
    assert stats0["max_per_example_norm"] == pytest.approx(float(norms.max().detach()), rel=1e-6)

    # sigma>0 must add noise with the calibrated L2 scale and change the update.
    dp_model2 = copy.deepcopy(model)
    dp_opt2 = torch.optim.SGD(dp_model2.parameters(), lr=0.1)
    stats1 = dp_sgd_step(
        dp_model2,
        dp_opt2,
        x,
        y,
        sigma=1.0,
        clip_norm=clip,
        generator=torch.Generator().manual_seed(0),
        device=torch.device("cpu"),
        chunk_size=8,
    )
    assert stats1["noise_l2"] == pytest.approx(expected_noise_norm, rel=0.05)
    assert stats1["clipped_sum_l2"] == pytest.approx(clipped_norm, rel=1e-5)
    assert not torch.allclose(
        dp_model2.state_dict()["tok_emb.weight"], dp_model.state_dict()["tok_emb.weight"]
    )


# ---------------------------------------------------------------------------
# Plan / accountant consistency and solving
# ---------------------------------------------------------------------------


def test_plan_matches_accountant_and_epsilon_solve():
    sizes = [116, 64, 50]
    plan = plan_dp_sgd(
        client_sizes=sizes,
        sigma=1.0,
        clip_norm=1.0,
        delta=1e-5,
        batch_size=16,
        sample_rate=None,
        local_epochs=2,
        rounds=3,
        max_order=64,
    )
    assert plan.sigma_source == "user"
    assert plan.epsilon == pytest.approx(max(c.epsilon for c in plan.clients))
    assert plan.sampling == "poisson-per-example"
    assert "Poisson" in plan.as_dict()["sampling_assumption"]

    for c in plan.clients:
        res = account(plan.sigma, c.q, c.steps, plan.delta, range(2, 65))
        assert c.epsilon == pytest.approx(res.epsilon, abs=1e-12)
        assert c.q == pytest.approx(min(1.0, 16 / c.n_examples))
        assert c.steps_per_epoch == math.ceil(c.n_examples / 16)
        assert c.steps == 2 * 3 * c.steps_per_epoch
        assert c.expected_batch_size == pytest.approx(16.0)

    # Solving for a target epsilon: the plan must hit it (worst client).
    solved = plan_dp_sgd(
        client_sizes=sizes,
        sigma=None,
        clip_norm=1.0,
        delta=1e-5,
        batch_size=16,
        sample_rate=None,
        local_epochs=2,
        rounds=3,
        epsilon_target=3.0,
        max_order=64,
    )
    assert solved.sigma_source == "solved-from-epsilon"
    assert solved.epsilon_target == 3.0
    assert solved.epsilon <= 3.0 + 1e-9
    assert solved.epsilon > 2.0
    for c in solved.clients:
        assert c.epsilon <= 3.0 + 1e-9
        res = account(solved.sigma, c.q, c.steps, solved.delta, range(2, 65))
        assert c.epsilon == pytest.approx(res.epsilon, abs=1e-12)

    # Explicit sampling-rate override uses Poisson q and ceil(1/q) steps/epoch.
    sr = plan_dp_sgd(
        client_sizes=sizes,
        sigma=1.0,
        clip_norm=1.0,
        delta=1e-5,
        batch_size=16,
        sample_rate=0.5,
        local_epochs=1,
        rounds=2,
        max_order=64,
    )
    assert all(c.q == pytest.approx(0.5) for c in sr.clients)
    assert all(c.steps_per_epoch == 2 for c in sr.clients)
    assert all(c.expected_batch_size == pytest.approx(0.5 * c.n_examples) for c in sr.clients)
    for c in sr.clients:
        assert c.steps == 1 * 2 * 2
        assert c.epsilon == pytest.approx(
            account(1.0, 0.5, c.steps, 1e-5, range(2, 65)).epsilon, abs=1e-12
        )


def test_dp_sgd_rejects_unsupported_configs():
    base = dict(
        method="fedavg",
        effective_aggregation="fedavg",
        attack="none",
        bft_requested=False,
        dropout=0.0,
        client_sizes=[100, 50],
        sigma=1.0,
        clip_norm=1.0,
        delta=1e-5,
        batch_size=16,
        sample_rate=None,
        epsilon_target=None,
        local_epochs=1,
        rounds=1,
        max_order=32,
    )

    cases = [
        ({"method": "fedprox", "effective_aggregation": "fedavg"}, "FedAvg aggregation only"),
        ({"method": "multi-krum", "effective_aggregation": "multi-krum"}, "FedAvg aggregation only"),
        ({"attack": "label-flip"}, "requires --attack=none"),
        ({"bft_requested": True}, "requires no BFT protection"),
        ({"dropout": 0.1}, "requires --dropout=0"),
        ({"sigma": 0.0, "epsilon_target": 0.0}, "requires --dp-noise-multiplier > 0 or --dp-epsilon > 0"),
        ({"clip_norm": 0.0}, "--dp-clip must be a finite positive number"),
        ({"sigma": 0.01, "epsilon_target": 1.0}, "does not meet --dp-epsilon"),
        ({"sample_rate": 0.0}, "--dp-sample-rate must be in (0, 1]"),
        ({"batch_size": 0}, "--dp-batch-size must be positive"),
        ({"batch_size": None, "sample_rate": None}, "provide --dp-batch-size or --dp-sample-rate"),
        ({"client_sizes": []}, "at least one client shard"),
        ({"client_sizes": [0, 10]}, "non-empty"),
        ({"delta": 0.0}, "--dp-delta must be in (0, 1)"),
        ({"rounds": 0}, "requires rounds > 0 and local_epochs > 0"),
    ]
    for over, needle in cases:
        kwargs = copy.deepcopy(base)
        kwargs.update(over)
        with pytest.raises(ValueError, match=re.escape(needle)):
            validate_dp_sgd_config(**kwargs)


# ---------------------------------------------------------------------------
# Mode selection / metadata / end-to-end
# ---------------------------------------------------------------------------


def test_dp_modes_are_distinguishable_and_accountant_consistent():
    common = base_cfg(rounds=1, data_limit=64, clients=3, batch_size=16, dp_max_order=64)
    upd = run(
        {
            **common,
            "dp_mode": "update-noise",
            "dp_noise_multiplier": 0.5,
            "dp_clip": 1.0,
        }
    )
    dp = run(
        {
            **common,
            "dp_mode": "dp-sgd",
            "dp_noise_multiplier": 1.0,
            "dp_clip": 1.0,
            "dp_batch_size": 16,
        }
    )

    assert upd["dp"]["mode"] == "update-noise"
    assert upd["dp"]["epsilon"] is None
    assert upd["dp"]["is_formal_dp"] is False
    assert upd["dp"]["accountant"] == "none"
    assert upd["dp"]["per_example_clipping"] is False
    assert upd["dp"]["noise_added_to"] == "per-client update vector (after clipping the full update)"

    assert dp["dp"]["mode"] == "dp-sgd"
    assert dp["dp"]["epsilon"] is not None
    assert dp["dp"]["is_formal_dp"] is True
    assert dp["dp"]["per_example_clipping"] is True
    assert dp["dp"]["noise_added_to"] == "sum-of-clipped-per-example-gradients"
    assert "rdp" in dp["dp"]["accountant"]
    assert dp["dp"]["epsilon"] == pytest.approx(
        max(c["epsilon"] for c in dp["dp"]["clients"])
    )
    for c in dp["dp"]["clients"]:
        res = account(
            dp["dp"]["sigma"], c["q"], c["steps"], dp["dp"]["delta"], range(2, 65)
        )
        assert c["epsilon"] == pytest.approx(res.epsilon, abs=1e-12)
    assert dp["dp"]["executed_optimizer_steps"] + dp["dp"]["empty_steps"] == sum(
        c["steps"] for c in dp["dp"]["clients"]
    )

    # The legacy epsilon-to-sigma heuristic is still non-accounting.
    upd2 = run(
        {
            **common,
            "dp_mode": "update-noise",
            "dp_noise_multiplier": 0.0,
            "dp_clip": 1.0,
            "dp_epsilon": 1.0,
        }
    )
    expected_sigma = 1.0 * math.sqrt(2.0 * math.log(1.25 / 1e-5)) / 1.0
    assert upd2["dp"]["sigma"] == pytest.approx(expected_sigma)
    assert upd2["dp"]["epsilon_derivation"] == "legacy_gaussian_sigma_from_epsilon"
    assert upd2["dp"]["epsilon"] is None
    assert upd2["dp"]["is_formal_dp"] is False


def test_legacy_dp_flags_default_to_update_noise():
    # Direct callers that pass the legacy keys but no mode must get the legacy
    # non-accounting update-noise path, not dp-mode=none.
    cfg = base_cfg(rounds=1, data_limit=64)
    cfg.pop("dp_mode")
    cfg["dp_noise_multiplier"] = None
    cfg["dp_sigma"] = 0.5
    cfg["dp_clip"] = 1.0
    cfg["dp_epsilon"] = 0.0
    dp = fed_eval.run_config(cfg)["dp"]
    assert dp["mode"] == "update-noise"
    assert dp["epsilon"] is None
    assert dp["sigma"] == pytest.approx(0.5)
    assert dp["is_formal_dp"] is False


def test_explicit_none_wins_over_legacy_dp_flags():
    # An explicit dp-mode=none is authoritative even with legacy DP flags.
    cfg = base_cfg(rounds=1, data_limit=64)
    cfg["dp_mode"] = "none"
    cfg["dp_sigma"] = 0.5
    cfg["dp_clip"] = 1.0
    dp = fed_eval.run_config(cfg)["dp"]
    assert dp["mode"] == "none"
    assert dp["epsilon"] is None
    assert dp["enabled"] is False
    assert dp.get("sigma", 0.0) == 0.0
    assert dp["is_formal_dp"] is False


def test_none_regression_matches_phase1_head_tiny_config():
    # Tiny config: 3 clients, 2 rounds, data_limit 128, batch 16, seed 42.
    # These values were verified bit-identical against HEAD dde48cb.
    res = run(base_cfg(rounds=2, data_limit=128, clients=3, batch_size=16))
    # Regression pins, but not bitwise across torch/CPU builds: CI observed
    # ~5e-7 absolute drift from the local reference.
    assert res["fedavg"]["val"]["nats_per_token"] == pytest.approx(
        3.2857491970062256, abs=5e-6
    )
    assert res["centralized"]["val"]["nats_per_token"] == pytest.approx(
        3.296808958053589, abs=5e-6
    )
    assert res["delta"] == pytest.approx(-0.01106, abs=1e-6)
    assert res["dp"]["mode"] == "none"
    assert res["dp"]["epsilon"] is None
    assert res["dp"]["is_formal_dp"] is False

@pytest.mark.slow
def test_update_noise_is_non_accounting_and_changes_training():
    common = base_cfg(rounds=6, data_limit=256, clients=3, batch_size=16, dp_max_order=64)
    none = run({**common, "dp_mode": "none"})
    noisy = run(
        {
            **common,
            "dp_mode": "update-noise",
            "dp_noise_multiplier": 0.5,
            "dp_clip": 1.0,
        }
    )
    assert noisy["dp"]["epsilon"] is None
    assert noisy["dp"]["is_formal_dp"] is False
    assert noisy["dp"]["accountant"] == "none"
    assert noisy["dp"]["per_example_clipping"] is False
    assert noisy["dp"]["sigma"] == pytest.approx(0.5)
    assert abs(noisy["fedavg"]["val"]["nats_per_token"] - none["fedavg"]["val"]["nats_per_token"]) > 0.05


@pytest.mark.slow
def test_dp_sgd_end_to_end_utility():
    common = base_cfg(
        rounds=6,
        data_limit=256,
        clients=3,
        batch_size=16,
        dp_noise_multiplier=1.0,
        dp_clip=1.0,
        dp_batch_size=16,
        dp_max_order=256,
        dp_mode="dp-sgd",
    )
    none = run({**common, "dp_mode": "none"})
    dp = run(common)
    assert dp["dp"]["epsilon"] is not None and dp["dp"]["epsilon"] > 0
    assert math.isfinite(dp["fedavg"]["val"]["nats_per_token"])
    # The tiny 6-round run: observed dp-sgd sigma=1.0 is ~0.30 nats worse than none.
    assert dp["fedavg"]["val"]["nats_per_token"] < none["fedavg"]["val"]["nats_per_token"] + 0.5
    assert dp["dp"]["executed_optimizer_steps"] > 0
    assert dp["dp"]["executed_optimizer_steps"] + dp["dp"]["empty_steps"] == sum(
        c["steps"] for c in dp["dp"]["clients"]
    )
    assert dp["dp"]["epsilon"] == pytest.approx(
        max(c["epsilon"] for c in dp["dp"]["clients"])
    )


def test_dp_sgd_toy_aggregation_matches_none_and_native_verifies():
    common = base_cfg(
        rounds=2,
        data_limit=128,
        clients=3,
        batch_size=16,
        dp_noise_multiplier=1.0,
        dp_clip=1.0,
        dp_batch_size=16,
        dp_max_order=64,
        dp_mode="dp-sgd",
    )
    none = run({**common, "secagg_mode": "none"})
    toy = run({**common, "secagg_mode": "toy"})
    assert toy["fedavg"]["val"]["nats_per_token"] == pytest.approx(
        none["fedavg"]["val"]["nats_per_token"], abs=1e-6
    )
    assert toy["delta"] == pytest.approx(none["delta"], abs=1e-6)
    assert toy["dp"]["epsilon"] == pytest.approx(none["dp"]["epsilon"], abs=1e-12)

    native = run({**common, "secagg_mode": "native_secagg"})
    m = native["fedavg"]["round_metrics"][0]["secagg"]
    assert m["verified_against_plaintext"] is True
    assert m["q_scale"] == 65536.0
    assert m["q_max"] > 0
    assert m["quantization_max_abs_error"] < 1e-4
    assert native["dp"]["epsilon"] is not None
    assert native["dp"]["secagg"]["mode"] == "native_secagg"
    assert "quantization" in native["dp"]["secagg"]["claim"].lower()
    assert "post-processing" in native["dp"]["secagg"]["claim"].lower()


def test_dp_secagg_composition_metadata_and_sampling_assumption():
    for mode in ["none", "toy", "native_secagg"]:
        meta = fed_eval._dp_secagg_metadata(mode, "dp-sgd")
        assert meta["mode"] == mode
        assert meta["noise_added_before"] == "client-side local step, before masking/quantization"
        assert "per client per local step" in meta["granularity"]
        assert "post-processing" in meta["composition"].lower()
    toy_meta = fed_eval._dp_secagg_metadata("toy", "dp-sgd")
    assert "not secure aggregation" in toy_meta["claim"]
    native_meta = fed_eval._dp_secagg_metadata("native_secagg", "dp-sgd")
    assert "single-process" in native_meta["claim"]
    assert "malicious-client" in native_meta["security_claim"]

    plan = plan_dp_sgd(
        client_sizes=[100, 50],
        sigma=1.0,
        clip_norm=1.0,
        delta=1e-5,
        batch_size=16,
        sample_rate=0.5,
        local_epochs=1,
        rounds=2,
        max_order=32,
    )
    assert plan.sampling == "poisson-per-example"
    assert "Poisson" in plan.as_dict()["sampling_assumption"]
    assert all(c.q == pytest.approx(0.5) for c in plan.clients)
    assert all(c.steps_per_epoch == 2 for c in plan.clients)


def test_matrix_runner_defaults_to_none_and_dp_run_is_labelled(tmp_path: Path) -> None:
    base_args = [
        sys.executable,
        str(FEED_DIR / "run_fed_eval.py"),
        "--seeds",
        "42",
        "--methods",
        "fedavg",
        "--attacks",
        "none",
        "--rounds",
        "1",
        "--clients",
        "3",
        "--central-epochs",
        "1",
        "--local-epochs",
        "1",
        "--batch-size",
        "16",
        "--lr",
        "0.01",
        "--weight-decay",
        "0",
        "--seq-len",
        "32",
        "--d-model",
        "32",
        "--n-layers",
        "1",
        "--n-heads",
        "2",
        "--ffn-dim",
        "64",
        "--data-limit",
        "64",
        "--threads",
        "1",
        "--device",
        "cpu",
        "--secagg-mode",
        "none",
    ]

    none_dir = tmp_path / "none"
    subprocess.run(base_args + ["--outdir", str(none_dir)], check=True, capture_output=True, text=True)
    none_rows = list(csv.DictReader((none_dir / "summary.csv").open(encoding="utf-8")))
    assert "dp_mode" not in none_rows[0]
    none_payload = json.loads((none_dir / "results.json").read_text(encoding="utf-8"))
    assert "dp_mode" not in none_payload["aggregate"][0]
    none_cfg = json.loads((none_dir / "fedavg__none__42.json").read_text(encoding="utf-8"))["config"]
    direct = fed_eval.run_config(none_cfg)
    matrix = json.loads((none_dir / "fedavg__none__42.json").read_text(encoding="utf-8"))
    assert direct["fedavg"]["val"]["nats_per_token"] == pytest.approx(
        matrix["fedavg"]["val"]["nats_per_token"], abs=0.0, rel=0.0
    )
    assert direct["delta"] == pytest.approx(matrix["delta"], abs=0.0, rel=0.0)

    dp_dir = tmp_path / "dp"
    subprocess.run(
        base_args
        + [
            "--no-bft-protection",
            "--dp-mode",
            "dp-sgd",
            "--dp-noise-multiplier",
            "1.0",
            "--dp-clip",
            "1.0",
            "--dp-batch-size",
            "16",
            "--outdir",
            str(dp_dir),
        ],
        check=True,
        capture_output=True,
        text=True,
    )
    dp_rows = list(csv.DictReader((dp_dir / "summary.csv").open(encoding="utf-8")))
    assert "dp_mode" in dp_rows[0]
    assert dp_rows[0]["dp_mode"] == "dp-sgd"
    dp_payload = json.loads((dp_dir / "results.json").read_text(encoding="utf-8"))
    assert dp_payload["aggregate"][0]["dp_mode"] == "dp-sgd"
    dp_cfg = json.loads((dp_dir / "fedavg__none__42__dp-sgd.json").read_text(encoding="utf-8"))
    assert dp_cfg["dp"]["epsilon"] is not None
    assert dp_cfg["dp"]["is_formal_dp"] is True


def test_matrix_runner_reports_failures_without_crashing(tmp_path: Path) -> None:
    out = tmp_path / "fail"
    # No --no-bft-protection: dp-sgd must fail loudly, not fall back.
    proc = subprocess.run(
        [
            sys.executable,
            str(FEED_DIR / "run_fed_eval.py"),
            "--seeds",
            "42",
            "--methods",
            "fedavg",
            "--attacks",
            "none",
            "--rounds",
            "1",
            "--clients",
            "3",
            "--central-epochs",
            "1",
            "--local-epochs",
            "1",
            "--batch-size",
            "16",
            "--lr",
            "0.01",
            "--weight-decay",
            "0",
            "--seq-len",
            "32",
            "--d-model",
            "32",
            "--n-layers",
            "1",
            "--n-heads",
            "2",
            "--ffn-dim",
            "64",
            "--data-limit",
            "64",
            "--threads",
            "1",
            "--device",
            "cpu",
            "--secagg-mode",
            "none",
            "--dp-mode",
            "dp-sgd",
            "--dp-noise-multiplier",
            "1.0",
            "--dp-clip",
            "1.0",
            "--dp-batch-size",
            "16",
            "--outdir",
            str(out),
        ],
        check=False,
        capture_output=True,
        text=True,
    )
    assert proc.returncode == 2
    payload = json.loads((out / "results.json").read_text(encoding="utf-8"))
    assert payload["failed"] == 1
    assert "error" in payload["configs"][0]
    assert "BFT" in payload["configs"][0]["error"]
    rows = list(csv.DictReader((out / "summary.csv").open(encoding="utf-8")))
    assert rows == []
    assert not (out / "summary_chart.svg").exists()