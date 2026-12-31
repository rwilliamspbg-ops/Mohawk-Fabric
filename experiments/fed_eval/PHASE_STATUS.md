# Phase status — Mohawk-Fabric fed_eval

Living checklist for the improvement roadmap. Phase 0 is verified locally; later phases are not started or only partially covered.

| Phase | Status | Notes / gates |
|---|---|---|
| 0 — Harden claims (CI + residuals) | **Complete and pushed** | 22 fast tests pass (Python 3.12 and 3.14); WAN link tests 3/3; slow P0 invariants 7 pass; residual max final 8.07e-3, max round 1.047e-2, round-1 0, bound 2e-2, pass; `CLAIM_BOUNDARY.md`; `fed-eval-p0.yml`; `make fed-eval-fast`. The WAN test import path was fixed for repo-root collection. |
| 1 — Real Secure Aggregation | Not started | Toy pairwise mask path remains a baseline only. Need `toy \| flower_secagg \| native_secagg`, plaintext-match, dropout, threat model, time/bytes comparison. |
| 2 — Proper DP | Not started | Current update noise is non-accounting. Need client-side DP-SGD, sampling-aware RDP/PLD accountant, flags, epsilon-utility tables. |
| 3 — Byzantine / Sybil matrix | Not started | Multi-Krum/label-flip/scale/adaptive exist; need coordinate median/trimmed mean, sign-flip/Gaussian/adaptive, separate `--byzantine-f` vs `--sybil-identities`, n/f grids, ≥5 seeds, CSV/plots. |
| 4 — Networking realism | Partial | Application-level latency/loss and retransmission exist for `wan_fl.py` / `cross_wan_onstart.py`; real 3-client Korea–Bulgaria clean run exists. Need p50/p95 latency, active clients, abort rate, time-to-target, real TCP dropout/rate limit, multi-host run docs. |
| 5 — Stack fit | Not started | Need repro CLI/matrix runner, optional Flower Strategy/TEE adapter, fast CPU smoke and optional GPU nightly. |

## Current claim rules

- Do not call the toy mask path secure aggregation, SMPC, or a privacy proof.
- Do not call Gaussian update noise or the approximate epsilon a formal DP guarantee.
- Do not call Multi-Krum a BFT proof or Sybil duplicates Sybil resistance.
- The WAN app-level loss is not IP-level packet loss; TCP retransmission is not the same as netem loss.
- Every new result must record seeds, git SHA/dirty status, hardware tag, torch/Python versions, config, and toy-vs-real status.

## Gate commands

Fast CPU gate (from repo root):

```bash
python -m pytest -q \
  experiments/fed_eval/tests/test_secure_agg.py \
  experiments/fed_eval/tests/test_secure_agg_same_state_exact.py \
  experiments/fed_eval/tests/test_secure_agg_deterministic.py \
  experiments/fed_eval/tests/test_p0_security_wiring.py
python experiments/fed_eval/measure_secure_residual.py
```

WAN message-layer tests (from repo root):

```bash
python -m pytest -q experiments/fed_eval/tests/test_wan_netem.py
```

Slow/full P0 invariants are separate and not part of the fast CI gate.