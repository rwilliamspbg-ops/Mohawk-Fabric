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
real gate is documented separately and was rerun on 2026-12-29 (6/6 scenarios,
445 PASS lines, 0 failed/notes/unverified) after provisioning the CPU venv and
llama-server; it is not a throughput/accuracy benchmark.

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