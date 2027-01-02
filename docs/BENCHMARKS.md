# Benchmarks and claim policy

**Rule:** this repository does not make production throughput, latency, scale,
or WAN claims. Functional gates are not benchmarks. The optional smoke suite is
a mock loopback micro-benchmark; it is labeled as such everywhere it appears.

## 1. What exists

| Item | What it measures | Claim level |
| --- | --- | --- |
| `make verify` / contract conformance | correctness gates (hashes, schema, parse, negatives) | correctness, not performance |
| Phase 2 harnesses | functional wiring: split inference, failover, authz, parity | functional evidence on tiny/loopback setups |
| FL Beta gates | functional acceptance: trainer → coordinator → adapter → engine | functional Beta scope, not throughput/quality |
| `sdk/bench/smoke.py` (`make bench-smoke`) | loopback chat latency/ops against the deterministic mock, plus example JSON parse throughput | machine-specific microbenchmark |
| `scripts/bench_edge.py` (`make bench-edge`) | real control plane + Gateway + deterministic stub: 100 sequential, 64 requests at concurrency 1/8/32, >=128 backlog probe | machine-specific microbenchmark; stub only, no inference |
| `scripts/bench_real.py` (`make bench-real`) | Gateway vs direct OpenAI-compatible upstream: warm, paired/interleaved, streaming TTFT, concurrency sweep | machine-specific microbenchmark; two 2026-12-29 runs (one INCONCLUSIVE, one COMPARED) disagree on direction, so there is no consistent product difference |
| `benches/` | imported Ghostlink/criterion benches (upstream code) | upstream tooling, not product claims |

There is no product benchmark suite that asserts a number for the fabric as a
whole. If a number is quoted, it must include: what was measured (mock vs real
Gateway, model, engine, hardware), the command, the date, and the claim level.

## 2. `make bench-smoke` (mock loopback)

```bash
make bench-smoke
# or:
python3 sdk/bench/smoke.py --requests 20
python3 sdk/bench/smoke.py --requests 10 --stream
python3 sdk/bench/smoke.py --requests 100 --base-url http://127.0.0.1:8000
```

What it does:

1. Starts the shared mock Gateway (or uses `--base-url`) with a fixed model and
   deterministic reply.
2. Warm-up requests are excluded.
3. Measures non-stream (or `--stream`) chat request wall time over N requests.
4. Reports p50/p95/min/max and requests/second, plus a separate in-process JSON
   parse throughput for the contract examples.
5. Prints environment (platform, Python version, request count, stream flag,
   Gateway version/contract version) and a disclaimer.

Example output from 2026-12-28 on this host (mock loopback, 20 requests,
5 warmup, non-stream):

```text
chat: 173.7 ops/s, p50 5.046 ms, p95 9.732 ms, min 1.679 ms, max 17.303 ms
example JSON parse: 26415.1 ops/s over 400 iterations
```

Streaming example (10 requests, 5 warmup):

```text
chat: 203.36 ops/s, p50 4.482 ms, p95 7.683 ms, min 3.456 ms, max 7.683 ms
example JSON parse: 38330.4 ops/s over 200 iterations
```

These numbers are not comparable across machines, load, Python/Node versions,
mock versions, or Gateway implementations. They are not tokens/sec, because no
model generates tokens; the mock returns a fixed string. Do not present them as
inference throughput or as latency SLOs.

### How to read it honestly

- `ops/s` here is HTTP requests/second against a mock, including client and
  server overhead; it says nothing about model speed.
- p50/p95 are sample quantiles of a small run; they are not stable percentiles
  and have no confidence interval. Increase `--requests` only if you also
  document the change; do not compare different N as if they were the same test.
- The parse figure is JSON parsing cost, not contract semantic validation
  (the conformance CLI does the full checks).
- Warm-up reduces first-request noise but does not eliminate JIT/allocator/page
  effects; report cold vs warm if it matters.
- Always state mock/real, local/WAN, and model/fixture.

## 3. Refusal list (do not claim without new evidence)

