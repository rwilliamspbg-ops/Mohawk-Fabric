# P3: SCAFFOLD control-scale repair

RTX 4090 (`68977476`), full data, 10 rounds, 3 clients, seeds 42/43 for tuning, 42/43/44 for the 9-config rerun.

## Finding

The SCAFFOLD control correction was too large at the default lr=1e-3. Scaling the correction by **0.003** brings SCAFFOLD near FedAvg:

| lr | corr scale | α | none | label-flip | scale |
|---:|---:|---:|---:|---:|---:|
| 1e-3 | 0.003 | 0 | +0.0438 | +0.0936 | +0.1977 |
| 1e-3 | 0.003 | 1 | +0.1053 | +0.2618 | +0.2883 |
| 1e-2 | 0.01 | 0 | +0.0643 | +0.0613 | (run in progress) |

At α=1 the scale cell has std 0.258 (one seed outlier); more seeds are needed. The 9-config α=1 rerun with lr=1e-3/corr scale 0.003:

| attack | mean Δ | std |
|---|---:|---:|
| none | +0.0954 | 0.0140 |
| label-flip | +0.2512 | 0.0399 |
| scale | +0.2412 | 0.1991 |

This replaces the old SCAFFOLD rows (default corr scale 1) in `results_63/`: old none +1.142 / label +1.483 / scale +1.655; fixed none +0.095 / label +0.251 / scale +0.241. The full 63-config aggregate/summary/chart were regenerated: **63/63 configs, 0 failures, 21 aggregate rows**.

## Code change

`--scaffold-corr-scale` / `scaffold_corr_scale` now exists; defaults were changed to **0.003** and lr stays 1e-3. The P0 SCAFFOLD IID 10-round/900-window test passes with the new default (3.0633 vs 2.7705 at scale 1; with 0.003 the control term is smaller, and the 1-round zero-control identity still holds).

P1/P2 SCAFFOLD rows used corr scale 1 and are historical/superseded for SCAFFOLD; the learning-rate/round sensitivity findings from P2 remain useful. The scale attack still has the highest variance and should be rerun with 5–10 seeds and 5–10 clients before a final claim.

## Claim boundary

Toy/simulation only; no product FL, WAN, security, or full-model claim. P3 is a repair/tuning result, not a final method ranking.