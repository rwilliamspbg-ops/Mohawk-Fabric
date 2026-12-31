# P2: SCAFFOLD learning-rate / round sweep

> Status note: this is the earlier SCAFFOLD learning-rate/round sweep, not the
> Phase 2 proper-DP work. Phase 2 DP-SGD is documented in `P2_DP_SGD.md`;
> `PHASE_STATUS.md` now tracks Phase 2 as proper DP. Do not cite this SCAFFOLD
> sweep as the Phase 2 DP result.

Runs: RTX 4090 (`68977476`), 10 rounds unless noted, 3 clients, seeds 42/43, full data, attacks none.

17 result directories / 68 configs completed; each completed directory has 4 configs (SCAFFOLD + FedAvg × 2 seeds) and 0 failures. High-lr 0.1 (α=1) and 0.3 (α=0/1) failed with NaN/divergence; lr=1e-4 cells were not completed in this pass. These failures are recorded, not silently dropped.

## Learning-rate sweep (Δ vs centralized)

| lr | α | FedAvg | SCAFFOLD |
|---:|---:|---:|---:|
| 3e-4 | 0 | +0.1703 | +0.8796 |
| 3e-4 | 1 | +0.1538 | +0.9556 |
| 1e-3 | 0 | +0.0349 | +1.0707 |
| 1e-3 | 1 | +0.0254 | +1.1847 |
| 3e-3 | 0 | +1.1577 | +1.6073 |
| 3e-3 | 1 | -0.1051 | +1.8867 |
| 1e-2 | 0 | -0.0007 | +0.2494 |
| 1e-2 | 1 | -0.0021 | +0.7210 |
| 3e-2 | 0 | -0.0057 | +0.2989 |
| 3e-2 | 1 | -0.0037 | +1.0676 |
| 1e-1 | 0 | -0.0142 | +0.2228 |
| 1e-1 | 1 | failed (NaN) | failed (NaN) |
| 3e-1 | 0/1 | failed (NaN) | failed (NaN) |

SCAFFOLD is strongly lr-sensitive. The default 1e-3 gives ~+1.07/+1.18; 1e-2 improves to +0.249/+0.721; 3e-2 is +0.299/+1.068; 1e-1 α=0 is +0.223 but α=1 diverges. There is no low-lr or high-lr setting that makes SCAFFOLD competitive with FedAvg; 1e-2 is the best completed α=0/1 pair.

## Round sweep (lr=1e-3, Δ vs centralized)

| α | rounds | FedAvg | SCAFFOLD |
|---:|---:|---:|---:|
| 0 | 2 | +0.7743 | +1.1914 |
| 0 | 5 | +0.2720 | +1.1027 |
| 0 | 10 | +0.0333 | +1.0777 |
| 1 | 2 | +0.7242 | +2.0755 |
| 1 | 5 | +0.2281 | +1.2144 |
| 1 | 10 | +0.0239 | +1.1545 |

More rounds do not fix SCAFFOLD; it stays ~1.08–2.08. FedAvg converges with rounds; SCAFFOLD's control term/lr is the issue.

## Interpretation

- SCAFFOLD's default 1e-3 lr is far from its optimum; even at 1e-2 it remains +0.25/+0.72 vs FedAvg, and high lr is unstable. The control update/scale still needs inspection.
- The P0 10-round/900-window IID test passes (SCAFFOLD 3.0633 vs FedAvg 2.7705, Δ +0.2928); the full-data 10-round runs are +1.07 to +1.18 at default lr. P0 covers a smaller regime, not the full-data gap.
- Do not use SCAFFOLD in the final matrix until a control-scale/repair test or reference implementation resolves this. Next P3: instrument control magnitudes, test control/learning-rate scaling, and compare to a reference SCAFFOLD.

## Claim boundary

Toy/simulation only; no product FL, WAN, security, or full-model claim. P2 is a diagnostic sweep, not a final method ranking.