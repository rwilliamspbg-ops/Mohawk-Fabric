# Phase 3: FL Beta acceptance

Status: implementation in progress. The internal API and acceptance harness are
being built against `PHASE3_FL_CONTRACT.md`; final results are recorded below
after the harness runs. This is not a claim that FL Beta is accepted yet.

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

The published `mohawk.federated_round` contract currently has participants with
`update_digest`/`bytes` and statuses, but no vector/aggregate/adapter artifact
message. Extending the contract is part of the gate; the current internal
`federationd` API is explicitly a harness slice, not the published wire
contract.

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

This slice proves orchestration behavior. It does **not** prove the production
runtime/engine path: the reference trainer is not an existing fine-tuning
runtime, and the reference engine is not Rust Ghostlink loading a LoRA GGUF.
Those remain gate blockers until integrated and re-accepted.

## Commands

```sh
make fl-beta
cd control-plane && go test ./...
make verify
```

`make fl-beta` builds/runs the Go coordinator and the Python harness. It is a
separate gate while the production runtime/engine gaps are open; it is not yet
part of `make verify`/CI.

## Acceptance criteria and current status

| # | Criterion | Status |
| --- | --- | --- |
| 1 | Scope/guardrails: tiny/small, adapter-only, no full-model/WAN/plugin | Design; harness uses tiny reference model, no plugin/full-model path |
| 2 | Thin trainer over an existing runtime; data-local | Open — reference trainer only; production runtime integration missing |
| 3 | Round lifecycle and clear failures | Slice target; results pending |
| 4 | Integrity/digest/duplicate/non-finite/dimension | Slice target; results pending |
| 5 | Aggregation/robustness incl. MultiKrum n>2f+2 | Slice target; results pending |
| 6 | Publication digest/metadata and engine load | Partial — artifact/reference engine only; Rust engine loader open |
| 7 | Determinism/repeatability | Slice target; results pending |
| 8 | Production integration/persistence/signing/auth/transport | Open — in-memory harness only |

**Gate result: FL Beta NOT ACCEPTED** until rows 2, 6 (production engine), and
8 (production integration/contract extension) close and the full harness passes.
The orchestration slice may pass without making the overall Beta gate green.

## Known blockers / next work

- Replace the stdlib reference trainer with a thin adapter over an existing
  fine-tuning runtime, preserving data locality and the update/digest contract.
- Extend the published contract with the vector/aggregate/adapter artifact
  message and validate it through the contract/SDK checks.
- Integrate the published adapter with the Rust engine (LoRA GGUF or the
  project's supported adapter format) and run inference on the real engine.
- Add persistence/signing/auth/transport/observability or explicitly document
  the Beta in-memory boundary.
- Keep a raw/no-supervisor or no-runtime negative path if a harness boundary is
  used; do not let a fixture green stand in for the production route.

No throughput/latency numbers are claimed from the tiny loopback slice.