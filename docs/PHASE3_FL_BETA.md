# Phase 3: FL Beta acceptance

Status: **full real FL Beta gate PASS (rerun 2027-01-02)**. The real HF/PEFT trainer -> Go
`federationd` -> merged adapter -> GGUF -> llama.cpp engine harness passes
6/6 scenarios, 233 PASS lines / 205 harness assertions, 0 failed/notes/unverified
(per-scenario summary counts: real-1 46, real-2 39, real-3 43, real-4 10,
real-5 23, real-6 44). This supersedes the earlier 2026-12-29 445 PASS-line
count in this file; 2027-01-02 is the current run.
The rerun used `/tmp/flvenv312` (Python 3.14, torch 2.14.1+cpu, transformers
5.27.1, peft 0.22.0) and the CPU llama.cpp build
(`/c/Users/rwill/Ghostlink/third_party/llama.cpp/build/bin/llama-server` plus
`convert_lora_to_gguf.py`). The 233 count includes every `[PASS]` line in the
run (preflight/probe/engine evidence, plus per-scenario PASS lines); the
per-scenario summary counts sum to 205 harness assertions. FL Beta is accepted for its Beta scope
(tiny/LoRA, 2-3 LAN clients, localhost/token/optional TLS; no WAN/plugin/full-model).

## What Phase 3 must decide

FL Beta is accepted only if the full product path works for small models/LoRA
adapters on 2-3 LAN clients:

1. **Scope/guardrails** — tiny/small model, LoRA/adapter updates only; no
   full-model training, pre-training, WAN, or plugin requirement.
2. **Trainer interface** — thin adapter training behind an interface over an
   existing fine-tuning runtime; local data never leaves the client; only
   update vectors/digests/bytes reach the coordinator.
3. **Round lifecycle** — participants selected, updates accepted, aggregation
   with a tested strategy, verification, publication, and clear failure states.
4. **Integrity** — update digests, dimensions, finiteness, duplicates, unknown
   clients, and tamper/replay cases fail closed; no partial/invalid publish.
5. **Aggregation/robustness** — FedAvg/median/trimmed mean/MultiKrum behave as
   specified; an extreme Byzantine update is excluded or bounded; MultiKrum
   requires n > 2f+2 and is not weakened for small rounds.
6. **Publication/engine** — the published adapter/delta has a verifiable digest
   and metadata, and the engine can load/run it (the production LoRA GGUF/loader
   path, not just a reference engine).
7. **Determinism/repeatability** — same inputs produce the same aggregate and
   artifact digest (ignoring timestamps).
8. **Production integration** — persistence/signing/auth/transport/observability
   appropriate for Beta; at minimum a documented, tested boundary.

The bridge contract v1.0.0 now includes
`mohawk.federated_adapter.beta` (`adapter_shape`, `adapter_a`, 64-float
`vector`, `selected`, LE float64 `digest`, and optional HMAC
`signature`/`signature_payload`/`key_id`). The Go `federationd` publishes that
artifact; the full harness materializes the merged PEFT adapter, converts it
to a GGUF LoRA, and loads it in llama.cpp. The 2D harness remains the fast
orchestration regression; the full real gate is separate.

## Beta harness slice

`scripts/fl_trainer.py` + `scripts/fl_beta_acceptance.py` use a tiny stdlib
reference model (fixed W/A, trainable B), a deterministic local-data SGD
trainer, and a reference engine. The Go `federationd` implements the internal
round API and uses the existing MultiKrum code. The harness covers:

- 3-client normal FedAvg, 3-client median with one extreme valid-digest
  outlier, and optional 5-client MultiKrum f=1 robustness.
- Negative cases: bad digest, non-finite, dimension mismatch, duplicate client,
  unknown participant, missing update, publish-before-complete, publish twice,
  invalid strategy/parameters.
- Determinism, data-locality payload checks, digest verification, selected
  indices, and reference-engine held-out MSE vs base.
- Real HTTP round trips through `federationd`; no mock coordinator.

This is the fast orchestration regression; it is useful for negative cases,
determinism, and payload/data-locality checks. The full real gate below is the
Beta acceptance evidence: it uses the real HF/PEFT trainer, Go coordinator,
merged adapter -> GGUF -> llama.cpp engine, and production-style persistence/
signing/auth/metrics/tamper checks. The 2D slice is not substituted for the
full gate.

### Harness results (real HTTP against the Go coordinator)

`python3 scripts/fl_beta_acceptance.py` builds the Go coordinator and drives it
over HTTP; it does not mock the coordinator. The recorded run:

| Scenario | Result | Evidence |
| --- | --- | --- |
| 3-client normal FedAvg | PASS (31 checks) | All 3 updates accepted; aggregate equals the client mean; artifact digest matches; held-out MSE 0.685828 -> 1.81e-13 |
| 3-client median + extreme valid-digest outlier | PASS (19 checks) | Outlier `[-8, 8]` excluded by median; aggregate equals the coordinate median and the good mean within 1e-6; MSE 0.685828 -> 1.62e-13 (outlier alone 31.74) |
| 5-client MultiKrum f=1 + outlier | PASS (23 checks) | Selected `[0, 3]`; outlier index 4 excluded; aggregate equals the mean of selected; MSE 0.568205 -> 2.14e-13 (outlier alone 32.07) |
| Negative cases 4a-4i | PASS (6+6+6+12+11+8+9+10+36 checks) | Bad digest, non-finite, dimension mismatch, duplicate, unknown participant, missing update, publish-before-complete, publish twice, invalid strategy/params all fail closed with documented codes; no artifact published for failed rounds |
| Determinism repeat | PASS (8 checks) | Aggregate/selected/artifact digest bit-identical; retrained payloads identical; only `created_at` differs |
| Data locality | PASS (25 checks) | Trainer payloads exactly `client_id`/`vector`/`digest`; no data keys in coordinator requests/round/artifact; blind rebuild matches |

