# FedAvg variant evaluation (63-run matrix)

Toy single-process simulation for the Mohawk-Fabric experiment. This is **not** a product FL deployment, WAN claim, or full-model training claim.

## Result

- **63/63 configurations completed, 0 failures** (7 methods × 3 attacks × 3 seeds).
- Model: 2,781,440 parameters; 3 clients; 10 communication rounds; Dirichlet α=1.0; 3 seeds (42/43/44); 6 centralized epochs; same data partition/model initialization across methods.
- Hardware: RTX 4090 (24 GB), torch 2.2.1 CUDA; CPU-only fallback is not representative.
- Outputs: `results.json`, `summary.csv`, `summary_chart.svg`, one JSON per config, and `run_63.log`.

The 63-run chart (`summary_chart.svg`) plots the mean signed delta vs. the centralized baseline by method and attack. Negative delta is better than centralized.

## Aggregate results

| method | attack | effective aggregation | centralized val | FedAvg val | signed delta |
|---|---|---|---:|---:|---:|
| `fedavg` | `label-flip` | `multi-krum` | 1.4461 ± 0.0129 | 1.6244 ± 0.1535 | +0.1783 ± 0.1414 |
| `fedavg` | `none` | `fedavg` | 1.4368 ± 0.0091 | 1.4710 ± 0.0029 | +0.0341 ± 0.0086 |
| `fedavg` | `scale` | `multi-krum` | 1.4456 ± 0.0146 | 1.5133 ± 0.0852 | +0.0677 ± 0.0875 |
| `fednova` | `label-flip` | `multi-krum` | 1.4399 ± 0.0135 | 1.6229 ± 0.1481 | +0.1829 ± 0.1346 |
| `fednova` | `none` | `fednova` | 1.4454 ± 0.0098 | 1.4495 ± 0.0104 | +0.0041 ± 0.0200 |
| `fednova` | `scale` | `multi-krum` | 1.4437 ± 0.0177 | 1.5178 ± 0.0907 | +0.0741 ± 0.0967 |
| `fedprox:0.01` | `label-flip` | `multi-krum` | 1.4450 ± 0.0130 | 1.8527 ± 0.0644 | +0.4077 ± 0.0695 |
| `fedprox:0.01` | `none` | `fedavg` | 1.4422 ± 0.0107 | 1.8287 ± 0.0189 | +0.3865 ± 0.0173 |
| `fedprox:0.01` | `scale` | `multi-krum` | 1.4422 ± 0.0109 | 1.8535 ± 0.0665 | +0.4113 ± 0.0707 |
| `fedprox:0.1` | `label-flip` | `multi-krum` | 1.4435 ± 0.0117 | 2.5072 ± 0.0044 | +1.0637 ± 0.0120 |
| `fedprox:0.1` | `none` | `fedavg` | 1.4389 ± 0.0069 | 2.5039 ± 0.0095 | +1.0650 ± 0.0135 |
| `fedprox:0.1` | `scale` | `multi-krum` | 1.4435 ± 0.0027 | 2.5035 ± 0.0047 | +1.0600 ± 0.0072 |
| `fedprox:1.0` | `label-flip` | `multi-krum` | 1.4483 ± 0.0132 | 3.0321 ± 0.0034 | +1.5839 ± 0.0158 |
| `fedprox:1.0` | `none` | `fedavg` | 1.4431 ± 0.0044 | 3.0267 ± 0.0039 | +1.5836 ± 0.0006 |
| `fedprox:1.0` | `scale` | `multi-krum` | 1.4401 ± 0.0125 | 3.0260 ± 0.0034 | +1.5859 ± 0.0091 |
| `multi-krum` | `label-flip` | `multi-krum` | 1.4411 ± 0.0067 | 1.6214 ± 0.1501 | +0.1802 ± 0.1435 |
| `multi-krum` | `none` | `multi-krum` | 1.4436 ± 0.0105 | 1.6117 ± 0.0505 | +0.1681 ± 0.0440 |
| `multi-krum` | `scale` | `multi-krum` | 1.4437 ± 0.0124 | 1.5155 ± 0.0861 | +0.0718 ± 0.0889 |
| `scaffold` | `label-flip` | `multi-krum` | 1.4442 ± 0.0065 | 3.3221 ± 0.0147 | +1.8780 ± 0.0203 |
| `scaffold` | `none` | `fedavg` | 1.4449 ± 0.0115 | 3.3313 ± 0.0282 | +1.8864 ± 0.0204 |
| `scaffold` | `scale` | `multi-krum` | 1.4442 ± 0.0093 | 4.5364 ± 2.0600 | +3.0922 ± 2.0520 |

