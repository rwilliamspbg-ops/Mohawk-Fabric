# CLAIM BOUNDARY — controlled multi-node WAN approximation

This package is a **controlled multi-node WAN approximation** of Byzantine/Sybil
federated-learning behavior. It is not a production multi-region BFT study and
not a formal security proof.

## What this package does show

- A real FL Beta full gate passed 6/6 real scenarios and 14/14 fast 2D scenarios
  on one RTX 3090 Vast.ai instance, including the HF/PEFT trainer, Go coordinator,
  merged adapter, llama.cpp LoRA engine, determinism, restart/auth/metrics/tamper,
  and negative cases.
- A 288-run / 96-cell controlled matrix completed with 288/288 runs ok and
  96/96 cells ok, 0 failures, across FedAvg, Multi-Krum, Coordinate Median, and
  Trimmed Mean; f ∈ {1,2}; Sybil ∈ {0,2}; six attacks; three seeds; three rounds;
  8 clients; 30 ms application latency and 1% frame/ACK loss.
- Measured aggregate results, per-run records, latency/loss counters, per-run logs,
  git SHAs, and checksums are included.

## Explicit non-claims

- **Not multi-region production BFT.** All nine processes ran on one host with
  loopback TCP. There was no cross-region routing, no real internet RTT, no
  multi-AZ failure domain, and no production network partition.
- **Not a formal security proof.** The matrix is a functional robustness/smoke
  matrix on a synthetic model and finite rounds. It does not prove convergence,
  accuracy, privacy, correctness under arbitrary adversaries, or security under
  a Byzantine model with network control.
- **Not a full WAN resilience claim.** Message loss/latency are injected at the
  application layer (`Link`), not with `tc`/netem on a physical path; there is no
  packet reordering, corruption, partitioning, crash, or node-failure model.
- **Not a production throughput/scale/availability benchmark.** 3 rounds, 3 seeds,
  8 clients, and a 32-dimensional model are deliberately small. No claim about
  wall-clock scaling, GPU utilization, or production latency.
- **Sybil is not independent signup/network identity.** Sybil clients are cloned
  Byzantine updates appended by the coordinator; there is no identity system,
  credentialing, or admission control.
- **Container isolation is not used.** The nine processes share one host, kernel,
  GPU, and scheduler; they are not isolated containers or VMs.
- **No claim that FedAvg or any robust aggregator is secure** under the full
  Byzantine/Sybil literature. The measured scale-attack deltas show that FedAvg
  was much more damaged than the robust aggregators in this matrix, but other
  attacks mixed across seeds and are not uniform margins.
- **Optional gates were not run.** Phase 2 real gate and real Gateway E2E were
  not executed because the required separate Phase 2 harness / OpenAI-compatible
  upstream plus model were not provisioned. Their absence is not a PASS.

## Documented limitations

1. Single primary instance; no second cheap instance / real inter-host latency.
2. Nine processes on one host, not 5–9 isolated containers/VMs.
3. Application-level latency/loss only; 30 ms one-way, 1% per data frame or ACK.
4. 3 rounds, 3 seeds, 8 clients, 32 dimensions, 256 train / 512 eval samples.
5. Byzantine/Sybil behavior is a coordinator-appended cloned update model, not
   independent malicious clients with network-level control.
6. No partition/crash/node-failure scenario; no formal adversary model.
7. The 288-run matrix is a functional robustness matrix, not a statistically
   powered experiment; seed/cell variability is visible (e.g. mixed deltas for
   label-flip/sign-flip/gaussian/ALIE).
8. The FL Beta gate used a pinned environment (transformers 4.46.3, peft 0.14.0,
   etc.) after an unpinned environment self-test failure; that pin is an
   environment-compatibility measure, not a product claim.
9. Cleanup is complete: instance 69260855 destroyed, throwaway Vast key 2813480
   deleted, local key directory removed, `show instances` reports 0 instances,
   and the final invoice-v1 charge for 69260855 is **$0.465** (below the
   $10.00 hard limit).

## Cost boundary

The hard limit is $10.00 USD total on Vast.ai, including storage, bandwidth, and
residual charges. The planned 4-hour all-in exposure at the observed all-in rate
($0.3025926/hour) was $1.210370, with a 20% GPU-quote buffer of $1.032889 on the
$0.215185/hour GPU quote. Actual final charge must be confirmed after destruction;
if it exceeds $10.00 or the instance cannot be destroyed, that is a blocker to be
reported, not a result to be inferred.