- No production throughput, tokens/sec, requests/sec, latency, or cost SLOs for
  the fabric, any model, or any hardware.
- No comparison to llama.cpp, vLLM, TensorRT-LLM, or other frameworks unless the
  same model, quantization, batch, context, hardware, and warm/cold conditions
  are documented — and even then label it a benchmark, not a guarantee.
- No WAN, multi-region, or internet-scale claims.
- No full-model FL, pre-training, or production FL quality/throughput claims.
- No "verified faster/better" language from tiny/loopback or fixture runs.
- No FL accuracy/fairness claims from the tiny fixture; the Beta gate is a
  functional acceptance gate, not an evaluation benchmark.
- No numbers carried across models, hardware, domains, or versions.

## 4. If you need a real benchmark

Define the question first. Minimum protocol:

1. **Workload:** model (digest/path), quantization, engine/version, hardware,
   context length, batch/concurrency, output tokens, sampling params.
2. **Conditions:** cold vs warm, single vs distributed, local vs WAN (if ever
   in scope), mock vs real, network path, CPU/GPU state, other load.
3. **Measurement:** wall clock and engine-reported timing where available;
   p50/p95 (and min/max) for latency; throughput with request/ token counts;
   separate TTFT and generation time if the engine exposes them; error/failure
   counts; no silent retries (count them).
4. **Reproducibility:** exact commands, commit/contract/Gateway/engine versions,
   environment, number of runs, outliers policy, raw data or script.