`fedavg`/`fedprox`/`scaffold`/`fednova` attack rows use Multi-Krum when `bft_protection=true`, as required by the experimental protocol. `multi-krum` always uses Multi-Krum. `fedavg` with no attack uses FedAvg. Thus attack rows are robust-aggregation results, not vulnerable FedAvg results.

Key observations from this matrix:

- FedAvg no-attack: **+0.0341 ± 0.0086** nats/token, consistent with the PR #23 baseline (~+0.032).
- FedNova no-attack: **+0.0041 ± 0.0200**, the best no-attack delta here.
- FedProx μ=0.01/0.1/1.0 no-attack: **+0.3865 / +1.0650 / +1.5836**; the proximal term is strongly active at this toy model size/learning rate.
- SCAFFOLD no-attack: **+1.8864 ± 0.0204**; this implementation is a control-variate approximation, not a full SCAFFOLD reproduction.
- Multi-Krum no-attack: **+0.1681 ± 0.0440**.
- With BFT ON and a Byzantine attack, FedAvg/FedProx/SCAFFOLD/FedNova rows are Multi-Krum; e.g. FedAvg label-flip **+0.1783 ± 0.1414**, FedAvg scale **+0.0677 ± 0.0875**, Multi-Krum label-flip **+0.1802 ± 0.1435**, Multi-Krum scale **+0.0718 ± 0.0889**.

## Files

- `fed_eval.py`: single-configuration trainer/aggregation implementation.
- `run_fed_eval.py`: matrix runner, aggregation, CSV, and SVG chart.
- `results_63/results.json`: machine-readable all configs + aggregate.
- `results_63/summary.csv`: aggregate table.
- `results_63/summary_chart.svg`: chart.
- `results_63/<method>__<attack>__<seed>.json`: per-config round metrics, drift, communication volume, wall time, parameters.
- `results_63/run_63.log`: remote runner log.
- `dp_accountant.py`, `dp_sgd.py`: integer-order sampled-Gaussian RDP accountant and DP-SGD local trainer/planner.
- `bench_dp_modes.py`, `P2_DP_SGD.md`: Phase 2 mode/epsilon benchmark and report.
- `results_p2_dp_sgd/mode_matrix.json`, `epsilon_table.csv`: Phase 2 benchmark artifacts.
- `tests/test_dp_sgd_phase2.py`: Phase 2 DP mechanism/accountant/mode/failure/regression tests (16: 14 fast, 2 slow).
- `robust_aggregation.py`: extensible aggregator registry/interface (`fedavg`, `fednova`, `multi-krum`, `coordinate-median`, `trimmed-mean`) and the AggregationResult contract.
- `byz_attacks.py`: attack hooks/registry (`none`, `label-flip`, `scale`, `sign-flip`, `gaussian`, `alie`) and validation.
- `run_byz_matrix.py` + `byz_matrix.json`: Phase 3 matrix runner/config (full 1,440-run/288-cell preset; smoke 48-run preset), CSV/JSONL/JSON artifacts, failure recording, exit codes.
- `plot_byz_matrix.py`: dependency-free SVG plots (delta, honest retention, robust-vs-baseline) + `summary.md`.
- `tests/test_byz_matrix_p3.py`: 19 fast CPU tests (attack wiring incl. Sybil, Sybil separation, aggregator correctness/robustness/extensibility, no-vacuity, 63 default dry-run/bitwise fixture, failure handling, runner outputs/plot, full grid config).
- `results_p3_byz/`: full matrix artifacts (runs.jsonl/runs.csv/summary.csv/results.json/matrix_meta.json/plots/summary.md).
- `.github/workflows/fed-eval-p3.yml`: fast (19 tests + 12-config smoke/plot) and slow (dispatch/weekly full matrix) jobs; Makefile `fed-eval-p3-fast` / `fed-eval-p3` targets.

