"""Phase 3 fast CPU tests: attacks, Sybil accounting, aggregators, matrix runner.

These tests are CPU-only and use tiny models/rounds.  They verify wiring and
sanity properties, not statistical robustness claims.  See P13_BYZANTINE_SYBIL.md
and CLAIM_BOUNDARY.md for scope limits.
"""

from __future__ import annotations

import json
import math
import subprocess
import sys
import xml.etree.ElementTree as ET
from pathlib import Path
from unittest import mock

import pytest
import torch

TESTS_DIR = Path(__file__).resolve().parent
FED_EVAL_DIR = TESTS_DIR.parent
REPO_ROOT = FED_EVAL_DIR.parents[1]
sys.path.insert(0, str(FED_EVAL_DIR))

import byz_attacks as ba  # noqa: E402
import fed_eval  # noqa: E402
import robust_aggregation as ra  # noqa: E402
import run_byz_matrix as rbm  # noqa: E402


# ---------------------------------------------------------------------------
# Config helpers
# ---------------------------------------------------------------------------


@pytest.fixture(scope="session")
def base_config() -> dict:
    """The 63-runner's default first config (fedavg/none/seed 42, no DP/SecAgg)."""
    proc = subprocess.run(
        [sys.executable, str(FED_EVAL_DIR / "run_fed_eval.py"), "--dry-run", "--print-configs"],
        cwd=FED_EVAL_DIR,
        capture_output=True,
        text=True,
        check=True,
    )
    configs = json.loads(proc.stdout)
    assert configs, "dry-run produced no configs"
    return configs[0]


def make_cfg(base: dict, **overrides) -> dict:
    cfg = dict(base)
    cfg.update(
        {
            "rounds": 2,
            "clients": 6,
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
            "data_limit": 256,
            "threads": 1,
            "device": "cpu",
            "byzantine_f": 1,
            "sybil_identities": 0,
            "byzantine_clients": 1,
            "sybil_clients": 0,
            "aggregator": None,
            "attack": "none",
            "bft_protection": False,
            "label_flip_frac": 0.2,
            "scale": 10.0,
            "gaussian_sigma": 1.0,
            "alie_scale": 5.0,
            "alie_target": "global",
            "secagg_mode": "none",
            "dp_mode": "none",
        }
    )
    cfg.update(overrides)
    if "byzantine_f" in overrides:
        cfg["byzantine_clients"] = overrides["byzantine_f"]
    if "sybil_identities" in overrides:
        cfg["sybil_clients"] = overrides["sybil_identities"]
    return cfg


# ---------------------------------------------------------------------------
# Capture helper: records the per-client windows, clean/post states, global
# states, and the aggregator inputs (fedavg path = all active clients).
# ---------------------------------------------------------------------------


class _Capture:
    def __init__(self, n_participants: int, rounds: int):
        self.n = n_participants
        self.rounds = rounds
        self.windows: dict[tuple[int, int], torch.Tensor] = {}
        self.global_states: dict[tuple[int, int], dict[str, torch.Tensor]] = {}
        self.post_states: dict[tuple[int, int], dict[str, torch.Tensor]] = {}
        self.inputs: list[list[dict[str, torch.Tensor]]] = []
        self.corrupted: dict[int, tuple[int, float]] = {}

    def __enter__(self):
        self._orig_train = fed_eval.train_local
        self._orig_corrupt = fed_eval.corrupt_labels
        self._orig_avg = ra._average

        def fake_train(model, windows, global_model, opt, **kwargs):
            r = len(self.windows) // self.n
            c = len(self.windows) % self.n
            self.global_states[(r, c)] = {
                k: v.detach().clone() for k, v in global_model.state_dict().items()
            }
            self.windows[(r, c)] = windows
            out = self._orig_train(model, windows, global_model, opt, **kwargs)
            self.post_states[(r, c)] = {
                k: v.detach().clone() for k, v in model.state_dict().items()
            }
            return out

        def fake_corrupt(windows, **kwargs):
            out = self._orig_corrupt(windows, **kwargs)
            self.corrupted[id(out)] = (int(kwargs.get("seed")), float(kwargs.get("frac")))
            return out

        def fake_avg(states, weights=None):
            self.inputs.append(list(states))
            return self._orig_avg(states, weights)

        self._patches = [
            mock.patch.object(fed_eval, "train_local", fake_train),
            mock.patch.object(fed_eval, "corrupt_labels", fake_corrupt),
            mock.patch.object(ra, "_average", fake_avg),
        ]
        for p in self._patches:
            p.start()
        return self

    def __exit__(self, *exc):
        for p in reversed(self._patches):
            p.stop()
        return False


def _run_captured(cfg: dict, n_participants: int, rounds: int) -> tuple[dict, _Capture]:
    with _Capture(n_participants, rounds) as cap:
        result = fed_eval.run_config(cfg, verbose=False)
    return result, cap


def _all_keys(*states: dict[str, torch.Tensor]) -> list[str]:
    return sorted(states[0])


def _states_equal(a: dict[str, torch.Tensor], b: dict[str, torch.Tensor]) -> bool:
    return set(a) == set(b) and all(torch.equal(a[k], b[k]) for k in a)


