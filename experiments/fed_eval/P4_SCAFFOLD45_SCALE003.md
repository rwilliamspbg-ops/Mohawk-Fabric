# P4: SCAFFOLD 45-config rerun at corr scale 0.003

RTX 4090 (`69040253`), full data, 10 rounds, 3 clients, seeds 42/43/44, lr=1e-3, `scaffold_corr_scale=0.003`.

- 5 α {0, 0.1, 0.5, 1.0, 10.0} × 3 attacks {none, label-flip, scale} × 3 seeds = **45 configs, 0 failures**.

| α | none | label-flip | scale |
|---:|---:|---:|---:|
| 0 | +0.0510 | +0.1011 | +0.1970 |
| 0.1 | +0.5074 | +1.0316 | +1.4419 |
| 0.5 | +0.2291 | +0.4132 | +1.0125 |
| 1.0 | +0.0951 | +0.2504 | +0.2299 |
| 10.0 | +0.0525 | +0.1601 | +0.2646 |

## Reading

- Corr scale 0.003 fixes the IID and high-α cases: α=0, 1.0, and 10.0 are near FedAvg for none/label-flip, with scale still elevated.
- It does **not** universally fix SCAFFOLD: α=0.1 is +0.51/+1.03/+1.44 and α=0.5 is +0.23/+0.41/+1.01; scale is worst and α=0.1 has high variance. The 0.003 scale is not a universal repair.
- The α=1.0 row matches the 9-config P3 rerun (none +0.0954, label +0.2512, scale +0.2412), so the 63-run SCAFFUND rows are consistent.
- P1/P2 SCAFFUND rows at corr scale 1 remain historical/superseded for SCAFFUND.

## Next

Test lower correction scales (0.0003/0.001) and/or lr=1e-2 at α=0.1/0.5, with 5–10 seeds; then decide whether SCAFFUND needs a per-regime scale, a control-update repair, or should be excluded from the final matrix. After that, WAN/throughput.

## Claim boundary

Toy/simulation only; no product FL, WAN, security, or full-model claim. This is a diagnostic rerun, not a final method ranking.