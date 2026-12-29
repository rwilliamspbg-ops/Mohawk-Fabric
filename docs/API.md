# Mohawk Fabric v1.0 API — Control Plane and Gateway

This document is the contract for the v1.0 control plane (`:8080`) and Gateway
(`:8000`). Both are production-shaped Go services; neither is a stub. The
Gateway is the only client-facing surface and the only place API keys are
checked. The control plane is internal: bind it to loopback or a private
network and put the Gateway in front.

Release: v1.0.2 · API/bridge contract: `1.0.0` · Gateway: Apache-2.0, zero AGPL.

## 1. Processes and ports

| Process | Default listen | Purpose | Notes |
|---|---|---|---|
| Gateway (`cmd/gateway`) | `127.0.0.1:8000` | API-key auth, routing, placement, audit, metrics, OpenAI-compatible `/v1/chat/completions` | Public edge. Requires at least one API key for `/v1/*`. |
| Control plane (`.`, `cmd` root) | `127.0.0.1:8080` | Node registry, placement planning/validation, federation status proxy, metrics | Internal. No auth by design; keep it off untrusted networks. |
| FL coordinator (`cmd/federationd`) | `127.0.0.1:8081` | Federated-learning rounds, updates, publishing, metrics, artifact signing | Used only when `FEDERATIOND_ADDR` is set. The control plane proxies its status/metrics; it does not reimplement FL. |

Ports are overridable with `GATEWAY_ADDR`, `CONTROL_PLANE_ADDR`, and
`FL_ADDR`/`FEDERATIOND_ADDR` (see §9). All defaults bind to loopback.

The Gateway talks to the control plane with `GATEWAY_CONTROL_PLANE_URL` and to
the FL coordinator directly with `GATEWAY_FEDERATION_URL` when the control
plane URL is unset. The control plane talks to the FL coordinator with
`FEDERATIOND_ADDR` and authenticates with `FL_AUTH_TOKEN` (bearer).

## 2. Authentication

### Gateway client API keys

Send one of:

```
X-API-Key: <api-key>
Authorization: Bearer <api-key>
```

- Keys are configured with `GATEWAY_API_KEYS` (comma-separated; multiple keys
  are supported). Comparison is constant-time.
- Missing or wrong key → `401` with
  `{"error":{"message":"...","type":"authentication_error","code":"invalid_api_key"}}`.
- `/v1/chat/completions` and `/v1/models` require a client key.
- `/api/federation/status`, `/api/federation/metrics`,
  `/api/federation/rounds/latest`, and `/api/plugin/status` require a client key
  but not the admin key.
- `/health`, `/ready`, `/version`, and `/metrics` are intentionally unauthenticated
  (liveness/readiness and Prometheus scraping). Do not expose `:8000` to the
  public internet without a reverse proxy or firewall; put `/metrics` behind a
  scrape-only path if your security model requires it.

### Operator/admin key

Operator endpoints (`/api/nodes`, `/api/models`, `/api/jobs`, `/api/audit`,
`/api/placement/*`) require both a client API key and `X-Admin-Key: <admin-key>`.
The admin key is `GATEWAY_ADMIN_KEY`. When it is unset the Gateway runs in
trusted mode: operator endpoints are accessible with a client key, which is
only appropriate when the Gateway is bound to loopback or a trusted private
network. Set `GATEWAY_ADMIN_KEY` for any non-loopback deployment.

Missing/invalid admin key → `401` `admin_unauthorized`.

### Control plane

The control plane has no authentication layer of its own; it is an internal
service. `federationd` does use a bearer token (`FL_AUTH_TOKEN`) for its
round/update endpoints, and the control plane forwards it when
`FEDERATIOND_ADDR` is set.

## 3. Gateway endpoints

### `GET /health` (no auth)

Liveness. Does not probe workers, so it stays `200` when all workers are down
(use `/ready` for readiness).

```json
{"status":"ok","service":"mohawk-gateway","version":"1.0.2","time":"2026-12-28T00:00:00Z"}
```

### `GET /ready` (no auth)

Readiness: probes every registered worker and returns `200` only when at least
one is healthy, `503` with `{"status":"unready","reason":"no healthy workers",
"healthy_nodes":0,"total_nodes":N}` otherwise.