# ---------------------------------------------------------------------------
# Attack wiring: every Byzantine client, including Sybil clones
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("attack", ["scale", "sign-flip", "gaussian", "alie"])
def test_state_attacks_apply_to_every_byzantine_client_including_sybil(base_config, attack):
    cfg = make_cfg(
        base_config,
        clients=6,
        byzantine_f=2,
        sybil_identities=2,
        aggregator="fedavg",
        attack=attack,
        rounds=2,
        scale=10.0,
        gaussian_sigma=1.0,
        alie_scale=5.0,
    )
    result, cap = _run_captured(cfg, n_participants=8, rounds=2)
    assert result["config"]["n_participants"] == 8
    assert result["config"]["byzantine_total"] == 4
    assert result["config"]["honest_clients"] == 4
    byz = [0, 1, 6, 7]
    honest = [2, 3, 4, 5]
    assert len(cap.inputs) == 2
    for r in range(2):
        assert len(cap.inputs[r]) == 8
        for c in honest:
            # Honest clients are never modified by an update-space attack.
            for k in _all_keys(cap.post_states[(r, c)]):
                assert torch.equal(cap.inputs[r][c][k], cap.post_states[(r, c)][k])
        for c in byz:
            assert not _states_equal(cap.inputs[r][c], cap.post_states[(r, c)])
        if attack == "scale":
            for c in byz:
                g, clean = cap.global_states[(r, c)], cap.post_states[(r, c)]
                for k in _all_keys(clean):
                    expected = g[k] + 10.0 * (clean[k] - g[k])
                    assert torch.allclose(cap.inputs[r][c][k], expected, atol=1e-6, rtol=1e-5)
        elif attack == "sign-flip":
            for c in byz:
                g, clean = cap.global_states[(r, c)], cap.post_states[(r, c)]
                for k in _all_keys(clean):
                    expected = g[k] - (clean[k] - g[k])
                    assert torch.allclose(cap.inputs[r][c][k], expected, atol=1e-6, rtol=1e-5)
        elif attack == "gaussian":
            # Per-key noise std == gaussian_sigma * RMS(clean update); check the
            # largest tensor and a nonzero difference for every Byzantine client.
            key = max(_all_keys(cap.post_states[(0, 0)]), key=lambda k: cap.post_states[(0, 0)][k].numel())
            sigma = float(cfg["gaussian_sigma"])
            for c in byz:
                diff = cap.inputs[r][c][key] - cap.post_states[(r, c)][key]
                clean_upd = cap.post_states[(r, c)][key] - cap.global_states[(r, c)][key]
                noise_rms = diff.pow(2).mean().sqrt().item()
                clean_rms = clean_upd.pow(2).mean().sqrt().item()
                ratio = noise_rms / max(sigma * clean_rms, 1e-12)
                assert 0.5 < ratio < 2.0, (attack, r, c, ratio)
                assert diff.abs().max().item() > 0
        elif attack == "alie":
            diffs = {
                c: {k: cap.inputs[r][c][k] - cap.post_states[(r, c)][k]
                    for k in _all_keys(cap.post_states[(r, 0)])}
                for c in byz
            }
            assert any(float(d[k].abs().max()) > 0 for d in diffs.values() for k in d)
            for c in byz[1:]:
                for k in diffs[byz[0]]:
                    # ALIE adds the same coherent direction/magnitude to every Byzantine client.
                    assert torch.allclose(diffs[byz[0]][k], diffs[c][k], atol=1e-6, rtol=1e-5)


def test_label_flip_applies_to_every_byzantine_client_including_sybil(base_config):
    cfg = make_cfg(
        base_config,
        clients=6,
        byzantine_f=2,
        sybil_identities=2,
        aggregator="fedavg",
        attack="label-flip",
        rounds=2,
        label_flip_frac=0.5,
    )
    result, cap = _run_captured(cfg, n_participants=8, rounds=2)
    byz = [0, 1, 6, 7]
    honest = [2, 3, 4, 5]
    for r in range(2):
        for c in byz:
            expected_seed = cfg["seed"] * 100003 + r * 101 + c
            assert id(cap.windows[(r, c)]) in cap.corrupted
            seed, frac = cap.corrupted[id(cap.windows[(r, c)])]
            assert seed == expected_seed, (r, c, seed, expected_seed)
            assert frac == pytest.approx(0.5)
        for c in honest:
            assert id(cap.windows[(r, c)]) not in cap.corrupted


# ---------------------------------------------------------------------------
# Sybil accounting: extra cloned Byzantine IDs, not replaced honest clients
# ---------------------------------------------------------------------------


