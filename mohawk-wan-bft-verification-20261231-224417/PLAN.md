# PLAN — planned vs executed (WAN/BFT verification, 2026-12-31)

Hard budget: **$10.00 USD total** on Vast.ai, including storage, bandwidth, and residual
charges. All work used one primary instance; no second instance was rented.

## 1. Offer and cost quote before renting

- Ask/offer ID: **64447116**
- GPU: NVIDIA RTX 3090, 24576 MiB
- CPU: 192 vCPU (`cpu_cores_effective` 24 for the observed workload)
- Disk: 241.0 GB; RAM: 251 GB reported
- CUDA max: 13.3; observed driver 610.57.04 / CUDA 12.4 runtime
- Quoted on-demand price: **$0.215185/hour** for the GPU; the instance API reported
  `dph_total` **$0.3025925925925926/hour** including storage/bandwidth components.
- Reliability: 0.9959374 (search) / 0.9959857 (instance record); California, US.
- Planned hard cap: **4.0 wall-clock hours**.
  - GPU at the quoted rate: 4.0 × $0.215185 = **$0.860741**
  - With the observed all-in hourly rate: 4.0 × $0.3025926 = **$1.210370**
  - 20% buffer on the GPU-only quote: **$1.032889**
  - Planned maximum exposure was kept under **$3.00**, well inside the $10.00 cap.
- A second cheap instance was not rented: the single-host 9-process topology was
  sufficient, and inter-instance routing would have added cost and failure modes
  without changing the controlled approximation.

## 2. Topology and execution

- One primary Vast.ai instance (**69260855**), host `39e1291147f9`, SSH
  `ssh9.vast.ai:31310`, public IP `167.104.172.169`.
- One throwaway Ed25519 SSH key was attached (Vast key ID 2813511, comment
  `mohawk-wan-bft-throwaway`). The old key from the earlier Phase 3 run was not
  used on this instance.
- Repo clone: `/root/Mohawk-Fabric`, branch `verify/wan-bft-20261231`.
- Topology: **9 processes on one host** — 1 coordinator plus 8 clients. Real TCP
  loopback is used by the harness; the WAN model is the application-level
  `Link` in `experiments/fed_eval/wan_netem.py` (stop-and-wait TCP messages and
  ACKs with per-direction latency and frame/ACK loss).
- Latency/loss settings: **30 ms one-way latency**, **1% loss probability** per
  data frame or ACK, 3 rounds, 8 clients, 32-dimensional model, 256 train samples,
  512 eval samples, batch 32, 3 local steps, lr 0.01, ack timeout 2.0 s.
- The run was executed on commit **65322aa539828421b6127df7ca2523824c9bd1af**
  (`verify/wan-bft-20261231`). The FL Beta full gate was executed on
  **ae15621** (same branch, before the netem buffering fix).

## 3. Attack matrix and executed commands

Full matrix:

```text
4 aggregators × f ∈ {1,2} × Sybil ∈ {0,2} × 6 attacks × 3 seeds
= 4 × 2 × 2 × 6 × 3 = 288 runs / 96 cells
```

Aggregators: `fedavg`, `multi-krum`, `coordinate-median`, `trimmed-mean`.
Attacks: `none`, `label-flip`, `scale`, `sign-flip`, `gaussian`, `alie`.
Seeds: 42, 43, 44. Rounds: 3. `scale=5.0`, Gaussian sigma=0.01, ALIE scale=1.0.
Sybil identities are cloned Byzantine updates appended by the coordinator, so
participants are 8 (Sybil=0) or 10 (Sybil=2); Byzantine count is f plus Sybil.

Exact command:

```bash
python3 experiments/fed_eval/run_wan_bft.py \
  --outdir /root/wan_bft_full \
  --rounds 3 --clients 8 \
  --aggregators fedavg multi-krum coordinate-median trimmed-mean \
  --f-values 1 2 --sybil-values 0 2 \
  --attacks none label-flip scale sign-flip gaussian alie \
  --seeds 42 43 44 --retries 2
```

Planned vs executed:

| Item | Planned | Executed |
|---|---|---|
| FL Beta full real gate | `make fl-beta-full` on primary GPU | PASS 6/6 real scenarios + 14/14 fast 2D; 0 failed/unverified |
| WAN matrix | 288 runs, 96 cells, 3 seeds, 3 rounds | **288/288 ok, 96/96 cells ok, 0 failures**; 2,625.319 s wall clock |
| Retries | up to 2 per run | Every run succeeded on attempt 1; `attempts=1` for all 288 |
| Latency/loss injection | 30 ms / 1% via application Link | Same; captured in `results/summary.csv` and `results/latency_loss_summary.csv` |
| Optional Phase 2 real gate | only if budget remains | Not run: repo docs state `make phase2` needs a separate RPC-enabled llama.cpp/GGUF harness and was not invoked |
| Optional real Gateway E2E | only if budget remains | Not run: requires an OpenAI-compatible upstream plus a model; no such upstream/model was provisioned |
| Cleanup | destroy instance, delete keys, confirm 0 instances | Executed: instance 69260855 destroyed, throwaway Vast key 2813480 deleted, local key directory removed, `show instances` reports `total_instances 0`; final invoice-v1 charge for 69260855 is **$0.465** (below the $10.00 cap). |

## 4. Artifact handling

- Full per-run logs/JSON were retained under `/root/wan_bft_full/runs` and packaged
  as `results/runs.tar.gz`; `results/runs.jsonl`, `results/summary.csv`,
  `results/results.json`, `results/matrix_meta.json`, and `results/topology.json`
  are included separately.
- The FL Beta full gate log is `logs/fl_beta_full.log`; the WAN matrix log is
  `logs/wan_matrix.log`.
- `SHA256SUMS` covers every artifact file except the checksum file itself.

## 5. Limitations recorded before claiming anything

- This is a **controlled multi-node WAN approximation on one host**, not a
  multi-region, multi-AZ, or production WAN BFT study.
- Latency/loss are application-level `Link` delays/drops, not `tc`/netem on a
  physical network path; there is no real internet routing or cross-region RTT.
- Nine processes are not isolated containers; all share one host, kernel, GPU,
  and scheduler.
- Sybil behavior is implemented as cloned Byzantine update IDs appended by the
  coordinator, not independent network identities or signup controls.
- The 3-seed/3-round matrix is a functional robustness matrix, not a
  statistically powered or throughput/scale benchmark.
- No formal security proof is claimed. The report records measured behavior only.

## 6. Cleanup obligation

Instance 69260855 was destroyed, throwaway Vast key 2813480 was deleted, the
local key directory was removed, `show instances` reports `total_instances 0`,
and the final invoice-v1 charge for 69260855 is **$0.465** (below the $10.00
hard limit). See `results/final_invoice_69260855.json`,
`results/instance_query_after_destroy.json`, and `instance_metadata.txt`.
