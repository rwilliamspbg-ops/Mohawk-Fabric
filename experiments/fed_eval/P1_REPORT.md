# P1: GPU heterogeneity / SCAFFOLD diagnostic

Runs: RTX 4090 (`68977476`), 10 rounds, 3 clients, α=1.0 central settings, seeds 42/43/44, 2 parallel workers.

- SCAFFOLD diagnostic: 5 α values {0, 0.1, 0.5, 1.0, 10.0} × 3 attacks {none, label-flip, scale} × 3 seeds = **45 configs**.
- Heterogeneity: 5 methods {FedAvg, FedProx μ=0.1, FedNova, SCAFFOLD, Multi-Krum} × 5 α × 2 attacks {none, label-flip} × 3 seeds = **150 configs**.
- Total **195 configs, 0 failures**.

All attack rows use `bft_protection`; FedAvg/FedProx/FedNova/SCAFFOLD attacks execute Multi-Krum aggregation, while Multi-Krum rows explicitly use Multi-Krum. SCAFFOLD is the control-variate approximation, not full SCAFFOLD.

## SCAFFOLD diagnostic (Δ vs centralized)

| α | none | label-flip | scale |
|---|---:|---:|---:|
| 0 (IID/chunks) | +1.0763 | +1.5995 | +1.8786 |
| 0.1 | +1.8054 | +1.8700 | +1.9461 |
| 0.5 | +1.4520 | +1.7014 | +2.0055 |
| 1.0 | +1.1420 | +1.4834 | +1.6551 |
| 10.0 | +1.1100 | +1.4322 | +1.9124 |

SCAFFOLD is consistently ~1.1–2.0 nats/token worse than centralized across every α and attack. This is not a heterogeneity artifact; it is the dominant P1 finding. The per-seed values and stds are in `results_p1/scaffold/a*/`.

## Heterogeneity: non-SCAFFOLD methods (Δ vs centralized)

| α | FedAvg none | FedNova none | FedProx none | Multi-Krum none | FedAvg label | FedNova label | FedProx label | Multi-Krum label |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| 0 | +0.0334 | +0.0306 | +0.0404 | +0.0474 | +0.0662 | +0.0625 | +0.0654 | +0.0587 |
| 0.1 | +0.0060 | -0.0421 | +0.0070 | +0.8942 | +0.9838 | +0.9878 | +0.9717 | +0.9828 |
| 0.5 | +0.0214 | -0.0188 | +0.0141 | +0.2817 | +0.3115 | +0.3108 | +0.3079 | +0.3139 |
| 1.0 | +0.0297 | +0.0042 | +0.0266 | +0.1707 | +0.1826 | +0.1868 | +0.1785 | +0.1800 |
| 10.0 | +0.0418 | +0.0316 | +0.0338 | +0.0925 | +0.0889 | +0.0861 | +0.0842 | +0.0825 |

The four non-SCAFFOLD methods stay near zero at α=0 and α=10; α=0.1 label-flip is high-variance (~0.97–0.99), and Multi-Krum none at α=0.1 is high (+0.894) because 3 clients with f=1 drops one client even without an attack. α=0.5 is intermediate. These are 3-seed means; the α=0.1 tail needs more seeds before being treated as a stable effect.

SCAFFOLD rows in the same heterogeneity batch: α0 +1.070/+1.543, α0.1 +1.809/+1.875, α0.5 +1.431/+1.892, α1 +1.166/+1.283, α10 +1.104/+1.427 (none/label-flip). It is the clear outlier.

## P0 test status

`test_scaffold_iid_stays_near_fedavg` was extended from 3 to 10 rounds on 900 windows/equal shards; it passes: SCAFFOLD 3.0633 vs FedAvg 2.7705 (Δ +0.2928, tolerance 0.5). This is a smaller data regime than the P1 full-data runs. Full-data 10-round SCAFFOLD is +1.07 to +1.17 Δ, so the P0 test does **not** cover the full-data control drift; P1 exposes that gap. Next investigation: instrument control magnitudes/signs, try control learning-rate/scale, compare to a reference SCAFFOLD, and only then use SCAFFOLD in the final matrix.

## Claim boundary

Toy/simulation only; no product FL, WAN, security, or full-model claim. P1 is a diagnostic/heterogeneity sweep, not a final method ranking.