### `GET /version` (no auth)

```json
{"name":"Mohawk Fabric Gateway","version":"1.0.2","contract_version":"1.0.0",
 "default_transport":"ggml-rpc","plugin":"optional","federation":"configured"}
```

`federation` is `configured` when either `GATEWAY_CONTROL_PLANE_URL` or
`GATEWAY_FEDERATION_URL` is set, otherwise `disabled`.

### `GET /metrics` (no auth)

Prometheus text exposition (`text/plain; version=0.0.4`). Metrics are listed
in §8.

### `GET /v1/models` (API key)

OpenAI-compatible model list (metadata only; the Gateway does not serve weights).

```json
{"object":"list","data":[
  {"id":"m1","object":"model","created":1767000000,"owned_by":"mohawk"}
]}
```

### `POST /v1/chat/completions` (API key)

Request (documented v1.0 subset: `model`, `messages`, `max_tokens`, `stream`;
any other key returns `400 unsupported_parameter`):

```json
{
  "model": "m1",
  "messages": [{"role":"user","content":"Hello"}],
  "max_tokens": 64,
  "stream": false
}
```

Non-stream response:

```json
{
  "id":"chatcmpl-<request-id>",
  "object":"chat.completion",
  "created":1767000000,
  "model":"m1",
  "choices":[{"index":0,"message":{"role":"assistant","content":"Hello back"},"finish_reason":"stop"}],
  "usage":{"prompt_tokens":3,"completion_tokens":2,"total_tokens":5}
}
```

`usage` is whatever the worker reports; when the worker omits it the Gateway
returns `{"prompt_tokens":0,"completion_tokens":0,"total_tokens":0}`.

Streaming response (`"stream": true`) is `text/event-stream`. Each event is an
OpenAI-style chunk; the Gateway guarantees a terminal `data: [DONE]`:

```
data: {"id":"chatcmpl-<request-id>","object":"chat.completion.chunk","created":1767000000,"model":"m1","choices":[{"index":0,"delta":{"role":"assistant"},"finish_reason":null}]}

data: {"id":"chatcmpl-<request-id>","object":"chat.completion.chunk","created":1767000000,"model":"m1","choices":[{"index":0,"delta":{"content":"Hello"},"finish_reason":null}]}

data: [DONE]
```

If the worker streams JSON instead of SSE, the Gateway re-emits it as SSE and
still terminates with `[DONE]`. Once headers are sent, a mid-stream worker
failure cannot become a JSON error: the stream terminates, the audit entry
records `upstream_error`, and the Gateway does **not** retry that in-flight
request.

### `GET /api/federation/status` (API key)

Proxies the control plane, which proxies `federationd`. Without a configured
coordinator it returns `200 {"enabled":false,"state":"disabled","reason":...}`.
With a coordinator but an unreachable one it returns `503` with an OpenAI error
and `Retry-After: 2`:

```json
{"error":{"message":"federation coordinator is unavailable: ...","type":"api_error","code":"federation_unavailable"}}
```

### `GET /api/federation/metrics` (API key)

Proxies federation metrics; `503 federation_unavailable` when the coordinator
is down.

### `GET /api/federation/rounds/latest` (API key)

Returns the latest FL round without the Gateway owning FL state: it proxies the
coordinator/control-plane status and passes through a round only when the
coordinator provides one. v1.0 `federationd` exposes no round-listing endpoint
(`GET /v1/federation/status` returns `{"status":"ok"}`), so the normal answer is
a defined no-data response with `round: null` and a `reason` — never a fabricated
round:

```json
{"enabled":true,"state":"available","coordinator":"http://127.0.0.1:8081",
 "healthy":true,"round":null,
 "reason":"the v1.0 coordinator exposes no round listing (GET /v1/federation/status returns status only); no round detail is available, and none is fabricated",
 "source":"coordinator /v1/federation/status (proxied)"}
```

When the coordinator does include a round (under `round`, `current_round`,
`latest_round`, `coordinator_status.round`/`rounds`, or a top-level `rounds`
array), it is passed through unchanged and `reason` is empty. With no coordinator
configured the response is `200 {"enabled":false,"state":"disabled","round":null,
"reason":"no federation endpoint configured; set GATEWAY_CONTROL_PLANE_URL or
GATEWAY_FEDERATION_URL"}`. An unreachable coordinator is `503
federation_unavailable` with `Retry-After: 2`, not an empty round.

