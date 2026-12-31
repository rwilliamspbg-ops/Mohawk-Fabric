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


## Claim boundaries / limitations

- Toy single-process simulation; clients are in-process, not separate network participants.
- No network transport, latency, security, privacy, secure aggregation, differential privacy, or BFT proof.
- SCAFFOLD is a control-variate approximation; FedNova uses data-size weights; Multi-Krum is synchronous weight-space Krum with f=1, not a full robustness proof.
- The 63-run matrix is only α=1.0, 10 rounds, 3 clients, 3 seeds. Heterogeneity α ∈ {0.1,0.5,1.0,10.0} and rounds {6,10,20} were not run in this 63-run matrix.
- FedAvg/FedProx/SCAFFOLD/FedNova attack rows use Multi-Krum when BFT is ON; they are not vulnerable FedAvg attack results.
- Not a product claim, WAN deployment claim, or guarantee of convergence/robustness.