Overall: **14/14 suites, 0 failed, 2 documented notes.** The notes are contract
ambiguities, not test failures: duplicate/unknown updates are rejected with 409
and ignored, leaving the round `running`/`planned` so it can complete with valid
participants. The contract now states that explicitly. Non-finite/dimension/digest
failures are fatal and mark the round `failed`.

These are tiny synthetic-model results, not benchmarks or production learning
claims.

## Full real gate (FL Beta acceptance)

`scripts/fl_beta_real_acceptance.py` drives the real path: it starts the Go
`federationd` with `FL_STATE_DIR`, `FL_AUTH_TOKEN`, and `FL_ARTIFACT_KEY`; runs
the HF Transformers+PEFT thin trainer on local JSONL for each client; submits
only `client_id`/`vector`/`digest`; verifies aggregates, A equality, digests,
HMAC signatures, and data locality; materializes the merged PEFT adapter,
converts it to a GGUF LoRA, starts llama.cpp with the base GGUF + adapter, and
checks `/completion`; then exercises restart/survive, bearer 401, metrics,
tamper, and negative cases. It does not mock the coordinator or engine.

| Scenario | Result | Evidence |
| --- | --- | --- |
| real-1 3-client FedAvg | PASS (46 checks) | Aggregate equals client mean; A exact; digest/signature valid; merged adapter/GGUF/llama-server 200 |
| real-2 3-client median + outlier | PASS (39 checks) | Outlier excluded; aggregate is coordinate median; A/signature/digest valid; engine 200 |
| real-3 5-client MultiKrum f=1 + outlier | PASS (43 checks) | Selects `[2,3]`, excludes outlier index 4; aggregate mean(selected); engine 200 |
| real-4 determinism (fresh server/clients) | PASS (10 checks) | Aggregate/artifact digest stable across fresh runs; only timestamps differ |
| real-5 restart/auth/metrics/tamper | PASS (23 checks) | Published round/artifact survives restart; signature/key_id/payload verify; missing/wrong bearer 401; `/health` 200; metrics counters; tampered artifact fails |
| real-6 negative cases (fail closed) | PASS (44 checks) | Bad/duplicate/unknown/non-finite/dimension/digest/publish-order/tamper cases return documented errors; no invalid publish; recovery round works |

Overall: **6/6 scenarios, 233 PASS lines / 205 harness assertions, 0 failed,
0 notes, 0 unverified.** The per-scenario summary counts sum to 205; the
remaining PASS lines are preflight/probe/engine evidence from the same run.
The fast 2D harness (14/14, 2 notes) is separate. These are tiny/loopback functional
checks, not throughput, latency, scale, or production-learning claims.

## Commands

```sh
make fl-beta          # fast 2D orchestration harness (14/14, 2 notes)
make fl-beta-full     # full real gate: 2D + HF/PEFT + Go coordinator + llama.cpp engine
make verify           # default CI/core checks; does NOT include the real external gate
cd control-plane && go test ./...
```

`make fl-beta-full` is the full FL Beta acceptance gate. It defaults to
`/tmp/flvenv312/bin/python` and `/home/ryan/.local/llama/src` when present;
for a portable setup run `make fl-real-env` (creates `.venv-fl` and installs
`requirements-fl.txt`) and set `FL_REAL_PYTHON` / `FL_REAL_LLAMA_SRC`. The
full gate is intentionally outside default `make verify`/CI because those
external prerequisites are not available in the hosted default job.

## Acceptance criteria and current status

| # | Criterion | Status |
| --- | --- | --- |
| 1 | Scope/guardrails: tiny/small, adapter-only, no full-model/WAN/plugin | PASS (1-layer fixture; no full-model/WAN/plugin path) |
| 2 | Thin trainer over an existing runtime; data-local | PASS (HF Transformers+PEFT thin trainer; frozen shared A, B-only; update-only payload) |
| 3 | Round lifecycle and clear failures | PASS (real create/update/complete/publish; 2D + real; restart/negative) |
| 4 | Integrity/digest/duplicate/non-finite/dimension | PASS (real negatives; duplicate/unknown 409-ignored per contract; non-finite/dimension/digest fatal) |
| 5 | Aggregation/robustness incl. MultiKrum n>2f+2 | PASS (real FedAvg/median/MultiKrum; outlier excluded; 5-client f=1 selects 2 good) |
| 6 | Publication digest/metadata and engine load | PASS (A/B/digest/signature artifact; merged PEFT -> GGUF LoRA -> llama-server 200) |
| 7 | Determinism/repeatability | PASS (real-4 fresh server/clients; 2D repeat) |
| 8 | Production integration/persistence/signing/auth/transport | PASS for Beta (FL_STATE_DIR restart/survive, HMAC, bearer 401, metrics, tamper; optional TLS documented); remote/mTLS/WAN out of scope |

**Gate result: full real gate PASS; FL Beta ACCEPTED (Beta scope).** All eight
criteria are satisfied by the real gate and the 2D regression: 6/6 real
scenarios, 233 PASS lines / 205 harness assertions, 0 failed/notes/unverified;
2D 14/14, 0 failed, 2 notes. The 2D slice alone is not the full proof; the real gate is.

## Post-Beta limits / out of scope

- Remote/mTLS, production WAN, plugin requirement, full-model/pre-training, and
  production-scale throughput/HA/security-audit claims remain out of scope for
  this Beta acceptance.
- No throughput/latency/learning-quality numbers are claimed from the tiny
  loopback runs; the full gate is functional evidence, not a benchmark.