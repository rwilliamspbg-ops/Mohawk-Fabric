# Phase 3 Vast.ai verification plan (2026-12-31)

Hard budget: **$10.00 USD total**, including storage/bandwidth/residual charges. This branch
records the selected offer, estimate, test sequence, and cleanup so the run is auditable.

## Selected offer (quote before rental)

- Ask ID: **66107317**
- GPU: RTX 4060 Ti, 16 GB VRAM
- CPU: 64 vCPU; disk: 311.2 GB; CUDA max: 12.8; Ubuntu 22.04
- On-demand price: **$0.088981/hour**
- Reliability: 0.9968; location: China, CN; not VM-deverified
- Rationale: cheapest offer satisfying the brief's 12+ GB VRAM, 4+ vCPU, 40+ GB disk,
  CUDA >= 12, Ubuntu 22.04 constraints, with a high reliability score.

## Cost estimate

- Hard cap: 2.0 wall-clock hours.
- GPU estimate: 2.0 x $0.088981 = **$0.177962**.
- 20% buffer: **$0.213554** total GPU estimate.
- Storage/bandwidth/residual allowance: < $1.00 (small artifacts, 40-60 GB disk).
- Maximum planned exposure: **< $2.00**, well inside the $10 hard limit.
- If the job exceeds 2 hours or the observed charge approaches $2.00, stop and destroy the
  instance; do not extend without a new explicit quote.

## Test sequence

1. Record exact commit/branch: `ebfd98c` on `verify/phase3-vast-20261231` (or the Phase 3
   commit if the branch is reset); record PR #29.
2. Unit/invariant tests: P0 SecAgg algebra/same-state/residual, P1 native SecAgg, P3
   aggregator/attack/Sybil/failure tests, claim-boundary checks.
3. Core Phase 3 grid: n {10,20}, f {1,2,3}/{1,4,6}, Sybil {0,2}, 4 aggregators,
   6 attacks, 5 seeds; the full preset is 1,440 runs / 288 cells. Capture per-run and
   summary CSV/JSON, honest retention, attack impact, and FedAvg no-BFT baseline.
4. Secure-agg + DP interaction if lightweight: toy SecAgg vs plain and a DP sigma sweep
   (dp-sgd vs none/update-noise), with exact epsilon/sigma outputs.
5. Optional residual/claim-boundary regeneration only if budget remains.

## Artifact/cleanup requirements

- Timestamped directory `mohawk-phase3-verification-YYYYMMDD-HHMMSS/` with
  `VERIFICATION_REPORT.md`, full transcripts, JSON/CSV/SVG/logs, SHA256 manifest,
  instance metadata (GPU/VRAM/CUDA/offer ID/rate/total), start/end times, and a
  CLAIM_BOUNDARY/P13 section.
- Download artifacts locally, compute hashes, then `vastai destroy instance <id>`,
  confirm zero instances, delete the throwaway SSH key, and record final charge.
- Do not claim BFT/Sybil-resistance/production/WAN/DP guarantees; report toy-scale
  results, non-bit-identical drift, and Krum retention nuances explicitly.