5. **Reporting:** claim level ("microbenchmark", "functional gate", "real
   benchmark"), sample size, variance, and what is not claimed. Do not average
   away failures or hide retries/timeouts.

Until such a run is documented, treat every performance statement as a claim
without evidence and do not repeat it.

## 5. FL Beta performance scope

FL Beta is tiny/LoRA on 2-3 LAN clients. The gate exercises the real path
(HF/PEFT trainer → Go coordinator → merged adapter → GGUF → llama.cpp) and
functional scenarios (persistence, signing, auth, metrics, tamper, restart,
fail-closed negatives). It is not a throughput or accuracy benchmark. Do not
derive tokens/sec, convergence rates, or quality comparisons from it; the full
real gate is documented separately and was rerun on 2027-01-02 (6/6 scenarios,
233 PASS lines / 205 harness assertions, 0 failed/notes/unverified) after
provisioning the CPU venv and llama-server; it is not a throughput/accuracy
benchmark.

## 6. Recording results

When adding a benchmark or updating a number, include:

- command (`make bench-smoke`, harness, or custom script) and flags;
- date, host, OS/arch, CPU/GPU, RAM, Python/Node/Go/Rust versions, engine and
  model digests, mock/real flag;
- request count, warmup, stream/non-stream, and whether retries are counted;
- raw output path or a pasted block with the disclaimer;
- claim level and explicit non-claims.

The bench script prints a `claim_level: microbenchmark` and
`not_product_benchmark: true` JSON block for machine-readable use. Keep that
metadata if you consume the output.

## 7. v1.0.5 tooling: edge/real harnesses and preflight

This section documents the harnesses added by `docs/v1.0.5-status-bench-tooling`
and the preflight/Helm/Docker behavior. Both harnesses are machine-specific
microbenchmarks. Neither is a product benchmark, and neither asserts a
throughput, latency, tokens/sec, or SLO claim.

### 7.1 Preflight: Helm and Docker

`make preflight` checks the toolchain and prints actionable errors:

```
make preflight
```

It requires `python3`, `go`, `cargo`, and `make`; requires `helm` on PATH
(because `make verify` includes the Helm Gateway coverage check); and reports
Docker as OK only when the daemon responds, with a clear warning otherwise
(`make verify` does not need Docker; `make docker-smoke`/`verify-full` do).
Exit code 2 when a required tool is missing.

`make verify` includes `helm-gateway-check`. A missing Helm binary now fails
loudly with exit 2 and install/PATH guidance instead of printing SKIP and
exiting 77:

```
ERROR: helm not found on PATH; cannot run Helm Gateway coverage.
Install Helm 3.13+ (https://helm.sh/docs/intro/install/) or add it to PATH, then re-run: make helm-gateway-check
If Helm is installed but not on PATH, export its directory, e.g. PATH=/tmp/helmbin:$PATH
To intentionally skip this check in an environment without Helm:
  MF_ALLOW_MISSING_HELM_CHECK=1 make helm-gateway-check
```

`MF_ALLOW_MISSING_HELM_CHECK=1` is an explicit, printed opt-out for an
environment that intentionally has no Helm; it exits 0 only after printing
warnings that the check was skipped by that opt-out. Observed on Desk-mini with
`PATH=/usr/bin:/bin`:

```
$ env PATH=/usr/bin:/bin make helm-gateway-check
ERROR: helm not found on PATH; cannot run Helm Gateway coverage.
...
make: *** [Makefile:32: helm-gateway-check] Error 2
EXIT=2

$ env PATH=/usr/bin:/bin MF_ALLOW_MISSING_HELM_CHECK=1 make helm-gateway-check
WARNING: helm not found on PATH; Helm Gateway coverage SKIPPED by explicit MF_ALLOW_MISSING_HELM_CHECK=1
WARNING: this is an explicit opt-out, not an automatic skip.
...
EXIT=0
```

Docker is optional for `make verify` and required for `verify-full`
(`verify` + `docker-smoke`). `make verify-full` fails loudly if the Docker
daemon is unavailable; it does not silently skip the smoke.

### 7.2 Commands

Run on Desk-mini (10.0.0.29) with Helm on PATH (`/tmp/helmbin`):

```
cd /home/ryan/mf-docs
export PATH=/tmp/helmbin:$PATH
make preflight      # exit 0
make verify         # exit 0
make bench-edge     # exit 0
make bench-real     # exit 0 (completed INCONCLUSIVE verdict in the JSON)
```

`bench-edge` writes `build/bench/edge.json`; `bench-real` writes
`build/bench/real.json` (both under gitignored `build/`). A completed
INCONCLUSIVE real-bench run exits 0; the JSON `status` and stderr line carry
the verdict. Setup/build failures exit 2.

Raw logs from this run (Desk-mini local paths): `/tmp/mf-verify.log`,
`/tmp/mf-bench-edge.log`, `/tmp/mf-bench-real4.log`.

### 7.3 Environment

- Host: Desk-mini 10.0.0.29, Linux x86_64, 4 cores, ~15 GB RAM.
- Docker 29.10.2 (daemon running); Helm v3.22.2+g408a021 at `/tmp/helmbin`;
  Go 1.26.8; Python 3.14.4; Rust/cargo 1.96.0.
- Real upstream: Ollama `qwen2.5-coder:3b` (Q4_K_M, ~1.9 GB) on
  127.0.0.1:11434, reached through the real bridge worker for the Gateway path.
- Branch `docs/v1.0.5-status-bench-tooling`; the recorded edge/real runs were
  made on the pre-squash commits 292d26d/d5a0279 (median-text/exit-code fixes).
  Final harness commit 06d4b03 adds runtime key generation only (no metric-
  affecting change). Date 2026-12-29.

### 7.4 `make bench-edge` result (2026-12-29, commit 292d26d)

Exit 0. Stub config: 20 ms per-job delay, 32 worker threads, 1024 listen
backlog / 1024-job queue. The matrix uses the real control plane + Gateway and
the deterministic stub (fixed string, no tokens).

```
status: COMPLETED
sequential: 100 / 100  p50 62.811 ms  p95 47.669 ms  (5 warm-up discarded)
concurrency 1:  64 / 64  p50 62.775 ms  15.943 rps
concurrency 8:  64 / 64  p50 76.064 ms 456.915 rps
concurrency 32: 64 / 64  p50 74.659 ms 535.804 rps
backlog probe: 1024 / 1024 completed, peak_queue_depth 224, rejected 0, backlog_ok true
claim_level: microbenchmark; microbenchmark: true; non_claims: 4
```

Latency includes the 20 ms stub processing delay and the CP+Gateway hop; this is
not inference throughput and not a product number. The backlog probe sends
direct bridge-contract jobs (the Gateway has no job queue) to a separate stub
with a 200 ms delay; it proves the stub absorbs >=128 pending jobs (peak 224)
without rejecting.

### 7.5 `make bench-real` results (2026-12-29; commits d5a0279 and 7b4d178)

Exit 0 in both runs. Setup: real control plane + real bridge worker + Ollama
upstream, same model/prompt/`max_tokens` (32) on both paths; 3 paired repeats x
3 requests, concurrency levels 1 and 8 with 4 requests per path per level, and
3 streaming repeats per path. The Gateway worker was verified via `/api/nodes`;
warm-up had 0 errors and there was no single-chunk streaming confound (32 chunks
per stream).

Run 1 (d5a0279) — **INCONCLUSIVE**:

```
paired: 9 / 9 both paths
  gateway p50 4146.240 ms   direct p50 4320.112 ms   (-4.02% Gateway)
  paired median delta +38.498 ms (Gateway slower in the median pair)
  wins: 4 Gateway faster / 5 direct faster / 0 ties
concurrency 1: gateway 4611.053 ms vs direct 6619.292 ms (-30.34% Gateway)
concurrency 8: gateway 16702.463 ms vs direct 13083.302 ms (+27.67% Gateway)
streaming: 3/3 each, 32 chunks each (not single-chunk)
  gateway TTFT p50 4449.516 ms, total p50 4450.243 ms
  direct   TTFT p50 2258.781 ms, total p50 4099.307 ms
reasons:
  - aggregate p50 Gateway 4146.2 ms vs direct 4320.1 ms (-4.02%)
  - concurrency-1 p50 Gateway 4611.1 ms vs direct 6619.3 ms (-30.34%)
```

Run 2 (7b4d178, final) — **COMPARED**:

```
paired: 9 / 9 both paths
  gateway p50 4475.715 ms   direct p50 4163.653 ms   (+7.49% Gateway)
  paired median delta +55.428 ms (Gateway slower in the median pair)
  wins: 4 Gateway faster / 5 direct faster / 0 ties
concurrency 1: gateway 4571.968 ms vs direct 4139.316 ms (+10.46% Gateway)
concurrency 8: gateway 16718.046 ms vs direct 13407.137 ms (+24.70% Gateway)
streaming: 3/3 each, 32 chunks each (not single-chunk)
  gateway TTFT p50 4393.893 ms, total p50 4395.241 ms
  direct   TTFT p50 2229.084 ms, total p50 4114.922 ms
confounds: none; faster_signals: none
```

The two runs disagree on direction: run 1 had the Gateway faster on aggregate p50
and concurrency-1 (INCONCLUSIVE by the task rule), while run 2 has the Gateway
slower on aggregate, median, concurrency-1, and concurrency-8 (COMPARED). Run
2's paired p95 is 8139 ms and mean delta 519.6 ms, so run-to-run variance is
large. The harness recorded what each run showed; this is not evidence of a
consistent product difference, and no throughput/latency number here should be
quoted as a spec, SLO, or benchmark result.

### 7.6 How to read these results

- Edge numbers are CP+Gateway+stub overhead with a fixed string and a deliberate
  stub delay; they say nothing about model speed or tokens/sec.
- Real-bench numbers are one host, one model, one quantization, one prompt, one
  `max_tokens`, and this run's ordering/load. They are not comparable across
  models, hardware, Gateway versions, or upstream versions.
- INCONCLUSIVE means the run could not establish a consistent Gateway-vs-direct
  difference (mixed signals, a faster proxied path, a confound, or errors). It
  does not mean the paths are equal.
- The refusal list in section 3 still applies: no production throughput/latency
  claims, no framework comparisons, no WAN/full-model FL claims, and no
  "verified faster/better" language from these microbenchmarks.