# Mohawk Fabric v1.0 Control Plane

Status: implemented and tested. The `:8080` process is the production Go
control plane. The `:8000` Gateway is the client-facing edge; the
FL coordinator (`cmd/federationd`, `:8081`) remains the only federated-learning
component and is integrated, not reimplemented.

## 1. Components

```
client ──API key──▶ Gateway :8000 ──one attempt──▶ inference worker (full model)
                      │  ▲
                      │  └─ control plane :8080 (federation status/metrics proxy)
                      └─ audit/metrics/registry (in-memory + JSONL)

control plane :8080 ──bearer──▶ federationd :8081 (FL rounds/updates/publish)
```

| Process | Binary | Default | Role |
|---|---|---|---|
| Gateway | `cmd/gateway` | `127.0.0.1:8000` | Auth, routing, placement, audit, metrics, OpenAI-compatible `/v1/chat/completions` and `/v1/models`, operator registry/planning endpoints. |
| Control plane | `.` (root package) | `127.0.0.1:8080` | Node registry (strict `mohawk.node_manifest`), deterministic placement planning/validation, federation status/metrics proxy, health/version/metrics. |
| FL coordinator | `cmd/federationd` | `127.0.0.1:8081` | Mature FL coordinator: bearer auth, optional TLS, durable JSON state, HMAC artifact signing, metrics, strict update parsing, graceful shutdown. |

The control plane does not aggregate updates, own a model, or run inference.
The Gateway does not own FL state. The Rust core remains the reference for
placement-plan validation.

## 2. Gateway behavior

- **Auth.** Client API keys via `X-API-Key` or `Authorization: Bearer`
  (constant-time comparison, multiple keys, hashed IDs in audit). Operator
  endpoints additionally require `X-Admin-Key` when `GATEWAY_ADMIN_KEY` is set;
  without it the Gateway is in trusted mode and must be loopback/private-only.
  `/health`, `/ready`, `/version`, and `/metrics` are unauthenticated
  operational endpoints.
- **Routing.** One inference attempt to one selected worker. The worker is
  addressed with the bridge `mohawk.inference_job` document (closed schema):
  `schema`, `job_id`, `plan_id`, `model_digest`, `messages`, `max_tokens`,
  `stream`, `timeout_ms`, plus the optional signature fields documented in
  `bridge/bridge_contract.schema.json`. The gateway forwards only those keys.
- **Placement.** Deterministic full-model replicas from the healthy registry.
  A replica is valid only when `max_layers >= total_layers` and
  `max_model_bytes >= weight_bytes` (or unlimited capacity). Sharded planning
  is available (`/api/placement/plan?mode=sharded`, and the control plane's
  `/api/placement/plan` defaults to sharded) but is not executed: v1.0 does
  not claim sharded/multi-node execution.
- **Fail closed.** Exactly one attempt. No retry of an in-flight request.
  Worker loss before a response → `503 worker_unavailable` (or `502
  upstream_error`/`504 upstream_timeout` for the specific failure) with
  `Retry-After: 2`. A new request can use another healthy replica. `/ready`
  returns `503` when no worker is healthy.
- **Audit.** Append-only JSONL with request_id, method, path, status, duration,
  client IP, API-key ID, model, node, plan, error code, and worker outcome.
  Keys/tokens are never logged. The file is operator-managed; rotation is the
  operator's responsibility (the Gateway does not rotate it).
- **Metrics.** Prometheus text: HTTP requests/status/route/duration, inference
  attempts by worker/outcome, placement plan results, upstream errors.
- **Job history.** `GET /api/jobs` is audit-derived, completed-only, newest
  first (`limit` default 50 / cap 1000); requests that never reached a worker
  and non-chat entries are excluded; an empty ring is `200 {"jobs":[],"count":0}`.
  It follows `/api/audit` authz (API key + `X-Admin-Key` when set).
- **Round detail.** `GET /api/federation/rounds/latest` proxies the
  coordinator/control-plane status and passes through a round only when the
  coordinator provides one. v1.0 `federationd` exposes no round listing, so the
  defined answer is `200` with `"round": null` and a `reason` — never a
  fabricated round; an unreachable coordinator is `503 federation_unavailable`.

### Request lifecycle

1. Authenticate; reject with `401` before registry/worker access.
2. Enforce the body limit, parse the documented chat subset (`model`,
   `messages`, `max_tokens`, `stream`), and reject unsupported parameters with
   `400 unsupported_parameter`.
3. Resolve the model; build a deterministic plan from healthy workers; fail
   closed with a placement code if none can host the full model.
4. Send one job with the request timeout; map transport/status outcomes to
   `502/503/504` (never retry).
5. Relay JSON or stream SSE, guaranteeing a terminal `[DONE]` (synthesizing one
   if the worker omitted it). Mid-stream failures terminate the stream and are
   audited as `upstream_error`.
6. Record audit and metrics, then return.

## 3. Control plane behavior

- **Registry.** In-memory, mutex-guarded, seeded from manifests posted to
  `/api/nodes`. Manifests are strict (`DisallowUnknownFields`) and validated
  against the bridge schema: `schema`, `node_id`, RFC3339 `created_at`, and
  `capabilities` with `os`, `arch`, `cpu_cores`, `ram_bytes`,
  `max_model_bytes`, `max_layers`, optional `transports` (`ggml-rpc`/`afxd`) and
  `accelerators` (`cpu`/`cuda`/`rocm`/`vulkan`/`metal`/`npu`). Unknown fields,
  unsupported transports/kinds, and non-positive core/layer counts are rejected
  with `400`; duplicates are `409`.
