# WAN/BFT verification plan (2026-12-31)

Hard budget: **$10.00 USD total** for Vast.ai, including storage, bandwidth, and residual
charges. This branch records the offer quote, topology, attack matrix, and cleanup before
renting. This is a **controlled multi-node WAN approximation**, not a multi-region or
production BFT study.

## Selected offer (quote before renting)

- Ask ID: **64447116**
- GPU: RTX 3090, 24 GB VRAM (`gpu_ram` 24576 MiB)
- CPU: 192 vCPU; disk: 241.0 GB; CUDA max: 13.3
- On-demand price: **$0.215185/hour**
- Reliability: 0.9959374; location: California, US; available duration: ~31 days
- `verified` is not exposed as a boolean by the Vast search API in this CLI; host
  reliability and long available duration are the selection criteria. No VM-deverified
  field was returned. I will re-check the instance after boot and record actual GPU/CUDA
  and any deverified status.

## Estimated maximum cost

- Planned hard cap: 4.0 wall-clock hours.
- GPU: 4.0 × $0.215185 = **$0.860741**.
- Add 20% buffer: **$1.032889**.
- Storage/bandwidth/residual allowance: < $1.00 (241 GB disk, small artifacts, one
  primary instance; no second instance planned).
- Planned maximum exposure: **under $3.00**, well inside the $10.00 hard cap.
- If the job exceeds 4 hours or the observed charge approaches $3.00, stop and destroy
  the instance; do not extend without a new quote.

## Topology

Primary instance only, 9 processes on one host (coordinator + 8 clients) using real
TCP loopback and the application-level Link. There is no Docker container requirement;
the task's "containers/processes" option is satisfied by nine processes. If Docker
becomes available, the same harness can be containerized later; it is not required.

1. `coordinator` — real TCP FL server with Phase 3 aggregators and attack/Sybil logic.
2. `client-0` … `client-7` — eight real clients, each with a deterministic shard.

Sybil identities are cloned Byzantine updates appended by the coordinator, so the
participant count is 8 (Sybil=0) or 10 (Sybil=2) without extra processes. Byzantine
clients are the first f clients (f ∈ {1,2}); the remaining clients are honest. No second
instance is planned; a second cheap instance would require real inter-host routing and
is out of scope unless residual budget is clearly sufficient.

Latency/loss: application-level `Link` (stop-and-wait TCP message/ACK with retransmission)
on every connection, with per-endpoint one-way latency and frame/ACK loss. This is
application-layer emulation, not `tc`/netem on a physical link. It is documented as a
controlled approximation, not a real internet path.

## Test matrix

- Clients: 8 clients + 1 coordinator = 9 processes. Byzantine f ∈ {1, 2}; Sybil
  identities ∈ {0, 2} (Sybil clones appended as Byzantine IDs; participants 8 or 10,
  honest count 8-f or 7-f).
- Aggregators: `fedavg`, `multi-krum`, `coordinate-median`, `trimmed-mean`.
- Attacks: `none`, `label-flip`, `scale`, `sign-flip`, `gaussian`, `alie`.
- Seeds: 42, 43, 44 (3 seeds); 3 rounds per run. Baseline is attack `none` with the
  same aggregator/f/Sybil settings. Full matrix: 4 aggregators × 2 f × 2 Sybil × 6
  attacks × 3 seeds = 288 runs (plus retries for transient link failures).
- Also run the Phase 3 full matrix in-process if time permits? Priority is the real WAN
  matrix; the in-process full matrix was already verified in PR #31. Do not duplicate the
  1,440-run matrix here unless budget/time remains after the real matrix.
- Capture per round: server/client logs, per-round seconds/bytes/throughput, link stats
  (sent/dropped/retries/ack timeouts/received/duplicate), selected/retained indices,
  Byzantine inclusion counts, final MSE/delta, and digests/signatures where applicable.

## Phase order

1. Preflight: SSH, GPU/CUDA, Docker/Compose, repo commit, dependency install, throwaway key.
2. Real FL Beta full gate (`make fl-beta-full` or equivalent) on the primary GPU; capture
   full transcript and per-scenario results. If prerequisites cannot be provisioned within
   budget/time, record exactly what ran and do not fake the gate.
3. Deploy the 5-container WAN topology; run baseline (`none`) and each attack/aggregator
   combination; capture artifacts and latency/loss stats.
4. Optional residual real gates (Phase 2 or Gateway E2E) only if budget remains.
5. Download package, hash everything, destroy the instance, delete the throwaway key,
   confirm 0 instances and final invoice ≤ $10.

## Artifact package

`mohawk-wan-bft-verification-YYYYMMDD-HHMMSS/` with `VERIFICATION_REPORT.md`,
`PLAN.md`, `CLAIM_BOUNDARY.md`, `instance_metadata.txt`, transcripts, topology/attack
configuration, per-run CSVs/JSON, latency/loss measurements, plots if generated,
SHA256SUMS, and exact commit/branch/PR references.

## Claim boundary

Controlled multi-node WAN approximation on one host with 5 containers/processes and
application-layer latency/loss. Not a multi-region production BFT study, not a formal
security proof, not a full WAN resilience claim. Node count, topology, and latency-loss
injection method are documented limitations. The real FL Beta gate is a functional Beta
acceptance run, not a throughput/latency/scale benchmark.