### `GET /api/plugin/status` (API key)

```json
{"configured":false,"transport":"ggml-rpc","required":false,
 "note":"the optional AF_XDP plugin is not required; the core runs without it"}
```

The plugin is never required.

### Operator endpoints (API key + `X-Admin-Key`)

#### `POST /api/nodes` → `201`

Register a Gateway inference worker (full-model replica):

```json
{
  "schema": "mohawk.node_manifest",
  "node_id": "w1",
  "created_at": "2026-12-28T00:00:00Z",
  "url": "http://127.0.0.1:18081",
  "capabilities": {
    "os": "linux",
    "arch": "amd64",
    "cpu_cores": 4,
    "ram_bytes": 8000000000,
    "transports": ["ggml-rpc"],
    "max_model_bytes": 1000000,
    "max_layers": 8
  }
}
```

`url` is the Gateway-only extension (the bridge manifest does not carry a
worker address); `capabilities.transports[0]` must be `ggml-rpc` for the
Gateway's HTTP worker contract. `GATEWAY_NODES_FILE` accepts the same objects
in a JSON array.

Response is the registered node, including `healthy` and `last_checked`.
Duplicate `node_id` → `409 duplicate_node`. Invalid transport/layers/bytes →
`400 invalid_request`.

#### `GET /api/nodes` → `200`

```json
{"nodes":[{"node_id":"w1","url":"http://127.0.0.1:18081","transport":"ggml-rpc",
 "max_layers":8,"max_model_bytes":100000,"cpu_cores":4,"ram_bytes":8000000000,
 "healthy":true,"last_checked":"2026-12-28T00:00:00Z"}],"count":1}
```

#### `GET /api/nodes/{id}` / `DELETE /api/nodes/{id}`

`200` / `204`; unknown id → `404 not_found`.

Workers are health-probed periodically (default every 5 s) and on `/ready`; an
unhealthy worker is not selected. There is no manual health-toggle endpoint on
the Gateway; remove the node or restart it with a healthy worker.

#### `POST /api/models` → `201`

```json
{"model_id":"m1","model_digest":"sha256:<64 hex>","total_layers":8,"weight_bytes":100000}
```

`GET /api/models` returns `{"models":[...],"count":N}`; `GET`/`DELETE
/api/models/{id}` return `200`/`204`. A model is served only by a worker whose
`max_layers` and `max_model_bytes` can host the full model; there is no sharded
execution in v1.0.

#### `GET /api/audit?limit=<n>` → `200`

Append-only JSONL audit log (`GATEWAY_AUDIT_LOG`, default
`control-plane/tmp/gateway-audit.jsonl`) plus the in-memory tail. `limit`
defaults to 50 and is capped at 1000.

Each entry:

```json
{"timestamp":"2026-12-28T00:00:00Z","request_id":"...","method":"POST",
 "path":"/v1/chat/completions","status":200,"duration_ms":12,
 "client_ip":"127.0.0.1:54321","api_key_id":"sha256:...","model":"m1",
 "node_id":"w1","plan_id":"sha256:...","error_code":"","worker_outcome":"success"}
```

Keys are never logged; `api_key_id` is a salted hash of the key. The file is
append-only and must have restrictive permissions (`0600` recommended).

#### `GET /api/jobs?limit=<n>` → `200` (API key + `X-Admin-Key` when set)

Recent completed inference attempts, newest first, derived from the append-only
audit ring. v1.0 has **no job queue**: each chat completion runs to completion in
a single attempt, so this endpoint reports completed attempts only. It never
returns an in-flight/queued job list and never measures throughput.

```json
{"jobs":[{"job_id":"92aba92f6ac6f38bad594444cfb929cd","model_id":"m1",
  "node_id":"w1","status":"completed","created_at":"2026-12-28T00:00:00Z",
  "started_at":null,"duration_ms":12,"tokens_per_second":null,"error":"",
  "http_status":200,"worker_outcome":"success"}],
 "count":1,"source":"audit","completed_only":true,"limit":50,
 "note":"v1.0 Gateway has no job queue: each request runs to completion in one attempt, so this returns recent completed inference attempts from the audit ring. There is no in-flight or queued job list, and tokens_per_second is not measured."}
```

