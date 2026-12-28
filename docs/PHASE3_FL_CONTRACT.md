# Phase 3 FL Beta contract (Beta harness slice)

Status: draft for implementation. This is the internal federation API for the
FL Beta acceptance slice. It is **not** the published `mohawk.federated_round`
wire contract yet; the published-contract extension, production runtime, and
engine adapter loader are tracked as gate blockers (see
`docs/PHASE3_FL_BETA.md`).

## Scope

- Tiny reference model, 3 Beta clients by default, optional 5-client
  MultiKrum robustness check.
- LoRA-style adapter: fixed basis `A`, trainable `B`; update vector is `B`.
- Data stays on clients. The coordinator receives only `client_id`, `vector`,
  and `digest`; it never receives local data.
- No full-model training, pre-training, WAN, or plugin dependency.

## Coordinator

Command: `go run ./control-plane/cmd/federationd` or
`go build -o <tmp>/federationd ./control-plane/cmd/federationd`.

Environment:

- `FL_ADDR` listen address (default `127.0.0.1:8081`). The harness chooses a
  free port and sets this.
- On startup, print one line `listening on <addr>` to stdout and serve HTTP.

Endpoints:

- `GET /v1/federation/status` -> `{"status":"ok"}`.
- `POST /v1/federation/rounds`
- `POST /v1/federation/rounds/{round_id}/updates`
- `POST /v1/federation/rounds/{round_id}/complete`
- `POST /v1/federation/rounds/{round_id}/publish`
- `GET /v1/federation/rounds/{round_id}`

JSON bodies; errors are `{"error": "<code>", "message": "..."}` with HTTP
400/404/409/422 as appropriate. Unknown round -> 404. Duplicate round id ->
409. Invalid body/strategy/parameters -> 400. Fatal update problem -> round
`failed` and 409/422.

### Start round

Request:

```json
{
  "round_id": "fl-001",
  "participants": ["c1", "c2", "c3"],
  "strategy": "fedavg",
  "base_model": "tiny-lora-v0",
  "dimension": 2,
  "f": 0,
  "m": 0,
  "adapter_shape": {"a": [2, 2], "b": [1, 2]}
}
```

- `participants`: non-empty unique strings; 2-5 clients for the Beta harness
  (3 is the normal Beta size; 5 is the optional MultiKrum robustness size).
- `strategy`: one of `fedavg`, `median`, `trimmed_mean`, `multikrum`.
- `dimension`: positive integer; every update must have this length.
- `f`: non-negative Byzantine count; default 0.
- `m`: selected count for MultiKrum; 0 means default `n-f-2`.
- `adapter_shape`: optional `{"a": [rows, cols], "b": [rows, cols]}` stored
  in the published artifact; the coordinator does not interpret it.
- `base_model`: non-empty string.

Success 201:

```json
{
  "schema": "mohawk.federated_round",
  "round_id": "fl-001",
  "created_at": "2026-12-28T00:00:00Z",
  "strategy": "fedavg",
  "status": "planned",
  "participants": [{"client_id": "c1"}, {"client_id": "c2"}, {"client_id": "c3"}],
  "dimension": 2,
  "f": 0,
  "m": 0,
  "base_model": "tiny-lora-v0",
  "adapter_shape": {"a": [2, 2], "b": [1, 2]}
}
```

The `participants` array may include only `client_id` for this internal API;
the published contract's `update_digest`/`bytes` are added when the wire
contract is extended.

### Submit update

Request:

```json
{"client_id": "c1", "vector": [0.1, -0.2], "digest": "sha256:..."}
```

- `digest` is `sha256:` plus hex SHA-256 over the little-endian float64 bytes
  of `vector` (8 bytes per element, same order). The client computes this
  deterministically; the coordinator recomputes it.
- `vector` must be finite, length `dimension`, and unique per client. A
  duplicate `client_id` -> 409 and the rejected update is ignored; the round
  remains `running` and can complete with the valid participants. An unknown
  participant -> 409 and is ignored; the round remains `planned`/`running`.
  Non-finite values, dimension mismatches, and digest mismatches are fatal:
  they return 422/409 and mark the round `failed`. First accepted update moves
  status `planned` -> `running`.

Success 202:

```json
{"round_id": "fl-001", "status": "running", "accepted": 1, "expected": 3}
```

### Complete

Requires every participant to have exactly one accepted update. Otherwise 409
and status `failed` (missing/duplicate/unknown semantics per above).

Computes the aggregate with the round strategy:

