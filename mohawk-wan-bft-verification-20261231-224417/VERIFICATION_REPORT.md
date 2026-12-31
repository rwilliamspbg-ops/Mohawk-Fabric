# VERIFICATION REPORT — Mohawk-Fabric controlled WAN/BFT verification

Date: 2026-12-31 (UTC artifacts; local timestamps in the transcript logs)
Branch: `verify/wan-bft-20261231`
WAN matrix commit: `65322aa539828421b6127df7ca2523824c9bd1af`
FL Beta full-gate commit: `ae15621` (same branch, before the netem buffering fix)
Repo: `https://github.com/rwilliamspbg-ops/Mohawk-Fabric`

## 1. Executive summary

- **Real FL Beta full gate: PASS 6/6 real scenarios and 14/14 fast 2D scenarios.**
  The full real gate covers the HF/PEFT trainer, Go coordinator, merged adapter,
  llama.cpp LoRA engine, determinism, restart/auth/metrics/tamper, and negative
  cases. Final log line: `SUMMARY: 6 passed, 0 failed, 0 note(s), 0 unverified`.
  Per-scenario checks: 46 + 39 + 43 + 10 + 23 + 44 = 205 real checks; the fast
  2D slice reported 14 passed / 0 failed / 2 notes.
- **Controlled WAN/BFT matrix: 288/288 runs ok, 96/96 cells ok, 0 failed.**
  Every run succeeded on attempt 1 (no retries were needed); wall clock 2,625.319 s.
  The matrix covers 4 aggregators × f ∈ {1,2} × Sybil ∈ {0,2} × 6 attacks × 3 seeds
  at 3 rounds, 8 clients, 30 ms application latency and 1% frame/ACK loss.
- **Cost/cleanup:** one primary RTX 3090 instance was used; the observed all-in
  billing rate was $0.3025926/hour with ~83.56 minutes uptime at the time of the
  cost query. The planned 4-hour all-in exposure was $1.210370, far below the
  $10.00 cap. Cleanup is complete: instance destroyed, throwaway key 2813480
  deleted, local key directory removed, `show instances` reports 0 instances,
  and the final invoice-v1 charge for 69260855 is **$0.465**.
- **No claim is made** of production multi-region BFT, full WAN resilience, or a
  formal security proof. This is a controlled multi-node WAN approximation on one
  host.

## 2. What was run and where

### 2.1 Environment

- Primary instance: Vast `69260855`, host `39e1291147f9`, SSH
  `ssh9.vast.ai:31310`, public IP `167.104.172.169`.
- GPU: NVIDIA RTX 3090, 24576 MiB; driver 610.57.04; CUDA 12.4 runtime; PyTorch
  2.6.0+cu124. The WAN harness ran on CPU; the FL Beta gate used the GPU/llama.cpp
  path where required by the harness.
- CPU: 192 vCPU reported, `cpu_cores_effective` 24; RAM 251 GB reported; 241 GB
  disk free at provisioning.
- Python 3.11.11 (conda base); `/tmp/flvenv312` for the FL gate. The FL gate
  initially used unpinned `transformers 5.27.1` / `huggingface_hub 2.9.0`, whose
  self-test failed with `TypeError: process() takes no keyword arguments` from the
  new `httpx2`/kernels integration. The gate was rerun with
  `transformers==4.46.3`, `huggingface_hub==0.26.2`, `tokenizers==0.20.3`,
  `safetensors==0.4.5`, and `peft==0.14.0`; the self-test and full gate then
  passed. This is an environment-compatibility pin, not a code change.
- Go 1.27.2 was installed at `/usr/local/go` for the coordinator build; `make`,
  `g++`, CMake, and Ninja were installed/provisioned. The image had no `make`
  initially; `make` and `g++` were installed before the gate.

### 2.2 FL Beta full gate

Command (on `/root/Mohawk-Fabric`, commit `ae15621`):

```bash
export PATH=/usr/local/go/bin:$PATH
FL_REAL_PYTHON=/tmp/flvenv312/bin/python \
FL_REAL_LLAMA_SRC=/root/llama-src \
make fl-beta-full
```

Result: 6/6 real scenarios PASS, 0 failed, 0 notes, 0 unverified. The 2D fast
slice PASSed 14/14 with 2 notes. The log is `logs/fl_beta_full.log`.

The gate exercised:

- real-1: 3-client FedAvg, adapter/digest/signature/shape and engine checks;
- real-2: 3-client median with a valid-digest outlier;
- real-3: 5-client MultiKrum f=1 with an outlier, selected `[2,3]` and excluded
  the outlier index 4;
- real-4: determinism with fresh server/clients (aggregate max diff 0);
- real-5: restart/auth/metrics/tamper (restart survives, unauthorized 401,
  tamper rejected);
