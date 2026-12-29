# Architecture

```
GUI / CLI / OpenAI clients
        │ HTTPS (mTLS later)
        ▼
Gateway (Go, :8000)      auth, routing, audit
        │
        ▼
Control plane (Go)        node registry, placement, policy, FL coordinator
        │  batched control updates (contract v1.0.0)
        ▼
Inference engine (Rust)   llama.cpp/ggml-rpc, tensor split, plan cache
        │
        ├── worker nodes via ggml-rpc (default)
        └── optional AF_XDP plugin (separate AGPL process, Unix socket)

Federation: Go coordinator ⇄ trainer workers → adapter/delta → engine → re-plan
```

## Rate limiting in v1.0

v1.0 has **no per-key rate limiting**. The Gateway authenticates API keys and
admin keys, routes requests, and writes the audit log, but it does not enforce
per-key quotas, tokens-per-minute limits, or burst limits. `docs/PHASE2_AUTHZ.md`
records the same scope: one key, no rotation/expiry, no constant-time analysis,
and no per-key rate limits. If rate limiting is required later, it is a
separate, additive change with its own tests and documentation; this repository
does not implement it in v1.0.

## Core / plugin boundary

The core is Apache-2.0. The AF_XDP datapath is a separate AGPL-3.0 process and
repository. The core must build and run without the plugin.

Boundary rules:

- Separate process/container; no static linking, `dlopen`, or Go `plugin` package.
- Default transport: localhost Unix socket, mode `0660`, core-issued token or
  peer credential; capability handshake; plugin health exposed to the dashboard.
- TCP/container opt-in on loopback or the container network, authenticated.
- Remote plugin is post-v1.0 and requires mTLS plus pinned identity.
- Core declares supported plugin API versions; version mismatch is a clear error.
- Plugin crash/version mismatch falls back to `ggml-rpc` or returns a clear error.
- Core declares the plugin optional in `/api/plugin/status`.

## Contract

`bridge/bridge_contract.schema.json` defines v1.0.0:

- `mohawk.node_manifest`
- `mohawk.placement_plan`
- `mohawk.inference_job`
- `mohawk.federated_round`
- `mohawk.datapath_capability` (plugin namespace)

The contract governs control and orchestration messages. It does not redefine
tensor bytes; `ggml-rpc` owns those.

## FL Beta

The coordinator selects participants, receives updates with digests, aggregates
with a tested strategy, publishes an adapter/delta, and the engine loads it.
The trainer is a thin interface over an existing fine-tuning runtime. Data stays
on clients; only updates/deltas leave. No full-model training, pre-training, or
production WAN claims in Beta.