## Reproduce

```bash
python experiments/fed_eval/run_fed_eval.py \
  --seeds 42 43 44 \
  --methods fedavg,fedprox:0.01,fedprox:0.1,fedprox:1.0,scaffold,fednova,multi-krum \
  --attacks none,label-flip,scale \
  --alpha 1.0 --rounds 10 --clients 3 --central-epochs 6 \
  --device cuda --outdir results_63
```

For CPU smoke tests, use `--device cpu` and a tiny model/rounds; the full matrix is GPU-oriented.

## P0 gates / claim boundary

Phase 0 adds fast CPU gates and a bounded full-run residual; it does not add real SecAgg, DP-SGD, new aggregators, or WAN protocol changes. See [CLAIM_BOUNDARY.md](CLAIM_BOUNDARY.md) for the single claim boundary, reproduction metadata, and what is not claimed.

```bash
python -m pytest -q \
  tests/test_secure_agg.py \
  tests/test_secure_agg_same_state_exact.py \
  tests/test_secure_agg_deterministic.py \
  tests/test_p0_security_wiring.py
python measure_secure_residual.py
```

The residual gate uses a fixed tiny config (3 clients, 3 rounds, `data_limit=256`, seeds 42/43/44) with a 2e-2 bound; measured max final 8.07e-3, max round 1.047e-2, round-1 0 on CPU torch 2.14.1+cpu. The residual includes RNG-stream divergence from mask generation, so it is not bitwise; the same-state test is the aggregation-level gate. The toy mask path pairs disjoint clients and leaves an odd-count last client unmasked.


## Phase 1 — secure aggregation modes

`--secagg-mode` selects the aggregation path end to end (single run in `fed_eval.py`,
matrix in `run_fed_eval.py`):

| mode | behavior | status |
|---|---|---|
| `none` | plaintext FedAvg; matrix default, preserves the 63-run baseline | existing |
| `toy` | additive pairwise masks in one process (odd counts leave the last client unmasked; no dropout handling; RNG-stream divergence vs plain) | **baseline only, not secure aggregation** |
| `native_secagg` | quantized uint32 pairwise masks with X25519/HKDF-derived keys, modular sum mod 2^32, abort-and-retry dropout, FedAvg only | **single-process protocol skeleton**, semi-honest assumptions only |
| `flower_secagg` | raises `NotImplementedError`: Flower SecAgg+/SecAgg+ integration is blocked in `flwr` 1.47.0 (the `SecAggPlusWorkflow` is not wired into the public `ServerApp` API) | not implemented |

Native mode matches the plaintext mean within `0.5/q_scale` (default `7.63e-6`)
per element, with bitwise modular exactness (`mask_sum_is_zero_modulus`), and
reports per-round attempts, live/dropped client ids, payload/handshake bytes, and
the quantization error. Dropout is defined: before masks = exclude and average
over the registered set; after masks = abort the round (no partial update) and
retry with fresh keys; persistent failure raises `SecAggRoundError`. Toy mode
rejects `--secagg-dropout-rate > 0` because its mask algebra requires all
clients. See `P11_SECURE_AGGREGATION.md` for the threat model, tolerance
definitions, limitations, and the benchmark metadata.

```bash
# single run: native skeleton (default for single runs is toy)
python experiments/fed_eval/fed_eval.py --secagg-mode native_secagg   --rounds 3 --clients 5 --d-model 32 --n-layers 1 --n-heads 2 --ffn-dim 64   --seq-len 32 --data-limit 256 --out /tmp/native.json

# matrix runner (default none preserves the 63-run baseline; toy is the baseline)
python experiments/fed_eval/run_fed_eval.py --secagg-mode native_secagg   --methods fedavg --attacks none --seeds 42 --rounds 3 --clients 5   --central-epochs 1 --local-epochs 1 --d-model 32 --n-layers 1 --n-heads 2   --ffn-dim 64 --seq-len 32 --data-limit 256 --outdir /tmp/native_matrix

# benchmark + tests
python experiments/fed_eval/bench_secagg_modes.py
python -m pytest -q experiments/fed_eval/tests/test_secagg_native.py
make fed-eval-p1   # includes the fast pytest gates and regenerates the benchmark
```