- real-6: negative cases fail closed (bad digest, non-finite, dimension mismatch,
  duplicate client, unknown participant, missing update, publish ordering, etc.).

The full gate is a functional Beta acceptance run, not a throughput/latency/scale
benchmark.

### 2.3 Controlled WAN/BFT matrix

Command (on commit `65322aa`, `/root/Mohawk-Fabric`):

```bash
python3 experiments/fed_eval/run_wan_bft.py \
  --outdir /root/wan_bft_full \
  --rounds 3 --clients 8 \
  --aggregators fedavg multi-krum coordinate-median trimmed-mean \
  --f-values 1 2 --sybil-values 0 2 \
  --attacks none label-flip scale sign-flip gaussian alie \
  --seeds 42 43 44 --retries 2
```

Topology: 9 processes on one host (1 coordinator + 8 clients), real TCP
loopback, application-level `Link` with 30 ms one-way latency and 1% loss on data
frames or ACKs; stop-and-wait retransmission; 3 rounds; 32-dimensional model;
256 train / 512 eval samples; batch 32; 3 local steps; lr 0.01; ack timeout
2.0 s; scale attack 5.0; Gaussian sigma 0.01; ALIE scale 1.0.

Sybil identities are cloned Byzantine updates appended by the coordinator:
participants are 8 with Sybil=0 and 10 with Sybil=2; Byzantine count is f plus
Sybil. No second instance was rented.

Result: 288/288 runs ok, 96/96 cells ok, 0 failed; all attempts=1; wall clock
2,625.319 s. `results/summary.csv` has 96 rows, all `status=ok`,
`ok_runs` totals 288, `failed_runs` totals 0. Per-run records are in
`results/runs.jsonl`; the full per-run logs/JSON are in `results/runs.tar.gz`.

## 3. Results

### 3.1 Aggregate by aggregator and attack

Mean final MSE over the 24 cells per aggregator (all 72 runs per aggregator):

| Aggregator | Cells | Runs | Mean final MSE |
|---|---:|---:|---:|
| fedavg | 24 | 72 | 24.942 |
| multi-krum | 24 | 72 | 16.230 |
| coordinate-median | 24 | 72 | 16.883 |
| trimmed-mean | 24 | 72 | 17.052 |

Mean final MSE over the 16 cells per attack (all 48 runs per attack):

| Attack | Cells | Runs | Mean final MSE |
|---|---:|---:|---:|
| none (baseline) | 16 | 48 | 16.408 |
| label-flip | 16 | 48 | 14.669 |
| scale | 16 | 48 | 33.382 |
| sign-flip | 16 | 48 | 15.973 |
| gaussian | 16 | 48 | 16.481 |
| alie | 16 | 48 | 15.748 |

These are descriptive means over a mixed matrix; they are not a single clean
baseline-to-attack paired estimate. Paired attack deltas versus the same
aggregator/f/Sybil/seed baseline are in `results/summary.csv`
(`attack_delta_vs_none_mean`) and summarized below.

Mean paired delta by attack (16 cells per attack; negative = lower MSE than the
same-config `none` baseline):

| Attack | Cells with delta | Mean delta | Min | Max |
|---|---:|---:|---:|---:|
| label-flip | 16 | -1.739 | -3.305 | +1.870 |
| scale | 16 | +16.974 | +0.695 | +72.666 |
| sign-flip | 16 | -0.436 | -4.570 | +8.605 |
| gaussian | 16 | +0.073 | -0.934 | +1.375 |
| alie | 16 | -0.660 | -2.124 | +0.525 |

The scale attack is the clear adverse effect in this matrix; the other attacks
mixed across seeds/cells, so their mean deltas should not be read as uniform
security margins. The robust aggregators reduce the scale damage relative to
FedAvg in these runs, but they do not make it zero and this is not a proof.

Mean paired delta by aggregator across its four f/Sybil cells per attack:

| Aggregator | label-flip | scale | sign-flip | gaussian | alie |
|---|---:|---:|---:|---:|---:|
| fedavg | -2.682 | +50.716 | +0.589 | +0.110 | -0.814 |
| multi-krum | +0.560 | +1.498 | +2.058 | +0.507 | -0.326 |
| coordinate-median | -2.346 | +7.238 | -2.290 | -0.332 | -0.932 |
| trimmed-mean | -2.487 | +8.442 | -2.098 | +0.009 | -0.569 |

The FedAvg scale delta (+50.716 mean) is much larger than the robust aggregators'
(+1.498 to +8.442 in this run). This is a functional comparison on a synthetic
matrix, not a bound on Byzantine robustness under arbitrary adaptive attacks.

### 3.2 Participation, Byzantine inclusion, and failure behavior

