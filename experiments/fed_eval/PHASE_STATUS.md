# Phase status — Mohawk-Fabric fed_eval

Living checklist for the improvement roadmap. Phase 0 is verified and pushed; Phase 3 is implemented locally with a full 1,440-run matrix (not pushed/merged); Phases 1/2 are implemented/pushed; Phases 4/5 are not started.

| Phase | Status | Notes / gates |
|---|---|---|
| 0 — Harden claims (CI + residuals) | **Complete and pushed** | 22 fast tests pass (Python 3.12 and 3.14); WAN link tests 3/3; slow P0 invariants 7 pass; residual max final 8.07e-3, max round 1.047e-2, round-1 0, bound 2e-2, pass; `CLAIM_BOUNDARY.md`; `fed-eval-p0.yml`; `make fed-eval-fast`. The WAN test import path was fixed for repo-root collection. |
| 1 — Real Secure Aggregation | **Implemented (skeleton), pushed** | `--secagg-mode=none\|toy\|native_secagg` (+ `flower_secagg` raises). Native path: quantized uint32 pairwise masks (X25519/HKDF), modular sum mod 2^32, abort-and-retry dropout, FedAvg only. Tests: 22 in `tests/test_secagg_native.py` (exactness 2/3/4/5/8 clients, dropout before/after masks, persistent-dropout error, int32 boundary, unsafe q_max/client-count rejection, clipping, non-float buffers, toy/none fixture pins). Benchmark: `bench_secagg_modes.py` → `results_p1_secagg/benchmark.json` (native matches plaintext to 0–2e-6 delta; toy full-run diverges by 6e-4–2.1e-3 from RNG-stream divergence; native ~43–66 ms/round vs ~0.8–1.8 ms toy). Threat model in `P11_SECURE_AGGREGATION.md`: skeleton, single process, semi-honest only, no malicious-client defense/DP; Flower SecAgg+ integration blocked in flwr 1.47.0 (workflow not wired into public `ServerApp`), so `flower_secagg` raises instead of claiming. NOT production SecAgg. |
| 2 — Proper DP | **Implemented (pushed)** | `--dp-mode {none,update-noise,dp-sgd}`; dp-sgd = per-example L2 clip + Gaussian noise `sigma*C` on the clipped sum + Poisson sampling + integer-order sampled-Gaussian RDP (max_order default 256), FedAvg-only/attack=none/dropout=0/no BFT; epsilon solved or computed per client/worst-case. update-noise remains non-accounting (`epsilon=None`). Tests: 16 in `tests/test_dp_sgd_phase2.py` (14 fast, 2 slow), including legacy-flag defaults to non-accounting update-noise, the TF Privacy reference, clipping loop reference, sigma=0 manual step, plan/accountant consistency, failure modes, none regression bit-identical to HEAD, matrix default none/DP labels/BFT failure, and toy/native composition. Benchmark: `bench_dp_modes.py` -> `results_p2_dp_sgd/mode_matrix.json` + `epsilon_table.csv` (7 modes; dp-sgd sigma 1.0 eps 13.025 val 3.2053 vs none 2.9076; epsilon-3 solved sigma 2.6587; native verified, quant err 7.53e-6). Pushed; legacy flags without `--dp-mode` select update-noise, and the 63 matrix defaults to none. See `P2_DP_SGD.md` and `CLAIM_BOUNDARY.md`. |
| 3 — Byzantine / Sybil matrix | **Implemented locally; not pushed/merged** | Extensible aggregators (`fedavg` baseline, `multi-krum`, `coordinate-median`, `trimmed-mean`; `fednova` also registered) and attacks (`none`, `label-flip`, `scale`, `sign-flip`, `gaussian`, `alie`) behind registries; separate `--byzantine-f` / `--sybil-identities` (Sybil = extra cloned Byzantine IDs appended after nominal clients, not replaced honest clients); `run_byz_matrix.py` + `byz_matrix.json` (full: n {10,20}, f {1,2,3}/{1,4,6}, Sybil {0,2}, 4 aggregators, 6 attacks, 5 seeds = 1,440 runs/288 cells; smoke: 48 runs/1 seed) + `plot_byz_matrix.py` + CSV schema (honest retention, attack impact, FedAvg no-BFT baseline comparison); 19 fast CPU tests (attacks on every Byzantine incl. Sybil, Sybil separation, aggregator correctness/robustness/extensibility, no-vacuity, 63 default dry-run + bitwise fixture, failure handling, runner outputs/plot, full grid config). Full matrix: 1,440/1,440 runs ok, 288 cells, 0 failures; artifacts `results_p3_byz/` (`runs.jsonl`, `runs.csv`, `summary.csv`, `results.json`, `matrix_meta.json`, `plots/`, `summary.md`). CI `.github/workflows/fed-eval-p3.yml` fast (19 tests + 12-config smoke/plot) and slow (dispatch/weekly full matrix); `make fed-eval-p3-fast` / `fed-eval-p3`. 63 default preserved: 63 configs, F=1/S=0, aggregator None, DP/SecAgg none; new flags optional; default path matches the pre-Phase-3 fixture bitwise (val/delta/round metrics incl. Multi-Krum score-order metadata). Residual: toy single-process; no BFT/Sybil-resistance/production/WAN/DP proof; Krum/CM/TM are synchronous toy rules with f<n / f<n/2 / n>=2f+1 requirements; ALIE is adaptive within a round, not an adversary-model proof; the matrix is a simulation, not a guarantee. See `P13_BYZANTINE_SYBIL.md` and `CLAIM_BOUNDARY.md`. |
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
- Coordinate Median/Trimmed Mean are synchronous toy rules requiring f < n/2 / n >= 2f+1; Multi-Krum requires f < n (the harness uses min(f, n-1)). Failures are recorded, not silently fallen back to FedAvg.
- The five poisoning attacks are toy rules; ALIE is adaptive within a round using honest updates, not an adversary-model/convergence proof. Sybil identities are extra cloned Byzantine IDs, not identity verification or a Sybil-resistance proof.
- The full Phase 3 matrix is a toy single-process aggregation/robustness sanity grid, not a BFT/Sybil-resistance/production/WAN/DP guarantee or a real deployment.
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

Phase 3 Byzantine/Sybil fast gate (and slow/full matrix):

```bash
python -m pytest -q experiments/fed_eval/tests/test_byz_matrix_p3.py
python experiments/fed_eval/run_byz_matrix.py --preset smoke --max-configs 12 \
  --outdir /tmp/byz_smoke --parallel 4 --quiet
python experiments/fed_eval/plot_byz_matrix.py --summary /tmp/byz_smoke/summary.csv \
  --outdir /tmp/byz_smoke/plots
# slow/full matrix (1,440 runs / 288 cells):
python experiments/fed_eval/run_byz_matrix.py --preset full \
  --outdir experiments/fed_eval/results_p3_byz --parallel 12
python experiments/fed_eval/plot_byz_matrix.py \
  --summary experiments/fed_eval/results_p3_byz/summary.csv \
  --outdir experiments/fed_eval/results_p3_byz/plots
```

`make fed-eval-p3-fast` runs the tests + 12-config smoke + plot; `make fed-eval-p3`
adds the slow full matrix + plots. CI: `.github/workflows/fed-eval-p3.yml` (fast job
and a dispatch/weekly slow job). The full matrix is not part of the fast gate.