def test_sybil_identities_are_extra_not_replacing_honest(base_config):
    cfg = make_cfg(
        base_config,
        clients=5,
        byzantine_f=1,
        sybil_identities=2,
        aggregator="fedavg",
        attack="none",
        rounds=1,
    )
    result, cap = _run_captured(cfg, n_participants=7, rounds=1)
    rc = result["config"]
    assert rc["n_clients"] == 5
    assert rc["byzantine_f"] == 1
    assert rc["sybil_identities"] == 2
    assert rc["n_participants"] == 7
    assert rc["byzantine_total"] == 3
    assert rc["honest_clients"] == 4
    assert rc["client_roles"] == [
        "byzantine", "honest", "honest", "honest", "honest", "sybil", "sybil"
    ]
    # Sybil shards are clones of client 0's shard, appended after nominal 0..4.
    for c in (5, 6):
        assert torch.equal(cap.windows[(0, c)], cap.windows[(0, 0)])
    # The four nominal honest shards are real partitions, not clones of client 0.
    honest_windows = [cap.windows[(0, c)] for c in (1, 2, 3, 4)]
    assert any(not torch.equal(w, cap.windows[(0, 0)]) for w in honest_windows)
    assert len({id(w) for w in honest_windows}) > 1
    # The honest count is unchanged by adding Sybil identities (1..4, not 3..4).
    assert rc["honest_clients"] == 4


def test_sybil_zero_vs_two_preserves_nominal_honest_count(base_config):
    out = []
    for s in (0, 2):
        cfg = make_cfg(
            base_config,
            clients=5,
            byzantine_f=1,
            sybil_identities=s,
            aggregator="fedavg",
            attack="none",
            rounds=1,
        )
        result, _ = _run_captured(cfg, n_participants=5 + s, rounds=1)
        rc = result["config"]
        out.append(
            {
                "s": s,
                "n_participants": rc["n_participants"],
                "byzantine_total": rc["byzantine_total"],
                "honest_clients": rc["honest_clients"],
                "byzantine_f": rc["byzantine_f"],
            }
        )
    assert out[0] == {"s": 0, "n_participants": 5, "byzantine_total": 1, "honest_clients": 4, "byzantine_f": 1}
    assert out[1] == {"s": 2, "n_participants": 7, "byzantine_total": 3, "honest_clients": 4, "byzantine_f": 1}
    # Changing Sybil count does not change nominal f or the honest nominal count.
    assert out[0]["byzantine_f"] == out[1]["byzantine_f"] == 1
    assert out[0]["honest_clients"] == out[1]["honest_clients"] == 4


# ---------------------------------------------------------------------------
# Aggregator correctness / robustness sanity / extensible interface
# ---------------------------------------------------------------------------


def _states(n: int, seed: int = 0, offset: float = 0.0) -> list[dict[str, torch.Tensor]]:
    g = torch.Generator().manual_seed(seed)
    return [{"w": torch.randn(6, generator=g) * 0.5 + offset + 0.01 * i} for i in range(n)]


def _mean(states, weights=None):
    if weights is None:
        weights = [1.0 / len(states)] * len(states)
    return {
        k: sum(w * s[k] for w, s in zip(weights, states))
        for k in states[0]
    }