- `honest_participation_min` across all 96 cells is 0.333; the robust aggregators
  can select a subset of honest clients (Multi-Krum/coordinate median/trimmed
  mean), so per-round participation is not expected to be 1.0 for every cell.
- `byz_included_mean` ranges from 0.0 to 4.0 across cells; some robust runs
  included Byzantine updates in the selected set, which is part of the measured
  behavior and is not interpreted as a security guarantee.
- `status` is `ok` for all 96 cells; all 288 run records have `ok=true`;
  `attempts=1` for every record; there were 0 failed runs and 0 retries.
- The matrix does not include a network partition, crash, or node-failure scenario;
  it includes message loss/latency and Byzantine/Sybil update behavior only.

### 3.3 Latency and loss measurements

Across 96 cells, the mean of per-cell values is:

| Metric | Mean across cells | Maximum cell |
|---|---:|---:|
| round seconds | 1.397 | 2.964 |
| round p95 seconds | 1.967 | 5.361 |
| sent frames | 107.563 | 122.0 |
| dropped frames | 1.063 | 3.0 |
| retries | 0.517 | 2.0 |
| ACK timeouts | 2.250 | 10.333 |

The 1% loss/30 ms model produced retransmissions and a small number of ACK
timeouts, but every configured run completed; `attempts=1` for all 288 runs.
These are application-level statistics from `Link`, not OS-level `tc`/netem
counters or a physical RTT distribution. Full per-cell values are in
`results/summary.csv`; aggregated values are in
`results/latency_loss_summary.csv`.

## 4. Artifact inventory

- `PLAN.md` — planned vs executed, commands, topology, cleanup obligation.
- `VERIFICATION_REPORT.md` — this report.
- `CLAIM_BOUNDARY.md` — explicit limitations and non-claims.
- `instance_metadata.txt` — instance/offer/hardware/software/cost record.
- `topology.md` — topology and latency/loss injection detail.
- `logs/fl_beta_full.log` — full FL Beta gate transcript.
- `logs/wan_matrix.log` — full WAN matrix run transcript.
- `results/summary.csv` — 96-cell summary.
- `results/results.json` — full run records, matrix metadata, git/environment.
- `results/runs.jsonl` — one JSON object per run (288 records).
- `results/runs.tar.gz` — full per-run logs/JSON from the remote run directory.
- `results/matrix_meta.json`, `results/topology.json` — matrix/topology metadata.
- `results/final_invoice_69260855.json` — final $0.465 invoice row for the instance.
- `results/instance_query_after_destroy.json` — zero-instance confirmation record.
- `results/summary_chart.svg` — mean final MSE by attack/aggregator.
- `attack_matrix.csv` — one row per executed cell with topology constants.
- `latency_loss_summary.csv` — aggregate latency/loss/delta table.
- `SHA256SUMS` — checksums for every artifact file except the checksum file.

## 5. Claim boundary and limitations

This is a **controlled multi-node WAN approximation** on a single Vast.ai host:
9 processes, application-level 30 ms latency / 1% loss, 8 clients, 3 rounds,
3 seeds. It is **not** a multi-region production BFT study, not a formal security
proof, and not a full WAN resilience claim. Sybil is cloned Byzantine update IDs,
not independent signup/network identities. The optional Phase 2 real gate and
real Gateway E2E were not run (no separate Phase 2 harness/upstream/model was
provisioned). No production throughput, scale, or availability claim is made.

See `CLAIM_BOUNDARY.md` for the exact non-claims.

## 6. Cleanup and cost

At the time of the cost query, instance `69260855` was running with 83.56 minutes
uptime and `dph_total` $0.3025925925925926/hour (including the instance's
storage/bandwidth components). The planned 4-hour all-in exposure was $1.210370.

Cleanup is complete: `vastai destroy instance 69260855 -y` succeeded, the
throwaway Vast key `2813480` was deleted (`vastai delete ssh-key 2813480` ->
`{'success': True}`), the local scratch key directory was removed, and
`vastai show instances` reports `total_instances: 0` / `instances_found: 0`.
The final invoice-v1 charge for `69260855` is **$0.465** (1.473 GPU hours,
1.485 storage hours, 0.9 GB download), well below the $10.00 hard limit.
`results/final_invoice_69260855.json` and `results/instance_query_after_destroy.json`
record the charge/zero-instance checks; `instance_metadata.txt` is updated.

## 7. Reproduction

- FL gate: commands in §2.2; log `logs/fl_beta_full.log`.
- WAN matrix: command in §2.3; logs `logs/wan_matrix.log`, `results/runs.tar.gz`.
- Checksums: run `sha256sum -c SHA256SUMS` from this directory.
- The exact matrix commit is `65322aa539828421b6127df7ca2523824c9bd1af`; the FL
  gate commit is `ae15621`. The report/artifact commit is later and does not
  change the measured inputs.