Benchmark (fixed tiny config, CPU, seeds 42/43/44): native full-run deltas track
plaintext to 0-2e-6, toy diverges by 6e-4-2.1e-3 (global RNG consumption by
masks); native aggregation is ~40-65 ms/round vs ~0.8-1.1 ms toy on a 11.7k-param
model (~30-50x, dominated by per-pair crypto at this tiny size). This is a
controlled microbenchmark, not a product/performance claim. Artifact:
`experiments/fed_eval/results_p1_secagg/benchmark.json`; report:
`P11_SECURE_AGGREGATION.md`.


## Phase 2 — DP-SGD modes

`--dp-mode {none,update-noise,dp-sgd}` selects the DP path. If `--dp-mode`
is omitted, the CLIs select `update-noise` when legacy `--dp-sigma`/`--dp-clip`/
`--dp-epsilon` is present, otherwise `none`; an explicit `none` wins. The matrix
runner defaults to `none` and keeps the 63-run baseline/schema unchanged. DP
matrix summary CSVs include `dp_epsilon_mean`/`dp_sigma_mean` when a DP row is
present; the all-none header is unchanged. `dp-sgd` is
client-side per-example clipping + Gaussian noise `sigma*C` on the clipped sum,
with Poisson sampling and an integer-order sampled-Gaussian RDP accountant
(FedAvg-only, attack=none, dropout=0, no BFT; epsilon solved or computed per
client/worst-case). `update-noise` is the legacy non-accounting per-client
update noise (epsilon None; `--dp-epsilon` is only a sigma heuristic). `none`
is no DP.

Fixed tiny config (seed 42, 3 clients, 6 rounds, `data_limit=256`, batch 16,
small model, CPU; centralized 3.191867): none val 2.907564; update-noise
sigma 0.5 val 4.779697 (non-accounting, unstable at 6 rounds); dp-sgd sigma
1.0 epsilon 13.025110 val 3.205253; sigma 0.5 epsilon 55.007201 val 3.138434;
epsilon-3 solved sigma 2.658689 epsilon 3.0 val 3.432617; dp-sgd sigma 1.0
with toy/native SecAgg is val 3.205253 (native verifies, quantization error
7.53e-6). These are toy utility observations, not a privacy/utility or
deployment tradeoff. Artifacts: `P2_DP_SGD.md`,
`results_p2_dp_sgd/mode_matrix.json`, `epsilon_table.csv`, and
`tests/test_dp_sgd_phase2.py` (16 tests: 14 fast, 2 slow).

```bash
python experiments/fed_eval/bench_dp_modes.py --outdir experiments/fed_eval/results_p2_dp_sgd
python -m pytest -q experiments/fed_eval/tests/test_dp_sgd_phase2.py -m "not slow"
python -m pytest -q experiments/fed_eval/tests/test_dp_sgd_phase2.py -m slow

# explicit DP matrix row (default none is unchanged)
python experiments/fed_eval/run_fed_eval.py --methods fedavg --attacks none \
  --seeds 42 --rounds 2 --clients 3 --data-limit 128 --threads 1 \
  --device cpu --secagg-mode none --no-bft-protection \
  --dp-mode dp-sgd --dp-noise-multiplier 1.0 --dp-clip 1.0 --dp-batch-size 16 \
  --outdir /tmp/matrix_dp
```


## Phase 3 — Byzantine/Sybil matrix

