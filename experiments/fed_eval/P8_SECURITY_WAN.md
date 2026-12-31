# P8/P9: baseline/no-BFT, Sybil, DP epsilon, and WAN simulation

RTX 4090 (`69084002`), full data, 10 rounds, lr=1e-3, SCAFFOLD corr scale 0.003, 3 clients for baseline/DP/WAN, 5 clients for Sybil.

> **Phase 0 claim boundary:** see [CLAIM_BOUNDARY.md](CLAIM_BOUNDARY.md). Phase
> 0 adds tests/CI gates only; the toy mask path is not secure aggregation and
> the DP noise/epsilon derivation is not a formal DP guarantee.

## P0 gates added in this phase

Fast CPU gate (also in `.github/workflows/fed-eval-p0.yml` and `make fed-eval-fast`):

```bash
python -m pytest -q \
  experiments/fed_eval/tests/test_secure_agg.py \
  experiments/fed_eval/tests/test_secure_agg_same_state_exact.py \
  experiments/fed_eval/tests/test_secure_agg_deterministic.py \
  experiments/fed_eval/tests/test_p0_security_wiring.py
python experiments/fed_eval/measure_secure_residual.py
```

- Same-state exact SecAgg now covers 2/3/4/5 clients (`test_secure_agg_same_state_exact.py`).
- `test_attacks_apply_to_every_byzantine_client` verifies label-flip per-client
  seeds and scale's per-client update transformation for f=1/2/3 (5 clients).
- `test_no_bft_matrix_smoke` runs a 15-config runner matrix with BFT protection
  off and asserts the aggregation wiring (non-Multi-Krum attack rows stay on
  FedAvg/FedNova; Multi-Krum stays robust).
- `test_secure_vs_plain_full_run_residual_bounded` + `results_p0_secure_residual/residual.json`
  give a bounded full-run residual on a fixed tiny config (3 clients, 3 rounds,
  `data_limit=256`, seeds 42/43/44, CPU torch 2.14.1+cpu, git `131d1aa`):
  max final 8.07e-3, max round 1.047e-2, round-1 0, bound 2e-2. The residual
  includes RNG-stream divergence from mask generation, so it is not bitwise.

These gates do not change the P8 baseline/Sybil/DP/WAN numbers above; they add
wiring and regression coverage. See [CLAIM_BOUNDARY.md](CLAIM_BOUNDARY.md) for
the full boundary and reproduction metadata.

## Harness fixes

- Attacks now apply to **all** Byzantine clients (`c < byz_f`), not only client 0.
- `--sybil-clients N` duplicates client 0's shard on the last N identities and includes them in the Byzantine set (`f = max(f, N)`).
- DP: `--dp-clip`, `--dp-epsilon`, `--dp-delta` derive Gaussian sigma via a Gaussian-mechanism approximation; clipping is per-client update norm. No sampling/privacy amplification/full DP-SGD.
- WAN: `--wan-latency-ms`, `--wan-bandwidth-mbps`, `--wan-loss` simulate per-round delay, bandwidth, and client drop before aggregation. This is an in-process simulation, not a real network.

## Baseline / no-BFT matrix

5 methods × 2 α × 3 attacks × 3 seeds = 90 configs, 0 failures. `multi-krum` is robust; FedAvg/FedNova/FedProx/SCAFFUND attack rows are vulnerable (`--no-bft-attacks`). SCAFFUND uses corr scale 0.003.

Mean Δ (3 seeds):

| α | method | none | label-flip | scale |
|---:|---|---:|---:|---:|
| 0.1 | FedAvg | +0.006 | +0.076 | +0.397 |
| 0.1 | FedNova | -0.045 | +0.028 | +3.385 |
| 0.1 | FedProx 0.1 | +0.006 | +0.072 | +0.410 |
| 0.1 | Multi-Krum | +0.878 | +0.990 | +0.723 |
| 0.1 | SCAFFUND | +0.513 | +0.693 | +5.239 |
| 0.5 | FedAvg | +0.017 | +0.046 | +0.819 |
| 0.5 | FedNova | -0.024 | -0.015 | +0.015 |
| 0.5 | FedProx 0.1 | +0.015 | +0.047 | +0.947 |
| 0.5 | Multi-Krum | +0.283 | +0.308 | +0.135 |
| 0.5 | SCAFFUND | +0.232 | +0.306 | +1.357 |

At 3 clients/f=1, Multi-Krum drops one client even without attack; its none delta is not a clean baseline. SCAFFUND scale remains worst at α=0.1; FedNova/FedProx are more stable at α=0.5 scale.