`status` is `completed` or `failed` (`failed` when the HTTP status is `>= 400`
or `worker_outcome` is not `success`). Requests that never reached a worker
(e.g. an unknown model → `404 model_not_found`) are excluded, as are non-chat
entries (`GET /api/audit`, `/api/nodes`, …). An empty ring is `200` with
`"jobs":[]`, `"count":0` — not `404`. `limit` defaults to 50 and is capped at
1000, like `/api/audit`; invalid values are `400 invalid_request`.

Auth: same as `/api/audit` — API key, plus `X-Admin-Key` when
`GATEWAY_ADMIN_KEY` is set. In strict mode an API-key-only request is `401
admin_unauthorized`; the dashboard shows that note rather than a job list.

#### `POST /api/placement/plan` (admin)

Deterministic placement planning. `model_id` resolves the model's digest,
layer count, and weight; otherwise supply `model_digest`, `total_layers`, and
`weight_bytes`. `mode` is `replicas` (default, executable) or `sharded`
(planning-only). `nodes` optionally overrides the registry.

```json
{"model_id":"m1","mode":"replicas"}
```

```json
{"plan":{"plan_id":"sha256:...","created_at":"2026-12-28T00:00:00Z",
  "model_digest":"sha256:...","total_layers":8,
  "nodes":[{"node_id":"w1","layer_start":0,"layer_end":8,"weight_bytes":100000,
            "transport":"ggml-rpc"}]},
 "executable":true,"mode":"replicas","plan_id":"sha256:..."}
```

With two capable replicas the plan lists both full-model shards; the plan_id is
independent of candidate order and of `created_at`. If no node can host the
model, the response is `422` with a placement code (`no_eligible_nodes`,
`capacity_exceeded`, or `invalid_plan`).

#### `POST /api/placement/validate` (admin)

Validates a bridge `mohawk.placement_plan` document (the same schema the Rust
core validates). Returns `200 {"valid":true,"errors":[]}` or
`422 {"valid":false,"errors":["layer 2 is covered more than once",...]}`.
The error strings are parity-tested with the Rust validator.

## 4. Control plane endpoints (`:8080`, internal, no auth)

| Method | Path | Description |
|---|---|---|
| `GET` | `/health` | `200 {"status":"ok","service":"mohawk-fabric-control-plane","version":"1.0.2","time":...}` |
| `GET` | `/ready` | `200` when at least one registered node is healthy; `503` otherwise |
| `GET` | `/version` | name/version/contract/plugin/federation state |
| `GET` | `/metrics` | Prometheus text |
| `GET` | `/api/plugin/status` | plugin configured? (default false, required false, transport `ggml-rpc`) |
| `GET` | `/api/federation/status` | disabled, or proxies `federationd` `GET /v1/federation/status`; `503 federation_unavailable` when configured but down |
| `GET` | `/api/federation/metrics` | disabled, or proxies federation metrics; `503` when down |
| `GET` | `/api/nodes` | list registered manifests (state healthy/unhealthy) |
| `POST` | `/api/nodes` | register a strict `mohawk.node_manifest`; `201`, `409` duplicate, `400` invalid/unknown fields |
| `GET` | `/api/nodes/{id}` | one node |
| `DELETE` | `/api/nodes/{id}` | `204` / `404` |
| `POST` | `/api/nodes/{id}/health` | body `{"state":"healthy\|unhealthy","reason":...}`; flips registry state |
| `POST` | `/api/placement/plan` | deterministic plan from the registry or explicit nodes; default `sharded` (bridge partition semantics) |
| `POST` | `/api/placement/validate` | validate a bridge plan; parity with the Rust core |
| `GET` | `/metrics` | counters/gauges for requests, nodes, placements, federation |

Example: register a node

```bash
curl -sS -X POST http://127.0.0.1:8080/api/nodes \
  -H 'Content-Type: application/json' \
  -d '{
    "schema":"mohawk.node_manifest",
    "node_id":"node-01",
    "created_at":"2026-12-28T00:00:00Z",
    "capabilities":{
      "os":"linux","arch":"amd64","cpu_cores":8,"ram_bytes":17179869184,
      "transports":["ggml-rpc"],"max_model_bytes":20000000000,"max_layers":40
    }}'
```