`run_byz_matrix.py` + `byz_matrix.json` build a separate matrix; it does not
mutate the 63-run default. Aggregators live behind the
`robust_aggregation.Aggregator` registry: `fedavg` (no-BFT/vulnerable baseline),
`multi-krum`, `coordinate-median`, `trimmed-mean` (`fednova` is also registered).
Attacks: `none`, `label-flip`, `scale`, `sign-flip`, `gaussian`, `alie` (ALIE is
adaptive within a round). `--byzantine-f` and `--sybil-identities` are separate:
Sybil identities are extra cloned Byzantine IDs appended after the nominal
clients, counted in the Byzantine set, and are not honest clients. The full
preset covers n {10,20}, f {1,floor(n/5),floor(n/3)}, Sybil {0,2}, the four
aggregators, six attacks, and 5 seeds (1,440 runs / 288 cells); the smoke preset
is 48 runs / 1 seed. Outputs: `runs.jsonl` (full per-run results/provenance),
`runs.csv`, `summary.csv` (honest retention, attack impact, FedAvg no-BFT baseline
comparison), `results.json`, `matrix_meta.json`, and `plot_byz_matrix.py` SVGs /
`summary.md`.

```bash
python experiments/fed_eval/run_byz_matrix.py --preset full \
  --outdir experiments/fed_eval/results_p3_byz --parallel 12
python experiments/fed_eval/plot_byz_matrix.py \
  --summary experiments/fed_eval/results_p3_byz/summary.csv \
  --outdir experiments/fed_eval/results_p3_byz/plots
python -m pytest -q experiments/fed_eval/tests/test_byz_matrix_p3.py  # 19 fast CPU tests
make fed-eval-p3-fast   # tests + 12-config smoke + plot
make fed-eval-p3        # fast + full 1,440-run matrix (slow)
```

CI: `.github/workflows/fed-eval-p3.yml` (fast: 19 tests + 12-config smoke/plot;
slow: dispatch/weekly full matrix + plots). The 63-run default is unchanged:
`run_fed_eval.py --dry-run` still yields 63 configs with F=1/S=0, aggregator
None, DP/SecAgg none; optional `--byzantine-f`/`--sybil-identities`/`--aggregator`
flags do not mutate defaults. The full matrix result is 1,440/1,440 runs ok,
288 cells, 0 failures (see `results_p3_byz/matrix_meta.json` and
`P13_BYZANTINE_SYBIL.md`). This is a toy single-process simulation, not a
BFT/Sybil-resistance/robustness/production/WAN/DP guarantee.

## Claim boundaries / limitations

- Toy single-process simulation; clients are in-process, not separate network participants.
- No network transport, latency, security, secure aggregation, or BFT proof; the native SecAgg path is a single-process semi-honest skeleton.
- DP modes: `none` is no DP; `update-noise` is non-accounting Gaussian update noise (epsilon None, not formal DP); `dp-sgd` is client-side per-example DP-SGD with an integer-order sampled-Gaussian RDP accountant under Poisson sampling, FedAvg-only, attack=none, dropout=0, no BFT, and reported steps. It is a mechanism-level toy claim, not a product/deployment/participation-privacy guarantee; it excludes SecAgg quantization/dropout/malicious clients and PLD/fractional-alpha. See `P2_DP_SGD.md`.
- SCAFFOLD is a control-variate approximation; FedNova uses data-size weights; Multi-Krum/Coordinate Median/Trimmed Mean are synchronous weight-space toy rules requiring f<n / f<n/2 / n>=2f+1 respectively, not a full robustness proof. Unsupported combinations fail/record instead of silently falling back to FedAvg.
- Phase 3 Sybil identities are extra cloned Byzantine IDs appended after the nominal clients (counted in the Byzantine set, not honest); there is no identity verification or Sybil-resistance proof. ALIE is adaptive within a round, not an adversary-model/convergence proof. The full matrix is a toy single-process simulation, not a BFT/robustness/production/WAN/DP guarantee.
- The 63-run matrix is only α=1.0, 10 rounds, 3 clients, 3 seeds. Heterogeneity α ∈ {0.1,0.5,1.0,10.0} and rounds {6,10,20} were not run in this 63-run matrix.
- FedAvg/FedProx/SCAFFOLD/FedNova attack rows use Multi-Krum when BFT is ON; they are not vulnerable FedAvg attack results.
- Not a product claim, WAN deployment claim, or guarantee of convergence/robustness.