## Sybil / multiple Byzantine

12 runs × 6 configs = 72 configs, 0 failures. 5 clients, f=1/2/3, Sybil 0/2, label/scale, FedAvg vs Multi-Krum, 3 seeds. Mean Δ:

| f | Sybil | attack | FedAvg | Multi-Krum |
|---:|---:|---:|---:|---:|
| 1 | 0 | label | +0.171 | +0.206 |
| 1 | 0 | scale | +0.298 | +0.120 |
| 1 | 2 | label | +0.550 | +0.666 |
| 1 | 2 | scale | +1.639 | +0.447 |
| 2 | 0 | label | +0.216 | +0.625 |
| 2 | 0 | scale | +1.524 | +0.099 |
| 2 | 2 | label | +0.535 | +0.664 |
| 2 | 2 | scale | +1.711 | +0.458 |
| 3 | 0 | label | +0.302 | +0.824 |
| 3 | 0 | scale | +2.192 | +1.034 |
| 3 | 2 | label | +0.651 | +0.751 |
| 3 | 2 | scale | +2.996 | +0.663 |

Multi-Krum helps scale at f=1/f=2 but label-flip becomes high-variance/bad at f≥2; FedAvg scale degrades badly with Sybil/f≥2. This is toy multi-Byzantine/Sybil-clone behavior, not a formal Sybil/BFT proof.

## DP epsilon sweep

FedAvg/SCAFFUND, α=1, 3 clients, 10 rounds, clip=1.0, 3 seeds. Approximate Gaussian sigma:

| ε | σ | FedAvg Δ | SCAFFUND Δ |
|---:|---:|---:|---:|
| 3 | 1.615 | +42.50 ± 3.92 | +31.44 ± 5.83 |
| 10 | 0.484 | +4.18 ± 0.58 | +3.87 ± 0.23 |
| 30 | 0.162 | +2.77 ± 0.04 | +2.77 ± 0.03 |
| 100 | 0.048 | +2.73 ± 0.006 | +2.74 ± 0.002 |

Even ε=100 collapses utility in this toy setup because the noise is per-parameter on the full update, not DP-SGD with sampling/privacy amplification; no formal epsilon/DP guarantee.

## WAN simulation

FedAvg, α=1, 3 clients, 10 rounds, 3 seeds; 12 configs, 0 failures. Communication per run 445 MB; wall/throughput:

| latency | bandwidth | loss | wall mean | throughput | Δ |
|---:|---:|---:|---:|---:|---:|
| 10 ms | 10 Mbps | 0 | 489 s | 0.91 MB/s | +0.032 |
| 10 ms | 10 Mbps | 0.1 | 450 s | 0.99 MB/s | +0.052 |
| 10 ms | 100 Mbps | 0 | 275 s | 1.62 MB/s | +0.033 |
| 10 ms | 100 Mbps | 0.1 | 274 s | 1.62 MB/s | +0.038 |
| 50 ms | 10 Mbps | 0 | 462 s | 0.96 MB/s | +0.028 |
| 50 ms | 10 Mbps | 0.1 | 401 s | 1.11 MB/s | +0.037 |
| 50 ms | 100 Mbps | 0 | 187 s | 2.37 MB/s | +0.033 |
| 50 ms | 100 Mbps | 0.1 | 147 s | 3.04 MB/s | +0.049 |
| 100 ms | 10 Mbps | 0 | 388 s | 1.15 MB/s | +0.030 |
| 100 ms | 10 Mbps | 0.1 | 348 s | 1.28 MB/s | +0.038 |
| 100 ms | 100 Mbps | 0 | 135 s | 3.30 MB/s | +0.036 |
| 100 ms | 100 Mbps | 0.1 | 138 s | 3.23 MB/s | +0.046 |

This is a delay/bandwidth/drop simulation; it is not a real WAN, no time-to-target threshold, and the loss drop changes the active client count. Throughput is communication MB / wall clock.

## Claim boundary

Toy/simulation only. No SMPC, formal DP, formal BFT/Sybil, or real WAN
proof. The exact same-state secure aggregation test passes for 2/3/4/5 clients
with exact mask cancellation and `atol=1e-6` averaging; full-run secure/plain
remains non-bitwise because mask generation consumes the global RNG (see
[CLAIM_BOUNDARY.md](CLAIM_BOUNDARY.md) for the single boundary, the Phase 0
gates, and reproduction metadata). The toy path leaves an odd-count last client
unmasked. Next: formal DP-SGD/accountant, fake-identity/adaptive BFT with more
clients, real network transport, and WAN time-to-target/throughput with real
hardware.