`created_at` must be RFC3339, `capabilities` must contain exactly the bridge
fields (`os`, `arch`, `cpu_cores`, `ram_bytes`, `max_model_bytes`,
`max_layers`, optional `transports`/`accelerators`), transports are limited to
`ggml-rpc`/`afxd`, accelerator kinds to `cpu`/`cuda`/`rocm`/`vulkan`/`metal`/
`npu`, and unknown fields are rejected (`400`).

`/api/nodes/{id}/health` is an internal control-plane operation for failover
drills; it does not probe the worker.

## 5. Error codes

All Gateway errors use the OpenAI envelope
`{"error":{"message","type","code","param"?}}`. Control plane errors use
`{"error":"<code>","message":"..."}`.

| HTTP | Gateway `code` | Meaning / behavior |
|---|---|---|
| 401 | `invalid_api_key` | Missing or wrong `X-API-Key`/`Authorization: Bearer`; no request is routed. |
| 401 | `admin_unauthorized` | Missing/incorrect `X-Admin-Key` on an operator endpoint. |
| 400 | `invalid_json` | Body is not valid JSON. |
| 400 | `unsupported_parameter` | A chat parameter outside the v1.0 subset (`model`, `messages`, `max_tokens`, `stream`). |
| 400 | `invalid_request` | Missing/invalid `model` or `messages`; invalid placement/limit input; body too large (`413` is not used — oversized bodies are rejected as `400` before parsing). |
| 404 | `model_not_found` | Model is not registered; register it with `POST /api/models`. |
| 404 | `not_found` | Unknown route/node/model. |
| 405 | `method_not_allowed` | Wrong method; `Allow` header is set. |
| 409 | `duplicate_node` / `duplicate_model` | Already registered. |
| 422 | `no_eligible_nodes`, `capacity_exceeded`, `invalid_plan`, `model_not_placeable` | Placement cannot satisfy the request; fail closed, no partial execution. |
| 502 | `upstream_error` | Worker returned an invalid/errored response after a single attempt. |
| 503 | `worker_unavailable` | No healthy worker, or the single worker attempt failed before any response; fail closed. |
| 503 | `model_not_placeable` | No registered worker can host the full model. |
| 503 | `federation_unavailable` | Control plane/FL coordinator unreachable (status/metrics proxies). |
| 504 | `upstream_timeout` | Worker exceeded the gateway request timeout. |

`502`/`503`/`504` responses include `Retry-After: 2`. These statuses mean "try
again with a new request"; the Gateway never silently re-issues an in-flight
inference call.

## 6. Failover and fail-closed behavior

- **One attempt per request.** The Gateway sends the inference job to exactly
  one selected worker. It does not retry the same request when that worker
  fails, times out, or disconnects mid-flight. This avoids duplicate inference
  and partial side effects.
- **Selection.** For each request the Gateway builds a deterministic full-model
  replica plan from healthy workers and picks the first (lowest `node_id` among
  equivalent placements). The plan is stable for a fixed registry and model.
- **New request after a failure.** A subsequent request re-probes/uses the
  registry and selects another healthy replica. This is a new request, not a
  retry of the failed one; the failed request returns a clear `503` (or `502`/
  `504` for the specific failure).
- **No silent sharding.** v1.0 executes full-model replicas only. If the
  registry cannot host the full model, the Gateway returns `503
  model_not_placeable` (or a placement code from `/api/placement/plan`) instead
  of splitting layers across workers.
- **Readiness.** `/ready` returns `503` when no worker is healthy, so upstream
  load balancers stop sending traffic. `/health` stays `200` for diagnostics.
- **Streaming.** Once SSE headers are sent, an upstream failure ends the stream
  (no retry, no fabricated completion) and is recorded in the audit log as
  `upstream_error`. The client receives a truncated stream; a new request may
  use another replica.
- **Control plane.** The control plane returns `503 federation_unavailable` with
  `Retry-After: 2` when a configured coordinator is unreachable; it does not
  fall back to local/offline FL aggregation.

## 7. Placement semantics

