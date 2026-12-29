# FL Beta real-integration contract (single-tensor LoRA)

Status: implementation contract for the full FL Beta path. This builds on
`PHASE3_FL_CONTRACT.md` and `PHASE3_FL_BETA.md`; the 2D orchestration harness
remains the fast regression gate. The full gate runs both harnesses.

This is a **Beta** path: tiny model, one LoRA tensor, 2–3 clients by default
(optional 5-client MultiKrum robustness), localhost/loopback transport with a
bearer token, no full-model training, no pre-training, no production WAN, and
no plugin requirement. Data stays on clients; only the flat B update and its
digest reach the coordinator. The coordinator never receives training text or
labels.

## 1. Fixed fixture and adapter shape

Use the checked-in fixture `tests/fixtures/fl-tiny-llama/`:

- `hf/` — a 1-layer `hf-internal-testing/tiny-random-LlamaForCausalLM`
  checkpoint (config, tokenizer, weights) for the thin trainer. The 1-layer
  truncation is deterministic and is part of the fixture.
- `base.gguf` — the same 1-layer model converted for llama.cpp/Ghostlink.
- `README.md` — source, derivation, checksums, and license/notice note.

The adapter is a single LoRA tensor on
`model.layers.0.self_attn.q_proj`:

- rank `r = 4`
- `A` shape `[4, 16]` (fixed/shared across clients for a round)
- `B` shape `[16, 4]` (per-client trained; aggregate is FedAvg/median/etc.)
- flat `vector` is `B` row-major, length `16*4 = 64`
- `adapter_shape = {"a": [4, 16], "b": [16, 4]}`
- `adapter_a` is the nested `4 x 16` A matrix

The coordinator does not interpret the tensor math; it validates/store the
shape/A, aggregates the flat B vector by the round strategy, and publishes
`A` plus the aggregate `B`. The engine/harness materializes a PEFT adapter with
that A/B and converts it to a GGUF LoRA for the real engine.

## 2. Coordinator API additions

The existing endpoints remain:

- `GET /v1/federation/status`
- `POST /v1/federation/rounds`
- `POST /v1/federation/rounds/{round_id}/updates`
- `POST /v1/federation/rounds/{round_id}/complete`
- `POST /v1/federation/rounds/{round_id}/publish`
- `GET /v1/federation/rounds/{round_id}`

Add `GET /v1/federation/metrics` (JSON counters) and the env/state below.

### Start round

Request adds `adapter_a` (nested A array; optional for the 2D harness, required
for the real path):

```json
{
  "round_id": "fl-real-001",
  "participants": ["c1", "c2", "c3"],
  "strategy": "fedavg",
  "base_model": "tests/fixtures/fl-tiny-llama",
  "dimension": 64,
  "f": 0,
  "m": 0,
  "adapter_shape": {"a": [4, 16], "b": [16, 4]},
  "adapter_a": [[... 4 rows of 16 ...]]
}
```

Validation:

- `adapter_a` must be a finite rectangular JSON array with shape exactly
  `adapter_shape.a`; on mismatch -> 400.
- `dimension` must equal the flattened B length (`len(b)` product); on mismatch
  -> 400/422 per existing rules.
- The 2D harness may omit `adapter_a`; the artifact then omits it. The real
  path must include it.
- The start response/GET round includes `adapter_a` when present, so the
  orchestrator/engine path can see the exact shared A.

### Artifact

Publish returns/GET exposes:

```json
{
  "schema": "mohawk.federated_adapter.beta",
  "round_id": "fl-real-001",
  "strategy": "fedavg",
  "base_model": "tests/fixtures/fl-tiny-llama",
  "dimension": 64,
  "adapter_shape": {"a": [4, 16], "b": [16, 4]},
  "adapter_a": [[...]],
  "selected": [0, 1, 2],
  "vector": [64 floats],
  "digest": "sha256:...",
  "signature": "hex-or-empty",
  "key_id": "...",
  "created_at": "..."
}
```

- `vector` is the aggregate B, row-major, length 64; `digest` is SHA-256 over
  little-endian float64 bytes of `vector` (existing rule).