- `fedavg`: arithmetic mean of all updates.
- `median`: coordinate-wise median (average the two middle values for even n).
- `trimmed_mean`: drop `f` lowest and `f` highest values per coordinate, mean
  the rest; require `n >= 2f+1`.
- `multikrum`: require `n > 2f+2`; use `m` (default `n-f-2`); return the
  MultiKrum-selected indices and their mean.

Success 200:

```json
{
  "round_id": "fl-001",
  "status": "aggregated",
  "strategy": "fedavg",
  "accepted": 3,
  "selected": [0, 1, 2],
  "aggregate": [0.1, -0.2],
  "digest": "sha256:..."
}
```

The aggregate is finite; otherwise round `failed` and 422. `selected` are
indices into the round's participant order for MultiKrum; for the other
strategies it is all indices (trimmed_mean can report retained indices).

### Publish

Requires status `aggregated`; otherwise 409. Builds and returns the artifact:

```json
{
  "schema": "mohawk.federated_adapter.beta",
  "round_id": "fl-001",
  "strategy": "fedavg",
  "base_model": "tiny-lora-v0",
  "dimension": 2,
  "adapter_shape": {"a": [2, 2], "b": [1, 2]},
  "selected": [0, 1, 2],
  "vector": [0.1, -0.2],
  "digest": "sha256:...",
  "created_at": "2026-12-28T00:00:00Z"
}
```

`digest` is the same little-endian float64 digest of `vector`. Status becomes
`published`. Publishing twice -> 409. The artifact is in memory only; no
persistence/signature/transport yet.

### GET round

Returns the internal round state: id, status, strategy, participants, accepted
count, selected indices, aggregate/artifact when available, and error message
when failed. Vectors may be included only after aggregation/publication; the
harness uses the publish response for the artifact.

## Reference trainer / engine (Python, stdlib only)

Tiny model: input `x` length 2, output scalar.

- Fixed base weights `W = [0.7, -0.4]`.
- Fixed basis `A` shape `(2, 2)`:
  `[[1.0, 0.3], [0.2, 0.9]]`.
- Trainable adapter `B` shape `(1, 2)`, initialized to zeros.
- Prediction: `W·x + B·A·x`.
- Target: `W·x + B_true·A·x` with `B_true = [1.5, -0.8]`, plus a tiny fixed
  deterministic noise per sample (or no noise; acceptance chooses a threshold).
- Each client trains `B` locally on its own fixed data with SGD
  (e.g., 500 steps, lr 0.1, deterministic order). The update vector is the
  flattened `B` (2 floats). Data never leaves the client.
- The published aggregate `B` is applied by a reference engine using the same
  `W`/`A`; it is not the Rust Ghostlink engine yet. Acceptance compares
  held-out MSE against base (`B=0`) and requires improvement.
- Digest: `sha256:` over little-endian float64 bytes of the update vector.

The trainer is a **reference runtime** for orchestration acceptance. The
production thin trainer over an existing fine-tuning runtime and the Rust
engine loader remain gate blockers.

## Acceptance scenarios

1. **3-client normal `fedavg`**: start, 3 valid updates, complete/publish;
   aggregate equals the mean within 1e-12; reference-engine held-out MSE is
   lower than base; artifact digest matches; status `published`.
2. **3-client Byzantine `median`**: two good clients, one extreme outlier with
   a valid digest; complete/publish; median aggregate equals the coordinate
   median; the outlier is not selected as a majority; MSE remains lower than
   base; status `published`.
3. **5-client `multikrum` f=1**: four good, one outlier; complete/publish;
   selected count 2 (default `m=n-f-2`), aggregate close to the good mean;
   MSE lower than base; status `published`. (Optional robustness extra outside
   the 2-3 client Beta recommendation.)
4. **Negative cases**: bad digest, non-finite value, dimension mismatch,
   duplicate client, unknown participant, missing update at complete, publish
   before complete, publish twice, invalid strategy/parameters. Each fails
   closed with the documented status; no artifact is published for a failed
   round.
5. **Determinism**: repeat scenario 1 with fresh clients/server; aggregate,
   selected, and artifact digest must match (ignore `created_at`).
6. **Data locality**: trainer payloads contain only `client_id`, `vector`,
   `digest`; no local data keys; the coordinator API has no data field; the
   published artifact contains no data.

The harness exits 0 only when all scenarios pass; it prints the observed
statuses, selected indices, aggregate digest, and MSE values. It is a regression
gate, not a benchmark.