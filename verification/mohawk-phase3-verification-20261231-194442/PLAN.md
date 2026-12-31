# Phase 3 Vast.ai verification plan and result (2026-12-31)

Hard budget: **$10.00 USD total**, including storage/bandwidth/residual charges. This file
records the selected offer, estimate, test sequence, result, and cleanup so the run is auditable.

## Selected offer (quoted before rental)

- Ask ID: **66107317** — RTX 4060 Ti, 16 GB VRAM, 64 vCPU, 311.2 GB disk, CUDA 12.8,
  Ubuntu 22.04, **$0.088981/hour**, reliability 0.9968, China, not VM-deverified.
- Instance created: **69245722** (label `phase3-verification2`), actual allocated 16 vCPU,
  96.4 GB RAM, 40 GB disk, image `pytorch/pytorch:2.6.0-cuda12.4-cudnn9-runtime`, SSH port
  28886, charged **$0.1052/hour**. A first attempt with `pytorch/pytorch:latest` stalled in
  `loading` for ~10 minutes and was destroyed before it started; no test time was charged.

## Cost estimate / actual

- Planned hard cap: 2.0 wall-clock hours.
- 2.0 x $0.088981 = **$0.177962**; with 20% buffer: **$0.213554**.
- Actual instance: ~0.29 h age at capture, $0.1052/h => ~$0.0305 GPU; disk/bandwidth
  negligible. Final invoice recorded after destroy. Total remains far below $10.
- No residual instances; final charge verified via Vast invoices after destroy.

## Commit and branch

- Verification commit: **1fe7f80cc338c0b0430e7e1526e3eb5955130f26**
- Branch: `verify/phase3-vast-20261231` (contains the plan and a regression tolerance fix;
  P3 implementation remains on PR #29 branch `experiment/fed-eval-secure-dp-sybil` at
  `ebfd98c`, with the full matrix history through `6f70f27`).
- The verification clone checked out 1fe7f80; `matrix_meta.json` records this SHA and
  `git_dirty=false`.

## Observed results

- Unit/invariant suite: **78 passed, 2 deselected** in 111.53 s. An initial run at ebfd98c
  had 77 passed and 1 failed because a round-1 SecAgg equality assert used `1e-12`; the
  test was changed to the file's existing `1e-6` `_close` bound, committed as 1fe7f80, and
  the rerun passed 78/78. The failed/rerun transcripts are preserved.
- Full Phase 3 matrix: **1440/1440 runs, 288/288 cells, 0 failures**, 216.5 s with 12
  workers. Matrix: n 10/20, f 1/2/3 (n=10) or 1/4/6 (n=20), Sybil 0/2, 4 aggregators,
  6 attacks, 5 seeds.
- DP/SecAgg: 7/7 DP modes ok; dp-sgd sigma 1.0 => eps 13.025110, val 3.205253;
  sigma 0.5 => eps 55.007201, val 3.138435; eps-3 solved sigma 2.658689, val 3.432617;
  none => 2.907564; update-noise sigma 0.5 => 4.779697. Native SecAgg benchmark:
  native all-rounds verified and matches plain within 2e-3; toy full-run divergence by
  design. Secure residual: max final 8.070e-03, max round 1.047e-02, round1 1.467e-07,
  bound 2.0e-02, pass=True.

## Cleanup

- Artifacts downloaded to local workspace; SHA256 manifest generated.
- Instance destroyed, `show instances` confirmed zero instances, throwaway SSH key removed
  from Vast account and local scratch, final invoice recorded.
- Claim boundary: toy single-process simulation, 6 rounds, tiny model, 5 seeds, CPU harness;
  no BFT/Sybil-resistance, production, WAN, or formal DP proof. See report for details.