- When `FL_ARTIFACT_KEY` is set, `signature` is HMAC-SHA256 over a canonical
  JSON encoding of the artifact with `signature`/`key_id` omitted, and
  `key_id` is the first 16 hex chars of SHA-256(key). The canonical form is
  sorted keys, compact separators, UTF-8; the artifact also carries
  `signature_payload` (base64url of those exact bytes) so an external verifier
  can HMAC the bytes and compare the decoded object to the artifact. The
  coordinator computes it on publish and verifies it on GET/publish; an invalid
  signature is a clear error (409/422 per existing error mapping). When unset,
  signature/key_id/signature_payload are empty and the local harness still
  works; production must set the key.
- The artifact is in memory or in `FL_STATE_DIR`; no data keys.

### Environment / production integration

- `FL_ADDR` listen address (default `127.0.0.1:8081`); print
  `listening on <addr>`.
- `FL_STATE_DIR` optional directory for durable JSON snapshots. When set, save
  atomically after state changes and load on startup; when unset, in-memory.
  Use mode `0700`/files `0600`; include a schema/version and handle corrupt
  state with a clear startup error.
- `FL_AUTH_TOKEN` optional bearer token. When set, require
  `Authorization: Bearer <token>` for every `/v1/federation/*` route except
  `/health`; missing/wrong -> 401 `unauthorized`. When unset, no auth (local
  harness); production must set it.
- `FL_ARTIFACT_KEY` optional HMAC key; production must set it.
- `FL_TLS_CERT` + `FL_TLS_KEY` optional: serve HTTPS instead of HTTP when both
  are set. Remote/mTLS remains post-v1.0; Beta LAN uses loopback/TCP + token
  and optional TLS.
- `GET /v1/federation/metrics` returns counters such as rounds started,
  updates accepted, publishes, errors; auth follows the token rule.
- Request logging to stderr with round id/status/path; no data or tokens in
  logs.

## 3. Thin trainer (existing runtime)

`scripts/fl_runtime_trainer.py` is a thin adapter over Hugging Face Transformers
+ PEFT (the existing fine-tuning runtime), not a new training math implementation.

CLI:

```sh
python3 scripts/fl_runtime_trainer.py \
  --base tests/fixtures/fl-tiny-llama/hf \
  --data client.jsonl \
  --adapter-a A.json \
  --adapter-shape '{"a":[4,16],"b":[16,4]}' \
  --client-id c1 \
  --out client1 \
  --steps 80 --lr 0.02 --seed 1
```

Behavior:

- Loads the HF base/tokenizer and a PEFT LoRA model targeting
  `model.layers.0.self_attn.q_proj` with rank 4, alpha 8.
- Loads the shared A from `A.json` into `lora_A.weight`, freezes A, trains B
  only with local JSONL text; deterministic seed/data order; writes a client
  adapter directory for debugging.
- Writes `update.json` with exactly `client_id`, `vector` (flat B row-major,
  length 64), and `digest` (SHA-256 over LE float64 bytes). It must not write
  data/labels into the update; the harness asserts the key set.
- Exits nonzero on shape/load/finance errors; prints the digest/shape.

The coordinator receives only the update; the client adapter directory stays
local and is not submitted.

## 4. Real acceptance harness

`scripts/fl_beta_real_acceptance.py` drives the full path:

1. Build/start the real Go coordinator on a free port with `FL_STATE_DIR`,
   `FL_AUTH_TOKEN`, `FL_ARTIFACT_KEY`; wait for `/health`.
2. Generate a deterministic shared A (seed 777, shape 4x16); write `A.json`.
3. Start rounds:
   - 3-client FedAvg (normal), 3-client median with one outlier client whose
     trainer data/target is shifted (valid digest), and optional 5-client
     MultiKrum f=1 with one outlier. The real trainer produces every B; no
     hand-edited vectors for the normal path.
4. For each round: each client runs the thin trainer on local JSONL data,
   submits only `client_id`/`vector`/`digest`; complete/publish; verify status,
   selected, aggregate equals the expected strategy result, artifact A equals
   the shared A, digest/signature are valid, and no data keys leak.