- Execution: **full-model replicas**. A worker must have `max_layers >=
  total_layers` and `max_model_bytes >= weight_bytes` (or unlimited/zero for
  unknown capacity, which the control plane treats conservatively). The plan
  lists each replica as a shard covering `[0,total_layers)` with the full
  weight.
- Planning-only: `sharded` mode produces contiguous, non-overlapping partitions
  that satisfy the bridge plan validator. The Gateway does not execute them; a
  `sharded` plan has `"executable": false` in `/api/placement/plan`.
- Determinism: plan_id is SHA-256 over a canonical JSON of
  `{model_digest,total_layers,nodes[chapter:node_id,layer_start,layer_end,weight_bytes,transport]}`
  sorted by `node_id`; `created_at` is excluded. Candidate order does not
  change the plan_id or the node set.
- Capacity is explicit: a node that cannot fit the smallest shard is excluded;
  if no valid assignment exists the request fails with a placement code rather
  than producing an overlapping/invalid plan.
- The Rust core (`crates/mohawk-fabric-core/src/plan.rs`) remains the
  reference validator; Go mirrors its error strings and is parity-tested.

## 8. Metrics

Gateway (`/metrics`, Prometheus text):

- `mohawk_gateway_http_requests_total{method,route,status}`
- `mohawk_gateway_request_duration_seconds{method,route}` (histogram: `_bucket`,
  `_sum`, `_count`)
- `mohawk_gateway_inference_attempts_total{worker_id,outcome}` (`outcome` is
  `success`, `worker_unavailable`, `upstream_error`, `upstream_timeout`, or
  `stream_error`)
- `mohawk_gateway_placement_plans_total{result}` (`ok`/`error`)
- `mohawk_gateway_upstream_errors_total{code}`

Control plane (`:8080/metrics`):

- `mohawk_control_plane_http_requests_total{method,route,status}`
- `mohawk_control_plane_nodes{state}`
- `mohawk_control_plane_placement_plans_total{result}`
- `mohawk_control_plane_federation_up` (`1`/`0`)

## 9. Configuration

Gateway (environment):

| Variable | Default | Meaning |
|---|---|---|
| `GATEWAY_ADDR` | `127.0.0.1:8000` | listen address |
| `GATEWAY_TLS_CERT`, `GATEWAY_TLS_KEY`, `GATEWAY_CLIENT_CA`, `GATEWAY_MTLS` | (unset = plain HTTP) | mutual TLS: any TLS config requires a client CA and client certificates; malformed/partial TLS is a startup error (fail-closed) |
| `GATEWAY_API_KEYS` | (none) | comma-separated client keys; `/v1/*` requires at least one |
| `GATEWAY_ADMIN_KEY` | (none) | operator key; unset = trusted mode (loopback only) |
| `GATEWAY_NODES_FILE` | (none) | JSON array of `mohawk.node_manifest` objects (plus the Gateway-only `url`) to load at startup |
| `GATEWAY_MODELS_FILE` | (none) | JSON array of model objects to load at startup |
| `GATEWAY_AUDIT_LOG` | `control-plane/tmp/gateway-audit.jsonl` | append-only JSONL audit path |
| `GATEWAY_CONTROL_PLANE_URL` | (none) | control plane base URL for federation status/metrics |
| `GATEWAY_FEDERATION_URL` | (none) | direct federationd base URL (alternative) |
| `GATEWAY_FEDERATION_TOKEN` | (none) | bearer token for federationd |
| `GATEWAY_WORKER_TOKEN` | (none) | bearer token sent to workers (if your worker requires one) |
| `GATEWAY_REQUEST_TIMEOUT_MS` | `30000` | per-attempt inference timeout |
| `GATEWAY_MAX_BODY_BYTES` | `1048576` | request body limit |
| `GATEWAY_MAX_TOKENS` | `256` | default when `max_tokens` is omitted |
| `GATEWAY_HEALTH_INTERVAL_MS` | `5000` | worker probe interval |
| `GATEWAY_CONTROL_PLANE_CLIENT_CA`, `GATEWAY_CONTROL_PLANE_CLIENT_CERT`, `GATEWAY_CONTROL_PLANE_CLIENT_KEY` | (none) | mTLS client material for an https `GATEWAY_CONTROL_PLANE_URL`; all three are required (fail-closed) |
| `GATEWAY_SHUTDOWN_GRACE_MS` | `10000` | graceful shutdown timeout |

