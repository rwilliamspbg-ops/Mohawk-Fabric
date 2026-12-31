# Phase status — Mohawk-Fabric fed_eval

Living checklist for the improvement roadmap. Phase 0 is verified locally; later phases are not started or only partially covered.

| Phase | Status | Notes / gates |
|---|---|---|
| 0 — Harden claims (CI + residuals) | **Complete and pushed** | 22 fast tests pass (Python 3.12 and 3.14); WAN link tests 3/3; slow P0 invariants 7 pass; residual max final 8.07e-3, max round 1.047e-2, round-1 0, bound 2e-2, pass; `CLAIM_BOUNDARY.md`; `fed-eval-p0.yml`; `make fed-eval-fast`. The WAN test import path was fixed for repo-root collection. |
| 1 — Real Secure Aggregation | **Implemented (skeleton), pushed** | `--secagg-mode=none\|toy\|native_secagg` (+ `flower_secagg` raises). Native path: quantized uint32 pairwise masks (X25519/HKDF), modular sum mod 2^32, abort-and-retry dropout, FedAvg only. Tests: 22 in `tests/test_secagg_native.py` (exactness 2/3/4/5/8 clients, dropout before/after masks, persistent-dropout error, int32 boundary, unsafe q_max/client-count rejection, clipping, non-float buffers, toy/none fixture pins). Benchmark: `bench_secagg_modes.py` → `results_p1_secagg/benchmark.json` (native matches plaintext to 0–2e-6 delta; toy full-run diverges by 6e-4–2.1e-3 from RNG-stream divergence; native ~43–66 ms/round vs ~0.8–1.8 ms toy). Threat model in `P11_SECURE_AGGREGATION.md`: skeleton, single process, semi-honest only, no malicious-client defense/DP; Flower SecAgg+ integration blocked in flwr 1.47.0 (workflow not wired into public `ServerApp`), so `flower_secagg` raises instead of claiming. NOT production SecAgg. |
| 2 — Proper DP | **Implemented (not pushed)** | `--dp-mode {none,update-noise,dp-sgd}`; dp-sgd = per-example L2 clip + Gaussian noise `sigma*C` on the clipped sum + Poisson sampling + integer-order sampled-Gaussian RDP (max_order default 256), FedAvg-only/attack=none/dropout=0/no BFT; epsilon solved or computed per client/worst-case. update-noise remains non-accounting (`epsilon=None`). Tests: 16 in `tests/test_dp_sgd_phase2.py` (14 fast, 2 slow), including legacy-flag defaults to non-accounting update-noise, the TF Privacy reference, clipping loop reference, sigma=0 manual step, plan/accountant consistency, failure modes, none regression bit-identical to HEAD, matrix default none/DP labels/BFT failure, and toy/native composition. Benchmark: `bench_dp_modes.py` -> `results_p2_dp_sgd/mode_matrix.json` + `epsilon_table.csv` (7 modes; dp-sgd sigma 1.0 eps 13.025 val 3.2053 vs none 2.9076; epsilon-3 solved sigma 2.6587; native verified, quant err 7.53e-6). Not pushed; legacy flags without `--dp-mode` select update-noise, and the 63 matrix defaults to none. See `P2_DP_SGD.md` and `CLAIM_BOUNDARY.md`. |
| 3 — Byzantine / Sybil matrix | Not started | Multi-Krum/label-flip/scale/adaptive exist; need coordinate median/trimmed mean, sign-flip/Gaussian/adaptive, separate `--byzantine-f` vs `--sybil-identities`, n/f grids, ≥5 seeds, CSV/plots. |
| 4 — Networking realism | Partial | Application-level latency/loss and retransmission exist for `wan_fl.py` / `cross_wan_onstart.py`; real 3-client Korea–Bulgaria clean run exists. Need p50/p95 latency, active clients, abort rate, time-to-target, real TCP dropout/rate limit, multi-host run docs. |
| 5 — Stack fit | Not started | Need repro CLI/matrix runner, optional Flower Strategy/TEE adapter, fast CPU smoke and optional GPU nightly. |

## Current claim rules

- Do not call the toy mask path secure aggregation, SMPC, or a privacy proof.
- Do not call Gaussian update noise or the approximate epsilon a formal DP guarantee.
- `update-noise` is non-accounting: metadata `epsilon=None`, `accountant=none`,
  `per_example_clipping=false`; the legacy sigma heuristic is not a DP guarantee.
- `dp-sgd` is a mechanism-level integer-order sampled-Gaussian RDP claim under
  Poisson sampling, FedAvg-only, attack=none, dropout=0, no BFT, and the
  reported steps. It is not a product/deployment/participation-privacy
  guarantee; it excludes SecAgg quantization/dropout/malicious clients and
  PLD/fractional-alpha.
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
  experiments/fed_eval/tests/test_p0_security_wiring.py \
  experiments/fed_eval/tests/test_secagg_native.py
python experiments/fed_eval/measure_secure_residual.py
python experiments/fed_eval/bench_secagg_modes.py   # writes results_p1_secagg/benchmark.json
```

`make fed-eval-fast` runs the pytest gates (including `test_secagg_native.py`);
`make fed-eval-p1` adds the benchmark. Native mode requires `cryptography`
(`pip install cryptography`).

WAN message-layer tests (from repo root):

```bash
python -m pytest -q experiments/fed_eval/tests/test_wan_netem.py
```

Slow/full P0 invariants are separate and not part of the fast CI gate.

Phase 2 DP gate (fast mechanism/mode/matrix tests, then slow utility/benchmark):

```bash
python -m pytest -q experiments/fed_eval/tests/test_dp_sgd_phase2.py -m "not slow"
python -m pytest -q experiments/fed_eval/tests/test_dp_sgd_phase2.py -m slow
python experiments/fed_eval/bench_dp_modes.py --outdir experiments/fed_eval/results_p2_dp_sgd
```