# Topology and latency/loss injection — controlled WAN approximation

## Physical/logical topology

One primary Vast.ai instance (`69260855`, host `39e1291147f9`, California, US):

- 1 coordinator process: real TCP FL server with Phase 3 aggregators and
  Byzantine/Sybil update logic.
- 8 client processes: deterministic shards, one per client.
- Total: 9 processes on one host, one GPU, one kernel, one scheduler.
- Sybil identities are cloned Byzantine updates appended by the coordinator
  (participants 8 with Sybil=0, 10 with Sybil=2), not separate processes.
- No second instance; no containers; no real inter-host routing.

## Transport and WAN model

`experiments/fed_eval/wan_netem.py` implements a stop-and-wait application-level
message layer over TCP:

- Each data frame has a sequence number and requires an ACK.
- `latency_ms=30.0` is applied once per successful send (one-way per direction).
- `loss_prob=0.01` is applied independently to data frames and ACKs at each
  endpoint; lost frames are retransmitted with the same sequence number until
  ACKed or the retry limit is reached.
- `ack_timeout=2.0` bounds one ACK wait; `max_retries=100` bounds link retries.
- `wan_bft_harness.py` starts one server plus eight clients, exchanges three
  rounds, and records per-round/global metrics and link statistics.
- The netem receiver buffers out-of-order frames by sequence number and waits for
  the predecessor; this avoids aborting a round when an ACK is lost and a newer
  frame arrives. It raises only if the predecessor does not arrive within a
  bounded timeout.

This is **not** `tc`/netem on a physical NIC and not a real internet path. It is
an application-level emulation of one-way latency and frame/ACK loss. The
harness runs on CPU; the FL Beta gate used the GPU/llama.cpp path where required.

## Matrix constants

- Clients: 8; coordinator: 1; rounds: 3; dimension: 32; train samples: 256;
  eval samples: 512; batch: 32; local steps: 3; lr: 0.01; ack timeout: 2.0 s.
- Aggregators: fedavg, multi-krum, coordinate-median, trimmed-mean.
- f: 1, 2; Sybil: 0, 2; attacks: none, label-flip, scale, sign-flip, gaussian,
  alie; seeds: 42, 43, 44.
- Scale attack: 5.0; Gaussian sigma: 0.01; ALIE scale: 1.0.
- Retries at the matrix level: 2; actual attempts per run: 1 (all 288).
- Latency/loss: 30 ms one-way, 1% loss per data frame/ACK.

## Execution record

- Workdir on remote: `/root/Mohawk-Fabric`, branch `verify/wan-bft-20261231`,
  commit `65322aa539828421b6127df7ca2523824c9bd1af`.
- Output: `/root/wan_bft_full`; results copied to this artifact package.
- Wall clock: 2,625.319 s; 288/288 runs ok; 96/96 cells ok; 0 failures.
- FL Beta full gate: commit `ae15621`, log `logs/fl_beta_full.log`;
  6/6 real scenarios + 14/14 fast 2D, 0 failed/unverified.
