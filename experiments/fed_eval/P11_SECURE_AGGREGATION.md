# Phase 1 — Native secure aggregation (skeleton) for `experiments/fed_eval`

Status: **implemented as a single-process protocol skeleton**, behind
`--secagg-mode`. The toy pairwise-mask path remains the default for single runs
and the baseline for the matrix runner; `native_secagg` is the new path. This is
**not** a production secure-aggregation service and **not** a claim of real
SecAgg/SecAgg+ deployment. Flower SecAgg/SecAgg+ integration was evaluated and
is **blocked** in the available Flower version — see [Flower integration](#flower-integration).

## What changed

| File | Change |
|---|---|
| `experiments/fed_eval/secagg_native.py` | New native protocol skeleton: fixed-point uint32 quantization, X25519 + HKDF pairwise masks, modular sum mod 2^32, abort-and-retry dropout, harness self-check against the plaintext mean. |
| `experiments/fed_eval/fed_eval.py` | `--secagg-mode {none,toy,native_secagg,flower_secagg}`, `--secagg-dropout-rate`, `--secagg-max-attempts`; per-round `secagg` stats and exact byte accounting for native; `flower_secagg` raises a clear `NotImplementedError`. Default for single runs is `toy` (baseline); `run_fed_eval.py` defaults to `none` to preserve the 63-run baseline. |
| `experiments/fed_eval/run_fed_eval.py` | `--secagg-mode`, `--secagg-dropout-rate`, `--secagg-max-attempts` threaded into every config; `--secure-agg` remains a deprecated alias for `toy`; limits text updated. |
| `experiments/fed_eval/tests/test_secagg_native.py` | New exactness/dropout/baseline regression tests (21 tests). |
| `experiments/fed_eval/tests/fixtures/toy_baseline.json` | Pre-Phase-1 outputs for the `none` and `toy` paths on a fixed tiny config (source commit `2063206`). |
| `experiments/fed_eval/bench_secagg_modes.py` | Fixed tiny-config benchmark: toy vs native vs plaintext, per-round time/bytes, dropout scenarios, provenance metadata. |
| `.github/workflows/fed-eval-p1.yml` | Fast CI gate: P0 + native tests and the benchmark artifact. |
| `Makefile` | `fed-eval-fast` includes `test_secagg_native.py`; new `fed-eval-p1` target regenerates the benchmark. |

## Mode semantics

| `--secagg-mode` | Behavior | Status |
|---|---|---|
| `none` | No masking; plaintext FedAvg. Matrix default; preserves the 63-run baseline. | Existing behavior, regression-pinned by fixture. |
| `toy` | Existing additive pairwise masks in one process (`secure_agg_masks`); last client unmasked for odd counts; no dropout handling; RNG-stream divergence vs plain (Phase 0 residual). | Baseline only. **Not** secure aggregation. |
| `native_secagg` | Quantized uint32 pairwise masks with X25519-derived per-pair keys; modular sum; abort-and-retry dropout; FedAvg only. | **Protocol skeleton**, single process, semi-honest assumptions only. |
| `flower_secagg` | Raises `NotImplementedError` explaining the Flower wiring gap. | Not implemented (see below). |

Secure aggregation is supported only with FedAvg aggregation in this toy
harness; `--secagg-mode native_secagg` with `multi-krum`/`fednova` raises
`ValueError`.

### Quantization and tolerance

Each client quantizes floating tensors to int32 with `q_scale` (default 2^16) and
clamps to `q_max` (default 2^24); integer buffers use scale 1 and no mask. The
aggregate is computed mod 2^32 and decoded as two's complement. The required
constraint is `n_clients * q_max < 2^31` for the modular sum to decode to the
true signed sum; the harness now raises `SecAggError` if that bound is violated.
With the default `q_max=2^24`, this supports up to 127 clients (not 128).

Tolerance definitions:

* **Modular exactness**: the masked uint32 sum must equal the quantized plain sum
  mod 2^32 — checked bitwise (`mask_sum_is_zero_modulus`).
* **Plaintext match**: the decoded mean must equal the plaintext mean of the
  quantized inputs within `0.5 / q_scale` (default `7.63e-6`) per element — the
  fixed-point rounding bound. Against the *unquantized* float mean, the error is
  the quantization/clipping error, reported as
  `quantization_max_abs_error` (measured ~6e-6 at default settings).
* Bitwise equality with the raw float32 plaintext average is **not** claimed:
  quantization is deliberate. The toy path is not bit-exact in full runs either
  (RNG-stream divergence).

## Dropout semantics (explicit)

| Scenario | Native behavior | Result |
|---|---|---|
| Client fails to register (`--wan-loss` or `drop_before_masks`) | Excluded before masks exist | Aggregate = plaintext mean over registered clients; `live_ids` records them; verified. |
| Client fails after masks (transient) | Round aborted, no global update, retried with fresh keys/live set | If a later attempt completes: `attempts > 1`, `aborted_attempts` counted, aggregate = plaintext mean over the final live set; verified. |
| Client fails after masks every attempt | `SecAggRoundError` after `max_attempts` | No partial/incorrect aggregate is returned; the caller must keep the previous global model. |
| All clients drop in an attempt | Attempt aborts; with the harness's deterministic guard one survivor remains so the budget is not wasted before the error path | Error if it persists. |

Toy mode has **no** mid-round dropout: `--secagg-mode toy` with
`--secagg-dropout-rate > 0` raises `ValueError`, because the toy mask algebra
requires all clients and cannot silently exclude one without breaking the sum.
WAN loss in native mode is pre-registration exclusion (clients never register),
not a post-mask dropout.

`max_attempts` defaults to 5. Abort-and-retry is a liveness cost: an adversary
(or a lossy link) can always force retries; with high per-attempt dropout and a
small budget, a round can fail outright. That is defined behavior, not a
silent wrong answer.

## Threat model

**Assumptions**

* Clients are honest-but-curious and follow the protocol; they may try to learn
  other clients' updates from traffic they see.
* The coordinator/server is honest-but-curious: it sees public keys, masked
  uint32 vectors, and the final sum, but (by construction) should not see
  individual contributions.
* The network is an in-process call graph in this harness. There is no real
  transport, so real-network adversary models (tampering, replay, traffic
  analysis) are out of scope.

**Protected by construction (not empirically demonstrated here)**

* A passive observer of the masked messages, without the pairwise keys, cannot
  recover individual updates from the masks alone; masks are X25519/HKDF-derived
  and pairwise, and telescope to zero mod 2^32.
* The coordinator does not need plaintexts to compute the sum.

**Not protected / not claimed**

* **Malicious/Byzantine clients**: arbitrary submissions, Sybil identities,
  collusions, and replay are not defended against. There is no input validation,
  no robustness (no Krum/trimmed mean), and no accountability.
* **Malicious coordinator**: it can refuse messages, infer from side channels, or
  (in this single-process harness) simply read everything, because all parties
  share one trust domain and one address space.
* **Endpoint compromise**: a fully compromised client leaks its own update.
* **DP/privacy budget**: no noise, no accounting, no formal guarantee. This is
  not DP.
* **Real network security**: no transport encryption/authentication is
  implemented; the masks are not a substitute for TLS/mTLS.
* **Liveness/availability**: dropout forces retries; there is no reconstruction,
  so an adversary can degrade availability.

Because every party is in one process, the harness cannot demonstrate the
semi-honest-coordinator property against a real adversary. The implementation is
a faithful protocol skeleton with explicit limitations, not a proof.

## Flower integration (evaluated, blocked)

`flwr` 1.47.0 provides `flwr.server.workflow.secure_aggregation.SecAggPlusWorkflow`
and `flwr.client.mod.secure_aggregation.secaggplus_mod`, but the workflow is not
wired into the public `flwr.serverapp.ServerApp` API in that release (no
`workflows` parameter; no in-package usage examples), and `flower` on PyPI is the
Celery monitoring UI, not Flower FL (the correct package is `flwr`). Wiring the
workflow manually would mean reimplementing the server loop around Flower's
modules, which is not "Flower integration" and would not be a production claim.

Therefore `--secagg-mode=flower_secagg` raises `NotImplementedError` with this
explanation. No Flower SecAgg+ claim is made. If a future Flower release exposes
a wired `ServerApp` workflow, this mode should be re-evaluated against the same
acceptance criteria (plaintext match, dropout, bytes/time).

## Verification performed

* `tests/test_secagg_native.py` (21 tests): all-complete exactness for 2/3/4/5/8
  clients; masks nonzero and not plaintext; round-id separation; dropout before
  masks; transient dropout after masks aborts then retries; persistent dropout
  raises; int32 boundary; `q_max` clipping; non-float buffers; quantization
  bound; and regression pins that `none`/`toy` still match
  `fixtures/toy_baseline.json` exactly and `--secure-agg` equals explicit `toy`.
* Harness end-to-end: native rounds report `verified_against_plaintext=true`,
  `attempts=1`, `mask_sum_is_zero_modulus=true`; a 5-client/5-round run with
  20% per-attempt dropout and 8 attempts completes with retries and verifies.
* CLI smoke: `--secagg-mode native_secagg` produces a result with verified
  rounds and ~7e-6 quantization error; `--secagg-mode flower_secagg` exits
  non-zero with the documented NotImplementedError.

## Benchmark (fixed tiny config, CPU)

`bench_secagg_modes.py` — 5 clients, 3 rounds, 1 central epoch, 1 local epoch,
`d_model=32`, `n_layers=1`, `seq_len=32`, `data_limit=256`, `threads=1`,
CPU-only; seeds 42/43/44.

| seed | plain delta | toy delta | native delta | |native−plain| | |toy−plain| | toy agg ms/round | native agg ms/round |
|---|---:|---:|---:|---:|---:|---:|---:|
| 42 | -0.020744 | -0.021337 | -0.020744 | 0.0 | 5.93e-4 | 0.874–1.083 | 41.39–65.27 |
| 43 | +0.053594 | +0.054171 | +0.053592 | 2e-6 | 5.77e-4 | 0.770–0.854 | 40.49–44.05 |
| 44 | +0.063966 | +0.066057 | +0.063966 | 0.0 | 2.09e-3 | 0.827–0.910 | 39.89–40.65 |

Per-round bytes (5 clients, 11,712 params / ~13,792 state elements): masked
payload 275,840 B (uint32, 4 B/element), handshake 800 B (5 public keys +
20 peer shares × 32 B), total 331,808 B including the 55,168 B downlink. The
plain payload is the same 275,840 B; native adds the 800 B handshake.

Interpretation:

* Native full-run deltas track plaintext to 0–2e-6 (quantization-level), while
  toy diverges by 6e-4–2.1e-3 because it draws masks from the global torch RNG
  (Phase 0 residual). Native masks are crypto-derived and do not consume the
  global RNG, so training trajectories stay aligned with plaintext apart from
  fixed-point quantization.
* Native aggregation costs ~40–65 ms/round vs ~0.77–1.08 ms/round for toy on this
  11.7k-parameter model (~30–50x). The overhead is per-pair X25519/HKDF and
  SHAKE expansion, not the modular sum; it is dominated by fixed per-round work
  at this tiny model size. This is a controlled microbenchmark, not a
  performance or throughput claim; measure on your model/hardware before
  drawing conclusions.
* Dropout scenarios: all-complete verified; drop-before-masks matches plaintext over
  the reduced live set; transient post-mask dropout aborts once and retries
  (attempts=2) and verifies; persistent dropout raises `SecAggRoundError`.

### Reproduction metadata for the benchmark

* Seeds: 42, 43, 44.
* Git: `2063206a35d513b517b7dcef096c7da10f0b3a1b` on branch
  `experiment/fed-eval-secure-dp-sybil`; working tree **dirty** at benchmark
  time (Phase 1 changes uncommitted: `fed_eval.py`, `secagg_native.py`,
  `bench_secagg_modes.py`, tests/fixture, workflow, Makefile).
* Hardware: Windows 11, AMD64 Family 26 Model 96 (Ryzen AI 7 350 class),
  16 logical CPUs, torch 2.14.1+cpu, CPU-only, no CUDA, Python 3.14.8,
  `threads=1`.
* Artifact: `experiments/fed_eval/results_p1_secagg/benchmark.json`.
* Regenerate: `python experiments/fed_eval/bench_secagg_modes.py`
  (or `make fed-eval-p1`).

## Limitations / not claimed

* Skeleton, not production: single process, in-process transport, no real
  dropout at the transport level, no malformed-input handling, no
  authentication/encryption of the channel.
* No malicious-client defense, no robustness, no accountability, no Sybil
  resistance.
* No DP: no noise, no privacy budget, no formal guarantee.
* Not bitwise identical to raw float32 plaintext aggregation (fixed-point
  quantization); tolerance is defined above.
* Flower SecAgg+/SecAgg+ integration is blocked in the available Flower version;
  `--secagg-mode=flower_secagg` raises rather than falling back silently.
* The benchmark is a tiny-config CPU microbenchmark; it is not a product,
  convergence, WAN, or throughput claim.

## Reproduction

```bash
# tests (fast, CPU)
python -m pytest -q experiments/fed_eval/tests/test_secagg_native.py

# end-to-end native vs plain on a tiny config
python experiments/fed_eval/fed_eval.py --secagg-mode native_secagg \
  --rounds 3 --clients 5 --central-epochs 1 --local-epochs 1 \
  --d-model 32 --n-layers 1 --n-heads 2 --ffn-dim 64 --seq-len 32 \
  --data-limit 256 --out /tmp/native.json

# matrix runner with the native path (FedAvg only)
python experiments/fed_eval/run_fed_eval.py --secagg-mode native_secagg \
  --methods fedavg --attacks none --seeds 42 --rounds 3 --clients 5 \
  --central-epochs 1 --local-epochs 1 --d-model 32 --n-layers 1 \
  --n-heads 2 --ffn-dim 64 --seq-len 32 --data-limit 256 --outdir /tmp/native_matrix

# benchmark artifact
python experiments/fed_eval/bench_secagg_modes.py
```

Note: `fed_eval.py` (single run) defaults to `--secagg-mode toy`; pass
`--secagg-mode none` for plaintext, `--secagg-mode native_secagg` for the
skeleton. `run_fed_eval.py` defaults to `none` to preserve the 63-run baseline.