def _median(states):
    out = {}
    for k in states[0]:
        stack = torch.stack([s[k] for s in states], dim=0)
        s, _ = torch.sort(stack, dim=0)
        n = stack.shape[0]
        out[k] = s[n // 2] if n % 2 else (s[n // 2 - 1] + s[n // 2]) / 2
    return out


def _trimmed(states, f):
    out = {}
    for k in states[0]:
        stack = torch.stack([s[k] for s in states], dim=0)
        s, _ = torch.sort(stack, dim=0)
        out[k] = s[f : len(states) - f].mean(dim=0)
    return out


def test_aggregator_correctness():
    states = _states(6, seed=1)
    # FedAvg equal / weighted
    assert torch.allclose(ra.FedAvgAggregator().aggregate(states, 0).avg["w"], _mean(states)["w"])
    weights = [1.0, 2.0, 3.0, 0.5, 1.5, 1.0]
    assert torch.allclose(
        ra.FedAvgAggregator().aggregate(states, 0, weights=weights).avg["w"],
        _mean(states, weights)["w"],
    )
    # FedNova requires weights and matches the weighted mean
    with pytest.raises(ValueError, match="requires per-client data-size weights"):
        ra.FedNovaAggregator().aggregate(states, 0)
    assert torch.allclose(
        ra.FedNovaAggregator().aggregate(states, 0, weights=weights).avg["w"],
        _mean(states, weights)["w"],
    )
    # Multi-Krum selects n-f and averages exactly the selected indices
    res = ra.MultiKrumAggregator().aggregate(states, 2)
    assert len(res.selected) == 4
    assert torch.allclose(res.avg["w"], _mean([states[i] for i in res.selected])["w"])
    # f=0 selects everyone and equals FedAvg
    res0 = ra.MultiKrumAggregator().aggregate(states, 0)
    assert set(res0.selected) == set(range(6))
    assert torch.allclose(res0.avg["w"], _mean([states[i] for i in res0.selected])["w"])
    with pytest.raises(ValueError, match="requires f < n"):
        ra.MultiKrumAggregator().aggregate(states, 6)
    # Coordinate Median matches the manual per-coordinate median
    cm = ra.CoordinateMedianAggregator().aggregate(states, 2)
    assert torch.allclose(cm.avg["w"], _median(states)["w"])
    with pytest.raises(ValueError, match="f < n/2"):
        ra.CoordinateMedianAggregator().aggregate(states, 3)  # 2*3 >= 6
    with pytest.raises(ValueError, match="does not accept weights"):
        ra.CoordinateMedianAggregator().aggregate(states, 1, weights=weights)
    # Trimmed Mean matches the manual per-coordinate trimmed mean
    for f in (1, 2):
        tm = ra.TrimmedMeanAggregator().aggregate(states, f)
        assert torch.allclose(tm.avg["w"], _trimmed(states, f)["w"])
    with pytest.raises(ValueError, match="trimmed mean requires"):
        ra.TrimmedMeanAggregator().aggregate(_states(5, seed=2), 3)
    with pytest.raises(ValueError, match="does not accept weights"):
        ra.TrimmedMeanAggregator().aggregate(states, 1, weights=weights)
    # Registry and unknown name
    assert set(ra.supported_aggregators()) >= {
        "fedavg", "fednova", "multi-krum", "coordinate-median", "trimmed-mean"
    }
    with pytest.raises(ValueError, match="unsupported aggregator"):
        ra.get_aggregator("bogus")
    # Extensible interface: a custom subclass registers and is selected by name.
    class _FirstStateAggregator(ra.Aggregator):
        name = "first-state-test"

        def aggregate(self, states, f, weights=None):
            return ra.AggregationResult(
                avg=states[0], selected=list(range(len(states))), method=self.name, f=f, n=len(states)
            )

    original = dict(ra.AGGREGATORS)
    try:
        ra.register_aggregator(_FirstStateAggregator)
        custom = ra.get_aggregator("first-state-test")
        assert torch.equal(custom.aggregate(states, 0).avg["w"], states[0]["w"])
        assert "first-state-test" in ra.supported_aggregators()
    finally:
        ra.AGGREGATORS.clear()
        ra.AGGREGATORS.update(original)


def test_aggregator_robustness_sanity():
    """Synthetic n=20, f=6: robust rules must beat FedAvg under strong attacks."""
    n, f, d = 20, 6, 8

    def states_for(seed: int, attack: str) -> list[dict[str, torch.Tensor]]:
        g = torch.Generator().manual_seed(seed)
        base = torch.randn(d, generator=g) * 0.5
        honest = [base + 0.5 + torch.randn(d, generator=g) * 0.05 for _ in range(n - f)]
        if attack == "scale":
            byz = [base + 10.0 * (h - base) for h in honest[:f]]
        elif attack == "sign-flip":
            byz = [base - 10.0 * (h - base) for h in honest[:f]]
        elif attack == "gaussian":
            byz = [base + torch.randn(d, generator=g) * 1.0 for _ in range(f)]
        elif attack == "alie":
            direction = torch.randn(d, generator=g)
            direction = direction / direction.norm()
            byz = [base + 5.0 * direction for _ in range(f)]
        else:
            raise AssertionError(attack)
        flat = [s.clone() for s in honest] + [s.clone() for s in byz]
        return [{"w": x} for x in flat]

    def err(agg, honest_mean):
        return float(torch.norm(agg["w"] - honest_mean["w"]))

    for attack in ("scale", "sign-flip", "gaussian", "alie"):
        for seed in range(5):
            sts = states_for(seed, attack)
            honest_mean = ra._average(sts[: n - f])
            fed = err(ra.FedAvgAggregator().aggregate(sts, f).avg, honest_mean)
            krum = err(ra.MultiKrumAggregator().aggregate(sts, f).avg, honest_mean)
            cm = err(ra.CoordinateMedianAggregator().aggregate(sts, f).avg, honest_mean)
            tm = err(ra.TrimmedMeanAggregator().aggregate(sts, f).avg, honest_mean)
            assert max(krum, cm, tm) < 0.5 * max(fed, 1e-9), (attack, seed, fed, krum, cm, tm)
            assert max(krum, cm, tm) < 0.5, (attack, seed, krum, cm, tm)


# ---------------------------------------------------------------------------
# No-vacuity: attacks change the no-BFT result; aggregators are exercised
# ---------------------------------------------------------------------------


def test_no_vacuous_attacks_on_baseline(base_config):
    none_cfg = make_cfg(base_config, clients=6, byzantine_f=2, sybil_identities=1,
                        aggregator="fedavg", attack="none", rounds=2)
    none = fed_eval.run_config(none_cfg, verbose=False)
    for attack, params in (
        ("label-flip", {"label_flip_frac": 0.5}),
        ("scale", {"scale": 10.0}),
        ("sign-flip", {}),
        ("gaussian", {"gaussian_sigma": 2.0}),
        ("alie", {"alie_scale": 10.0}),
    ):
        cfg = make_cfg(base_config, clients=6, byzantine_f=2, sybil_identities=1,
                       aggregator="fedavg", attack=attack, rounds=2, **params)
        res = fed_eval.run_config(cfg, verbose=False)
        assert abs(res["delta"] - none["delta"]) > 1e-6, attack


def test_no_vacuous_aggregators_under_strong_attack(base_config):
    none_cfg = make_cfg(base_config, clients=6, byzantine_f=2, sybil_identities=1,
                        attack="none", rounds=2, scale=10.0)
    none = fed_eval.run_config(none_cfg, verbose=False)
    for agg in ("fedavg", "multi-krum", "coordinate-median", "trimmed-mean"):
        cfg = make_cfg(base_config, clients=6, byzantine_f=2, sybil_identities=1,
                       aggregator=agg, attack="sign-flip", rounds=2)
        res = fed_eval.run_config(cfg, verbose=False)
        # The aggregator is the requested one and the run is non-vacuous: the
        # Byzantine are either excluded (Krum) or included in the computation
        # (CM/TM/FedAvg), and the result is recorded with a real delta.
        assert res["config"]["effective_aggregation"] == agg
        assert res["byz_summary"] is not None
        if agg == "multi-krum":
            # Strong sign-flip: Krum should exclude the Byzantine (retention 1.0).
            assert res["byz_summary"]["byz_included_mean"] == 0.0
        else:
            # CM/TM/FedAvg use all active clients by construction.
            assert res["byz_summary"]["byz_included_mean"] == float(3)
        # The robust rule's delta is recorded and is a finite number.
        assert math.isfinite(res["delta"])
        if agg == "fedavg":
            # The no-BFT baseline is strongly affected by the same attack.
            assert abs(res["delta"] - none["delta"]) > 1e-6


# ---------------------------------------------------------------------------
# 63-run baseline regression: default grid, new flags, pre-Phase-3 fixture
# ---------------------------------------------------------------------------


def test_63_runner_default_grid_dry_run(base_config):
    proc = subprocess.run(
        [sys.executable, str(FED_EVAL_DIR / "run_fed_eval.py"), "--dry-run", "--print-configs"],
        cwd=FED_EVAL_DIR, capture_output=True, text=True, check=True,
    )
    configs = json.loads(proc.stdout)
    assert len(configs) == 63
    assert len({(c["method"], c["attack"], c["seed"]) for c in configs}) == 63
    assert {c["method"] for c in configs} == {
        "fedavg", "fedprox:0.01", "fedprox:0.1", "fedprox:1.0", "scaffold", "fednova", "multi-krum"
    }
    assert {c["attack"] for c in configs} == {"none", "label-flip", "scale"}
    assert {c["seed"] for c in configs} == {42, 43, 44}
    # Defaults preserve DP/SecAgg/F/S/aggregator behavior.
    assert all(c["dp_mode"] == "none" for c in configs)
    assert all(c["secagg_mode"] == "none" for c in configs)
    assert all(c["byzantine_f"] == 1 and c["sybil_identities"] == 0 for c in configs)
    assert all(c["byzantine_clients"] == 1 and c["sybil_clients"] == 0 for c in configs)
    assert all(c["aggregator"] is None for c in configs)
    assert configs[0]["method"] == "fedavg" and configs[0]["attack"] == "none" and configs[0]["seed"] == 42
    assert configs[-1]["method"] == "multi-krum" and configs[-1]["attack"] == "scale" and configs[-1]["seed"] == 44


def test_63_runner_new_flags_and_separation(base_config):
    def dry(args):
        proc = subprocess.run(
            [sys.executable, str(FED_EVAL_DIR / "run_fed_eval.py"), "--dry-run", "--print-configs", *args],
            cwd=FED_EVAL_DIR, capture_output=True, text=True, check=True,
        )
        return json.loads(proc.stdout)

    primary = dry(["--byzantine-f", "2", "--sybil-identities", "1"])
    assert primary[0]["byzantine_f"] == 2 and primary[0]["sybil_identities"] == 1
    assert primary[0]["byzantine_clients"] == 2 and primary[0]["sybil_clients"] == 1
    legacy = dry(["--byzantine-clients", "2", "--sybil-clients", "1"])
    assert legacy[0]["byzantine_f"] == 2 and legacy[0]["sybil_identities"] == 1
    agg = dry(["--aggregator", "trimmed-mean"])
    assert agg[0]["aggregator"] == "trimmed-mean"
    # F and Sybil are independent axes in the generated grid.
    f_only = dry(["--byzantine-f", "2"])
    s_only = dry(["--sybil-identities", "3"])
    assert f_only[0]["byzantine_f"] == 2 and f_only[0]["sybil_identities"] == 0
    assert s_only[0]["byzantine_f"] == 1 and s_only[0]["sybil_identities"] == 3
    # Conflicts are explicit failures.
    proc = subprocess.run(
        [sys.executable, str(FED_EVAL_DIR / "run_fed_eval.py"), "--dry-run",
         "--byzantine-f", "2", "--byzantine-clients", "3"],
        cwd=FED_EVAL_DIR, capture_output=True, text=True,
    )
    assert proc.returncode != 0
    assert "conflict" in (proc.stdout + proc.stderr).lower()


def test_default_path_matches_pre_phase3_fixture(base_config):
    fixture_path = TESTS_DIR / "fixtures" / "p0_default_tiny_expected.json"
    fixture = json.loads(fixture_path.read_text(encoding="utf-8"))
    cfg = dict(fixture["config"])
    cfg.update({"byzantine_f": 1, "sybil_identities": 0, "aggregator": None})
    result = fed_eval.run_config(cfg, verbose=False)
    # Pre-Phase-3 regression guard, not a bitwise golden file: tiny float32
    # builds drift by ~2e-7 across torch/CPU versions.
    assert result["fedavg"]["val"]["nats_per_token"] == pytest.approx(
        fixture["fedavg_val"], abs=1e-6
    )
    assert result["delta"] == pytest.approx(fixture["delta"], abs=1e-6)
    assert len(result["fedavg"]["round_metrics"]) == len(fixture["round_metrics"])
    for got, want in zip(result["fedavg"]["round_metrics"], fixture["round_metrics"]):
        for key in ("val", "client_drift_norm", "aggregation", "multi_krum_selected",
                    "wan_active_clients", "clients"):
            if key not in want:
                continue
            if key == "val":
                assert got[key]["nats_per_token"] == pytest.approx(
                    want[key]["nats_per_token"], abs=1e-6
                )
                assert got[key]["tokens"] == want[key]["tokens"]
                assert got[key]["bytes"] == want[key]["bytes"]
            elif isinstance(want[key], float):
                assert got[key] == pytest.approx(want[key], abs=1e-6, nan_ok=True)
            elif key == "clients":
                assert len(got[key]) == len(want[key])
                for got_client, want_client in zip(got[key], want[key]):
                    assert got_client["client"] == want_client["client"]
                    assert got_client["windows"] == want_client["windows"]
                    assert got_client["loss"] == pytest.approx(
                        want_client["loss"], abs=1e-6
                    )
            else:
                assert got[key] == want[key]


# ---------------------------------------------------------------------------
# Failure handling for unsupported combinations
# ---------------------------------------------------------------------------


def test_failure_handling_unsupported_combinations(base_config):
    # Trimmed mean needs n >= 2f+1.
    with pytest.raises(ValueError, match="requires n >= 2f \\+ 1"):
        fed_eval.run_config(make_cfg(base_config, clients=5, byzantine_f=3, aggregator="trimmed-mean",
                                    sybil_identities=0, rounds=1), verbose=False)
    # f >= n is invalid.
    with pytest.raises(ValueError, match="byzantine_f must be smaller"):
        fed_eval.run_config(make_cfg(base_config, clients=5, byzantine_f=5, aggregator="fedavg",
                                    sybil_identities=0, rounds=1), verbose=False)
    # DP-SGD rejects attacks/Sybil (outside the accounted mechanism).
    with pytest.raises(ValueError, match="requires --attack=none"):
        fed_eval.run_config(make_cfg(base_config, clients=5, byzantine_f=1, aggregator="fedavg",
                                    attack="label-flip", dp_mode="dp-sgd", dp_clip=1.0,
                                    dp_noise_multiplier=0.1, dp_batch_size=16, rounds=1), verbose=False)
    with pytest.raises(ValueError, match="Sybil"):
        fed_eval.run_config(make_cfg(base_config, clients=5, byzantine_f=1, sybil_identities=1,
                                    aggregator="fedavg", attack="none", dp_mode="dp-sgd",
                                    dp_clip=1.0, dp_noise_multiplier=0.1, dp_batch_size=16,
                                    rounds=1), verbose=False)
    # Secure aggregation is FedAvg-only.
    with pytest.raises(ValueError, match="only supported with FedAvg"):
        fed_eval.run_config(make_cfg(base_config, clients=5, byzantine_f=1, aggregator="trimmed-mean",
                                    sybil_identities=0, secagg_mode="toy", rounds=1), verbose=False)
    # Unknown aggregator via the registry.
    with pytest.raises(ValueError, match="unsupported aggregator"):
        ra.get_aggregator("bogus")


def test_matrix_runner_records_failure_and_exits_two(tmp_path):
    cfg = {
        "presets": {
            "mixed": {
                "n_clients": [5],
                "byzantine_f": {"5": [1, 4]},
                "sybil_identities": [0],
                "aggregators": ["fedavg", "trimmed-mean"],
                "attacks": ["none"],
                "seeds": [42],
                "template": {
                    "method": "fedavg", "rounds": 1, "clients": 5,
                    "central_epochs": 1, "local_epochs": 1, "batch_size": 16, "lr": 0.01,
                    "weight_decay": 0.0, "seq_len": 32, "d_model": 32, "n_layers": 1,
                    "n_heads": 2, "ffn_dim": 64, "dropout": 0.0, "val_fraction": 0.1,
                    "data_limit": 128, "label_flip_frac": 0.2, "scale": 5.0,
                    "gaussian_sigma": 0.5, "alie_scale": 2.0, "alie_target": "global",
                    "secagg_mode": "none", "dp_mode": "none", "threads": 1,
                    "device": "cpu", "equal_clients": False, "bft_protection": False,
                },
            }
        }
    }
    cfg_path = tmp_path / "mixed.json"
    cfg_path.write_text(json.dumps(cfg), encoding="utf-8")
    outdir = tmp_path / "out"
    proc = subprocess.run(
        [sys.executable, str(FED_EVAL_DIR / "run_byz_matrix.py"),
         "--config", str(cfg_path), "--preset", "mixed", "--outdir", str(outdir),
         "--parallel", "2", "--quiet"],
        cwd=FED_EVAL_DIR, capture_output=True, text=True,
    )
    assert proc.returncode == 2, proc.stdout + proc.stderr
    results = json.loads((outdir / "results.json").read_text(encoding="utf-8"))
    assert results["matrix"]["failed_runs"] == 1
    assert len(results["failures"]) == 1
    failed = [c for c in results["cells"] if c["status"] == "failed"]
    ok = [c for c in results["cells"] if c["status"] == "ok"]
    assert len(failed) == 1 and len(ok) == 3
    assert "2f + 1" in results["failures"][0]["error"]
    # The valid cells are still present and complete.
    assert all(c["n_seeds"] == 1 for c in ok)


def test_matrix_runner_attack_impact_and_baseline_columns(tmp_path):
    """Attack impact must be paired against the same cell's attack=none row."""
    cfg = {
        "presets": {
            "impact": {
                "n_clients": [5],
                "byzantine_f": {"5": [1]},
                "sybil_identities": [0],
                "aggregators": ["fedavg", "trimmed-mean"],
                "attacks": ["none", "sign-flip"],
                "seeds": [42],
                "template": {
                    "method": "fedavg", "rounds": 1, "clients": 5,
                    "central_epochs": 1, "local_epochs": 1, "batch_size": 16, "lr": 0.01,
                    "weight_decay": 0.0, "seq_len": 32, "d_model": 32, "n_layers": 1,
                    "n_heads": 2, "ffn_dim": 64, "dropout": 0.0, "val_fraction": 0.1,
                    "data_limit": 128, "label_flip_frac": 0.2, "scale": 5.0,
                    "gaussian_sigma": 0.5, "alie_scale": 2.0, "alie_target": "global",
                    "secagg_mode": "none", "dp_mode": "none", "threads": 1,
                    "device": "cpu", "equal_clients": False, "bft_protection": False,
                },
            }
        }
    }
    cfg_path = tmp_path / "impact.json"
    cfg_path.write_text(json.dumps(cfg), encoding="utf-8")
    outdir = tmp_path / "out"
    proc = subprocess.run(
        [sys.executable, str(FED_EVAL_DIR / "run_byz_matrix.py"),
         "--config", str(cfg_path), "--preset", "impact", "--outdir", str(outdir),
         "--parallel", "2", "--quiet"],
        cwd=FED_EVAL_DIR, capture_output=True, text=True,
    )
    assert proc.returncode == 0, proc.stdout + proc.stderr
    import csv

    rows = list(csv.DictReader((outdir / "summary.csv").open(newline="", encoding="utf-8")))

    def row(agg, attack):
        matches = [
            r for r in rows
            if r["aggregator"] == agg and r["attack"] == attack
        ]
        assert len(matches) == 1, (agg, attack, len(matches))
        return matches[0]

    fed_none = row("fedavg", "none")
    fed_sign = row("fedavg", "sign-flip")
    tm_none = row("trimmed-mean", "none")
    tm_sign = row("trimmed-mean", "sign-flip")
    # None rows have zero impact by construction.
    assert float(fed_none["attack_impact_mean"]) == 0.0
    assert float(tm_none["attack_impact_mean"]) == 0.0
    # Non-none rows carry a paired impact and the FedAvg no-BFT baseline.
    assert fed_sign["attack_impact_mean"] != ""
    assert tm_sign["attack_impact_mean"] != ""
    assert float(fed_sign["attack_impact_mean"]) == pytest.approx(
        float(fed_sign["delta_mean"]) - float(fed_none["delta_mean"]), abs=1e-6
    )
    assert float(tm_sign["attack_impact_mean"]) == pytest.approx(
        float(tm_sign["delta_mean"]) - float(tm_none["delta_mean"]), abs=1e-6
    )
    assert float(tm_sign["baseline_delta_mean"]) == pytest.approx(
        float(fed_sign["delta_mean"]), abs=1e-9
    )
    assert float(tm_sign["robust_vs_baseline_mean"]) == pytest.approx(
        float(tm_sign["delta_mean"]) - float(fed_sign["delta_mean"]), abs=1e-9
    )


# ---------------------------------------------------------------------------
# Matrix runner outputs / plot script / full grid config
# ---------------------------------------------------------------------------


def test_matrix_runner_smoke_outputs_and_plot(tmp_path):
    outdir = tmp_path / "out"
    proc = subprocess.run(
        [sys.executable, str(FED_EVAL_DIR / "run_byz_matrix.py"),
         "--preset", "smoke", "--max-configs", "12", "--outdir", str(outdir),
         "--parallel", "4", "--quiet"],
        cwd=FED_EVAL_DIR, capture_output=True, text=True, timeout=300,
    )
    assert proc.returncode == 0, proc.stdout + proc.stderr
    for name in ("results.json", "summary.csv", "runs.csv", "runs.jsonl", "matrix_meta.json"):
        assert (outdir / name).exists(), name
    results = json.loads((outdir / "results.json").read_text(encoding="utf-8"))
    assert results["matrix"]["expected_runs"] == 12
    assert results["matrix"]["ok_runs"] == 12
    assert results["matrix"]["failed_runs"] == 0
    assert results["matrix"]["complete"] is True
    # Provenance / environment / template in artifacts.
    assert len(results["git"]["git_sha"]) == 40
    assert isinstance(results["git"]["git_dirty"], bool)
    assert results["environment"]["python"] and results["environment"]["torch"]
    assert results["template"]["rounds"] == 2
    # CSV schema includes the required honest-retention / impact / baseline columns.
    import csv

    with (outdir / "summary.csv").open(newline="", encoding="utf-8") as fh:
        rows = list(csv.DictReader(fh))
    assert len(rows) == 12
    required = {
        "n_clients", "sybil_identities", "byzantine_f", "aggregator", "attack",
        "n_seeds", "delta_mean", "honest_aggregation_retention_mean",
        "byz_included_mean", "attack_impact_mean", "baseline_delta_mean",
        "robust_vs_baseline_mean", "status",
    }
    assert required <= set(rows[0])
    assert all(r["status"] == "ok" for r in rows)
    # Every per-run record carries the full config and provenance.
    with (outdir / "runs.jsonl").open(encoding="utf-8") as fh:
        lines = [json.loads(line) for line in fh if line.strip()]
    assert len(lines) == 12
    rec = lines[0]["result"]
    assert rec["config"]["seed"] == 42
    assert rec["config"]["aggregator"] == "fedavg"
    assert "git" in rec["provenance"] and "hardware" in rec["provenance"]
    # Plot script produces valid SVGs and a summary table.
    plot = subprocess.run(
        [sys.executable, str(FED_EVAL_DIR / "plot_byz_matrix.py"),
         "--summary", str(outdir / "summary.csv"), "--outdir", str(outdir / "plots")],
        cwd=FED_EVAL_DIR, capture_output=True, text=True, check=True,
    )
    for name in ("byz_delta_by_aggregator.svg", "byz_honest_retention.svg",
                 "byz_robust_gain.svg", "summary.md"):
        assert (outdir / "plots" / name).exists(), name
    for svg in (outdir / "plots").glob("*.svg"):
        ET.parse(svg)  # valid XML
    assert "## Cells" in (outdir / "plots" / "summary.md").read_text(encoding="utf-8")


def test_full_preset_grid_config():
    preset = rbm.load_preset(FED_EVAL_DIR / "byz_matrix.json", "full")
    configs = rbm.build_configs(preset)
    assert len(configs) == 1440  # 2 n * 3 f * 2 Sybil * 4 agg * 6 attacks * 5 seeds
    cells = {rbm.cell_key(c) for c in configs}
    assert len(cells) == 288
    assert {c["clients"] for c in configs} == {10, 20}
    assert {c["byzantine_f"] for c in configs if c["clients"] == 10} == {1, 2, 3}
    assert {c["byzantine_f"] for c in configs if c["clients"] == 20} == {1, 4, 6}
    assert {c["sybil_identities"] for c in configs} == {0, 2}
    assert {c["aggregator"] for c in configs} == {
        "fedavg", "multi-krum", "coordinate-median", "trimmed-mean"
    }
    assert {c["attack"] for c in configs} == {
        "none", "label-flip", "scale", "sign-flip", "gaussian", "alie"
    }
    assert {c["seed"] for c in configs} == {42, 43, 44, 45, 46}
    # Every cell has 5 seeds and is complete in the grid description.
    from collections import Counter

    counts = Counter(rbm.cell_key(c) for c in configs)
    assert set(counts.values()) == {5}
    # Smoke preset: 1 n * 1 f * 2 Sybil * 4 agg * 6 attacks * 1 seed = 48.
    smoke = rbm.load_preset(FED_EVAL_DIR / "byz_matrix.json", "smoke")
    smoke_configs = rbm.build_configs(smoke)
    assert len(smoke_configs) == 48
    assert len({rbm.cell_key(c) for c in smoke_configs}) == 48
    # Invalid presets fail loudly instead of falling back.
    bad = json.loads(json.dumps(preset))
    bad["aggregators"] = ["bogus"]
    import tempfile

    with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False) as fh:
        json.dump({"presets": {"bad": bad}}, fh)
        bad_path = fh.name
    try:
        with pytest.raises(ValueError, match="unsupported aggregators"):
            rbm.load_preset(Path(bad_path), "bad")
    finally:
        Path(bad_path).unlink(missing_ok=True)


def test_alie_and_gaussian_determinism(base_config):
    for attack, params in (("alie", {"alie_scale": 5.0}), ("gaussian", {"gaussian_sigma": 1.0})):
        cfg = make_cfg(base_config, clients=6, byzantine_f=2, sybil_identities=1,
                       aggregator="fedavg", attack=attack, rounds=2, **params)
        r1 = fed_eval.run_config(cfg, verbose=False)
        r2 = fed_eval.run_config(cfg, verbose=False)
        assert r1["fedavg"]["val"]["nats_per_token"] == r2["fedavg"]["val"]["nats_per_token"]
        assert r1["delta"] == r2["delta"]
        assert len(r1["fedavg"]["round_metrics"]) == len(r2["fedavg"]["round_metrics"])
        for a, b in zip(r1["fedavg"]["round_metrics"], r2["fedavg"]["round_metrics"]):
            assert a["val"] == b["val"]
        # Different seeds should not be identical constants.
        cfg2 = dict(cfg, seed=cfg["seed"] + 1)
        r3 = fed_eval.run_config(cfg2, verbose=False)
        assert r3["delta"] != r1["delta"] or r3["fedavg"]["val"]["nats_per_token"] != r1["fedavg"]["val"]["nats_per_token"]