Control plane:

| Variable | Default | Meaning |
|---|---|---|
| `CONTROL_PLANE_ADDR` | `127.0.0.1:8080` | listen address |
| `CONTROL_PLANE_TLS_CERT`, `CONTROL_PLANE_TLS_KEY`, `CONTROL_PLANE_CLIENT_CA`, `CONTROL_PLANE_MTLS` | (unset = plain HTTP) | mutual TLS: any TLS config requires a client CA and client certificates; malformed/partial TLS is a startup error (fail-closed) |
| `FEDERATIOND_ADDR` | (empty) | FL coordinator URL; empty disables federation status |
| `FL_AUTH_TOKEN` | (empty) | bearer token forwarded to federationd |
| `PLUGIN_ENABLED` | `false` | plugin status flag only (the plugin is optional) |
| `PLUGIN_TRANSPORT` | `ggml-rpc` | reported transport |

`federationd` uses `FL_ADDR` (default `127.0.0.1:8081`), `FL_AUTH_TOKEN`, and
optional `FL_TLS_CERT`/`FL_TLS_KEY`.

## 10. Tests, e2e, and what is not claimed

- `make test-gateway` runs the Gateway integration suite against a
  deterministic fake inference HTTP worker (`internal/gateway/fake_worker_test.go`):
  missing/wrong key → 401, routing and OpenAI response shape, deterministic
  placement (including replica filtering by capacity), fail-closed `503` with no
  retry of an in-flight request (worker hit count stays 1), failover to a
  healthy replica for a new request, streaming `[DONE]`, audit entries without
  secrets, metrics, admin-key behavior, federation/plugin status, and
  no-workers/capacity paths. `make test-gateway` also runs the placement unit
  suite (Rust parity messages, plan_id determinism, sharded/replica packing).
- `make gateway` builds both binaries into `control-plane/tmp/`; `make run-gateway`
  runs the Gateway in the foreground.
- Real inference: `make gateway-e2e-real` PASSes through the real Gateway with a
  real GGUF model (qwen2.5-coder:3b) via `scripts/real_worker.py`, a thin bridge
  adapter to an OpenAI-compatible upstream; non-stream and SSE `[DONE]` return
  the model answer, usage is present, and worker loss is fail-closed 502/503 +
  `Retry-After: 2` with no in-flight retry. The direct `llama-server`/`ggml-rpc`
  path is not run on this host (no binaries/weights). `scripts/gateway_e2e.sh`
  also documents the stub-worker plumbing flow: it builds the binaries, starts
  the control plane and Gateway, and uses a deterministic stub worker over HTTP
  (clearly labeled a stub, not a real model) for auth, routing, OpenAI shape,
  streaming, audit, metrics, and fail-closed behavior. If
  `GATEWAY_E2E_WORKER_URL` is set to a worker implementing the bridge
  `/v1/inference` contract (e.g. the ghost-link agent), the script exits `0`
  with `SKIPPED`; plain `llama-server` is not a drop-in because it does not
  expose `/v1/inference`. The integration tests remain the authoritative
  pass/fail signal.
- Not claimed in v1.0: production WAN, sharded/multi-node execution, full-model
  federated learning, plugin requirement, or any real inference result from the
  fake worker/stub. Real GGUF inference through the Gateway is claimed only for
  `make gateway-e2e-real` (non-production loopback), not for production WAN.

## 11. Request lifecycle (Gateway)

1. Authenticate the API key (and admin key for operator routes); reject with
   `401` before touching the registry or the worker.
2. Read and validate the bounded body; parse the documented chat subset.
3. Resolve the model and build a deterministic replica plan from healthy
   workers; fail closed with `503` if none can host the full model.
4. Send one inference job to the selected worker with the bridge
   `mohawk.inference_job` document (closed field set), with the request timeout.
5. Relay the completion (JSON buffered and re-emitted) or stream SSE chunks and
   guarantee `[DONE]`.
6. Record an audit entry (no secrets), update metrics, and return. Any worker
   failure maps to `502/503/504` and is never retried.