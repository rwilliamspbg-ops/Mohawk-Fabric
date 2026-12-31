# P7: secure aggregation, DP, and Sybil/adaptive BFT harness tests

RTX 4090 (`69056935`), full data, 10 rounds, α=1.0, seeds 42/43/44 unless noted.

## Harness fix

`run_fed_eval.py` now exposes:

- `--secure-agg`: toy pairwise-masked FedAvg aggregation; masks cancel. Not secure robust aggregation.
- `--dp-sigma`: Gaussian update noise added before aggregation. Toy update-noise test, not formal DP-SGD/privacy accounting.
- `--adaptive-attack`: client 0 alternates label-flip/scale each round.
- `--no-bft-attacks`: non-Multi-Krum attack rows are vulnerable; Multi-Krum remains robust. This fixes the prior runner behavior that forced BFT/Multi-Krum for every attack.

## Secure aggregation

FedAvg, no attack, 3/5 clients, 10 rounds, 3 seeds. Mask vs plain:

| clients | seed | masked Δ | plain Δ | Δ diff |
|---:|---:|---:|---:|---:|
| 3 | 42 | +0.0231 | +0.0349 | 0.0118 |
| 3 | 43 | +0.0303 | +0.0319 | 0.0015 |
| 3 | 44 | +0.0406 | +0.0413 | 0.0007 |
| 5 | 42 | +0.1038 | +0.1150 | 0.0112 |
| 5 | 43 | +0.1578 | +0.1551 | 0.0028 |
| 5 | 44 | +0.1598 | +0.1605 | 0.0007 |

The secure path runs and the aggregate is close, but it is **not bit-identical** (end-to-end differences up to ~0.011 in Δ, larger at 5 clients). The mask algebra is now unit-tested: `tests/test_secure_agg.py` passes for 2/3/5 clients, verifying masks sum to zero and the FedAvg average of masked states equals the plain average on the same inputs.

An exact same-state test (`tests/test_secure_agg_same_state_exact.py`) now passes for 2/3/4/5 clients: pairwise masks are disjoint, mask sums are exactly zero, and the FedAvg average of masked states matches plain within `atol=1e-6`. The deterministic end-to-end comparison (`tests/test_secure_agg_deterministic.py`) runs the real `run_config` twice with the same tiny seed/data/model: round 1 is identical (`3.2506958704728346`), but the full-run final Δ is **4.026e-3** (secure drift differs because masked client states are used for drift), so the full run is not bitwise exact. The same-state exact gate is the SecAgg aggregation test; the full-run residual is training/finite-precision/order. This is a toy masking test, not a secure robust aggregation or privacy proof.

## DP noise

FedAvg, no attack, α=1.0, 10 rounds, 3 clients, 3 seeds. Mean Δ by noise σ:

| σ | mean Δ | range |
|---:|---:|---:|
| 0.0001 | +0.0366 | +0.0315…+0.0401 |
| 0.001 | +0.0297 | +0.0249…+0.0366 |
| 0.003 | +0.0338 | +0.0305…+0.0356 |
| 0.01 | +0.0473 | +0.0425…+0.0525 |
| 0.03 | +0.2461 | +0.2326…+0.2594 |

Small σ is close to baseline; σ=0.03 causes clear utility loss. This is not a formal privacy budget/DP-SGD run; no clipping/sampling/privacy accounting is included.

## Sybil/adaptive BFT

5 clients, α=1.0, 10 rounds, 3 seeds, label-flip/scale, FedAvg with `--no-bft-attacks` vs Multi-Krum. Sybil is represented by multiple Byzantine clients (`byzantine_clients`), not fake identities. f=2/3 leaves only 2 honest clients.

| f | adaptive | attack | FedAvg Δ | Multi-Krum Δ |
|---:|---:|---:|---:|---:|
| 1 | no | label | +0.1712 ± 0.0375 | +0.2071 ± 0.1145 |
| 1 | no | scale | +0.2820 ± 0.0544 | +0.1271 ± 0.0380 |
| 1 | yes | label | +0.2253 ± 0.0235 | +0.1504 ± 0.0147 |
| 1 | yes | scale | +0.2290 ± 0.0349 | +0.1430 ± 0.0178 |
| 2 | no | label | +0.1703 ± 0.0366 | +0.4947 ± 0.4963 |
| 2 | no | scale | +0.2781 ± 0.0437 | +0.2103 ± 0.0320 |
| 2 | yes | label | +0.2305 ± 0.0291 | +0.2908 ± 0.1545 |
| 2 | yes | scale | +0.2213 ± 0.0325 | +0.2860 ± 0.1606 |
| 3 | no | label | +0.1754 ± 0.0305 | +0.5901 ± 0.4090 |
| 3 | no | scale | +0.2936 ± 0.0536 | +0.5520 ± 0.4408 |
| 3 | yes | label | +0.2226 ± 0.0256 | +0.5711 ± 0.4358 |
| 3 | yes | scale | +0.2226 ± 0.0245 | +0.5676 ± 0.4404 |

At f=1, Multi-Krum helps scale and adaptive label; at f=2/3 with only 2 honest clients, Multi-Krum label-flip becomes high-variance/bad and scale is high-variance. FedAvg is more stable in this toy setting. Adaptive f=1 improves Multi-Krum label-flip but not consistently scale.

## Claim boundary

Toy/simulation only. No secure multiparty computation proof, formal DP guarantee, or BFT/Sybil security proof. Secure aggregation is pairwise-masked FedAvg; Sybil is multiple Byzantine clients; adaptive attack is a fixed label/scale alternation. Next: deterministic secure-agg test, fake-identity Sybil, formal DP accounting, larger client/f grids.