5. Materialize the published adapter: load the HF base + PEFT q_proj, set A
   and aggregate B, save, convert with the llama.cpp LoRA-to-GGUF converter,
   start `llama-server` with the base GGUF + adapter (`-fa off` on this CPU
   build), run `/completion`, and assert HTTP 200 with non-empty output. Do
   this for the FedAvg artifact at minimum; the other strategies are checked
   end-to-end through the coordinator/aggregation and, where practical, the
   same engine load.
6. Production boundaries: restart the coordinator with the same
   `FL_STATE_DIR`, verify the published round/artifact/signature survives;
   send requests without/wrong bearer token -> 401; check metrics; tamper a
   copy of the artifact and verify the coordinator/signature logic (unit test
   covers the server; the harness verifies the published signature).
7. Determinism: repeat a fresh FedAvg round with fresh clients/server and
   compare aggregate/artifact digest ignoring `created_at`.

Exit 0 only when all required scenarios pass; print PASS lines with statuses,
selected indices, aggregate/digest/signature, MSE/load evidence, and any
unverified item. Clean up servers/temp files; leave no `__pycache__` in
`scripts/`; no mocks of the coordinator or engine.

## 5. Full gate and mapping

`make fl-beta-full` runs:

- `make fl-beta` — existing 2D orchestration/negative/determinism/data-locality
  harness (fast, stdlib).
- `make fl-beta-real` — this real HF/PEFT + coordinator + engine gate.

Mapping:

| Criterion | Real gate evidence |
| --- | --- |
| 1 scope | 1-layer tiny Llama, single LoRA tensor, no full-model/WAN/plugin |
| 2 thin trainer | HF Transformers + PEFT thin adapter; local JSONL; update-only payload |
| 3 lifecycle | real Go coordinator create/update/complete/publish, restart |
| 4 integrity | coordinator digests/shapes/duplicates/unknown/non-finite; real harness checks |
| 5 aggregation | real FedAvg/median/MultiKrum where run; 2D harness covers all strategies/negatives |
| 6 publication/engine | artifact A/B/digest/signature; PEFT merge -> GGUF LoRA -> llama-server inference |
| 7 determinism | real repeat + 2D determinism |
| 8 production integration | state dir restart/survive, bearer 401, HMAC signature, metrics/logging; TLS optional documented |

No throughput/latency/learning-quality claims are made from the tiny fixture;
the engine check is load/run evidence, not a benchmark. If the real gate cannot
run its prerequisites, the full Beta gate remains not accepted; the 2D slice is
not substituted for it.

## 6. Reproducible env setup (clean host)

The real gate's prerequisites are reproducible from the repo:

- `make fl-real-env` — creates `.venv-fl` and installs `requirements-fl.txt`
  (torch/transformers/peft/sentencepiece/huggingface_hub/safetensors). An
  existing `/tmp/flvenv312/bin/python` is also accepted via `FL_REAL_PYTHON`.
- `make fl-llama-build` — clones/checks out llama.cpp at the pinned commit
  `7f6ead1` and builds `build/bin/llama-server` with the
  `convert_lora_to_gguf.py` converter (`-DGGML_CUDA=OFF -DGGML_NATIVE=ON
  -DGGML_OPENMP=ON`). Set `FL_REAL_LLAMA_SRC`/`FL_LLAMA_COMMIT` to override.
- `make fl-real-env-check` — verifies the FL python deps, the llama build
  (llama-server + converter), and the checked-in fixture
  (`tests/fixtures/fl-tiny-llama/`); exits 0/1 without running the gate.

Clean-host prerequisites: `git`, `cmake`, a C++ toolchain, `nproc`, and
network/disk for the clone/build; the fixture and adapter logic are committed.
The harness accepts `--venv`/`--llama-src` (or `$FL_REAL_PYTHON`/
`$FL_REAL_LLAMA_SRC`). `make fl-beta-full` remains outside the default
CI/verify by design; the env check is the reproducible-setup gate.