- **State changes.** `POST /api/nodes/{id}/health` flips a node between
  `healthy` and `unhealthy` (internal failover drill). Placement ignores
  unhealthy nodes. `DELETE /api/nodes/{id}` removes a node. `/ready` reports
  whether any node is healthy.
- **Placement.** The Go planner mirrors the Rust core's partition rules
  (contiguous coverage, no overlaps/gaps, no empty/reversed ranges, weights
  sum to the model weight, plan_id from a canonical sorted JSON). Sharded mode
  splits layers evenly and uses deterministic best-fit assignment, dropping
  nodes that cannot host even the smallest shard and returning `capacity_
  exceeded` when no assignment exists. Replicas mode emits independent full
  models and does not run the partition validator (their layer ranges overlap
  by design). The public control-plane plan endpoint defaults to `sharded` to
  stay aligned with the bridge partition semantics.
- **Federation integration.** When `FEDERATIOND_ADDR` is set, `/api/federation/
  status` and `/api/federation/metrics` proxy the coordinator with a bearer
  token (`FL_AUTH_TOKEN`), a 3 s timeout, and `Retry-After: 2` on failure.
  Unset means `{"enabled":false,"state":"disabled"}`. The control plane does
  not implement rounds, aggregation, signing, or durability itself.
- **Metrics.** Request counts by method/route/status, node counts by state,
  placement plan results, and a `federation_up` gauge.

## 4. Safety and scope boundaries

- **Fail closed.** Invalid plans, missing capacity, unavailable coordinators,
 and unhealthy-only registries produce explicit errors (`422`/`503`), never a
  best-effort partial execution.
- **No silent retry.** The Gateway makes one attempt per request; the control
  plane makes one coordinator request per status/metrics call with a timeout.
  Operators can retry at the HTTP layer; the services do not hide retries.
- **No plugin requirement.** The optional AF_XDP plugin is not needed; the
  control plane reports it as optional/disabled by default.
- **No production WAN / full-model FL claims.** v1.0 routes to full-model
  replicas on the local/private network. It does not claim WAN routing,
  sharded execution (planning only), or full-model federated learning. FL Beta
  remains gated by `make fl-beta-full` and its own contract.
- **Optional mutual TLS.** Both listeners support mTLS via
  `control-plane/internal/tlscfg` and `security/mtls`: TLS requires a client CA,
  client certificates are mandatory, and partial configuration fails closed at
  startup. `make test-mtls-e2e` covers no-cert rejection, valid certs, the
  Gateway→control-plane https link, and the no-CA startup failure.
- **No model weights.** The services orchestrate; they do not ship or run
  weights. Integration tests use a fake/stub inference HTTP worker.
- **Licensing.** Apache-2.0 core, zero AGPL. The optional plugin remains
  separate; the control plane and Gateway contain no AGPL code.

## 5. Testing and verification

- `make test-gateway` — Gateway integration tests against a deterministic fake
  inference worker: 401 missing/wrong key, routing, OpenAI response shape,
  deterministic placement (replicas and capacity filtering), fail-closed 503
  with no in-flight retry (worker hit count stays 1), failover to a healthy
  replica for a new request, streaming `[DONE]`, audit append-only/redaction,
  metrics, admin key, federation/plugin status, no-workers/capacity, `/ready`,
  `/api/jobs` audit derivation/empty/limit/admin gating, and
  `/api/federation/rounds/latest` round passthrough/defined no-round/503.
- `go test ./...` in `control-plane` — includes the new control plane tests
  (manifest validation/duplicates/health toggles, placement parity with the Rust
  error strings, deterministic plan IDs, federation proxy/down behavior,
  metrics) and the placement suite (overlap/gap/reversed/beyond-model/empty
  parity, replica determinism, capacity).
- `make verify` — lint (`go vet`, cargo fmt/clippy), test, contract, licenses.
- `make gateway` / `make run-gateway` — build/run the Gateway; the control
  plane binary is built alongside.
- Real inference through the Gateway is demonstrated (`make gateway-e2e-real`,
  PASS) with a real GGUF model via `scripts/real_worker.py` and a thin bridge
  adapter to an OpenAI-compatible upstream. This host has no direct
  `llama-server`/`ggml-rpc` binaries and no model weights, so the direct RPC
  path is not run. `scripts/gateway_e2e.sh` documents the e2e flow and uses a
  deterministic stub worker (or an external bridge worker when explicitly
  configured); the integration tests use the fake worker. The script exits `0`
  with `SKIPPED` when no real worker is configured.

## 6. Files

```
control-plane/main.go                          control plane server (registry, placement, federation proxy, metrics)
control-plane/main_test.go                     control plane tests
control-plane/internal/placement/placement.go  Go placement planner/validator (Rust parity)
control-plane/internal/placement/placement_test.go
control-plane/internal/gateway/server.go       Gateway HTTP, routing, auth, audit, metrics, streaming
control-plane/internal/gateway/worker.go        single-attempt worker client (bridge inference job)
control-plane/internal/gateway/types.go         types/config/metrics/errors
control-plane/internal/gateway/*_test.go        fake worker + integration tests
control-plane/cmd/gateway/main.go               Gateway CLI (env config, graceful shutdown)
control-plane/cmd/federationd/main.go           FL coordinator (pre-existing, integrated via proxy)
```

## 7. Reversibility

All changes are additive/phase-aligned: new files and endpoints (the Gateway's
`/api/jobs` and `/api/federation/rounds/latest`), no changes to the bridge
schema/manifests, FL acceptance scripts, plugin code, control-plane behavior,
packaging, or security files. The GUI client/tests/README were updated to use
the new routes, and docs/API.md documents them; the control plane itself keeps
the existing `:8080` process and endpoint contract. Reverting removes the new
Gateway routes/tests without touching the FL pipeline.