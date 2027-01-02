# Mohawk Fabric in plain language

**Audience:** newcomers, evaluators, partners, and operators who need to know
what this project is and is not. No internal harness knowledge required.

## The one-paragraph version

Mohawk Fabric is a local-first inference fabric: a small set of components that
lets several machines cooperate to run a language model, with explicit
contracts between them and optional federated learning for tiny adapters. It
is built around verification over claims: small functional gates prove wiring
and invariants (split placement, failover, auth, parity, FL Beta) on a tiny
model, while production WAN, full-model training, and throughput promises are
deliberately out of scope. The core is Apache-2.0; the optional AF_XDP datapath
is a separate AGPL-3.0 repository/process and is never required.

## Why it exists

Running a model on one machine can be too small or too slow for a team. Splitting
a model across workers is possible, but only if everyone agrees on the model
bytes, which layers live where, and what the control plane has already done.
Mohawk Fabric makes that agreement explicit:

- a **contract** (versioned JSON) for node capabilities, placement plans,
  inference jobs, FL rounds, and adapter artifacts;
- a **control plane** that plans and tracks work;
- an **inference engine/worker** path (Ghostlink/llama.cpp `ggml-rpc`) that
  executes tokens;
- an optional **plugin** for fast datapath work, kept separate by license and
  process boundary;
- an optional **FL Beta** path for tiny LoRA adapters across 2-3 LAN clients.

The design goal is not "do everything." It is "be honest about the small scope
that is verified, and keep the door open for the rest."

## Components (plain terms)

| Component | What it does | What it does not do |
| --- | --- | --- |
| Contract (`bridge/`) | Defines messages and artifact shapes; hash manifest pins v1.0.0 | Does not move tensors or define model weights |
| Control plane (Go) | Health/version/status, and the integrated FL coordinator proxy (FL rounds remain in `cmd/federationd`); Gateway adds API-key routing/audit/metrics | Not a production WAN orchestrator in this repository |
| Gateway (:8000, implemented) | Stable subset: health/version/models/chat, optional status, API-key auth, audit/metrics, fail-closed routing | Not an inference engine; does not train |
| Engine/worker (Rust Ghostlink, llama.cpp `ggml-rpc`) | Executes inference; external workers are external images/binaries | Not bundled by this repo; no model weights bundled |
| Plugin (AF_XDP, AGPL-3.0) | Optional fast datapath; localhost Unix socket by default | Not required; separate repo/release/process; remote plugin is post-v1.0/mTLS-only |
| FL Beta (tiny/LoRA) | Aggregates tiny adapter vectors across 2-3 LAN clients; coordinator verifies/selects/aggregates/publishes | No full-model training, pre-training, WAN, or throughput claims |
| SDKs (Go/Rust/Python/TS) | Thin clients + contract models + conformance | No inference, no training, no model loading |

```text
        client / SDK / CLI / GUI
                 |
                 v
   Gateway :8000  (auth, routing, audit/metrics; optional status)
                 |
                 v
   Control plane (Go)  ---->  Engine / workers (ggml-rpc)
                 |                    |
                 |                    v
                 |              model shards on nodes
                 |
                 +----> FL coordinator (Beta: tiny/LoRA, 2-3 LAN clients)
                               |
                               v
                        adapter artifact + digest
```

The contract is the language these parts agree on. Tensor bytes stay with the
engine/transport (`ggml-rpc` or the optional plugin); the contract does not
redefine them.

## What "verified" means here

The project uses functional gates, not marketing claims:

- **Core/contract:** hashes, schema, examples, license gate (`make verify`).
- **Phase 2:** two-node split, failover with clear 503 and no silent retry,
  API-key authz, single-node parity — documented with harness evidence, run
  as a separate gate because it needs an RPC-enabled llama.cpp build and a
  GGUF.
- **FL Beta:** a full real gate (HF/PEFT trainer → Go coordinator → merged
  adapter → GGUF → llama.cpp) plus a fast 2D orchestration harness, scoped to
  tiny/LoRA and 2-3 LAN clients.
- **SDKs:** contract conformance (hashes, schema, examples, 8 negative cases per
  SDK, Gateway smoke with auth/streaming/503-no-retry/status behavior) and
  per-language test suites.

These are functional evidence on tiny/loopback setups. They do not establish
throughput, latency, scale, WAN behavior, or production readiness. The FL full
real gate is documented PASS 6/6 and was rerun on 2027-01-02 with 233 PASS
lines / 205 harness assertions (0 failed/notes/unverified) after provisioning
`/tmp/flvenv312` and the CPU llama.cpp build; SDK live conformance is 24/24 core integration checks
(mock 9/9).

## Trust, license, and data boundaries

- **Core:** Apache-2.0. Zero AGPL code in core.
- **Plugin:** AGPL-3.0, separate repository/release/process, optional,
  installed opt-in with checksum/SBOM/license notice. No merged binary, no
  `dlopen`/Go-plugin coupling into core.
- **FL Beta:** data stays on clients; only updates/digests (or adapter deltas)
  leave. The coordinator verifies digests, selects participants, aggregates
  with a tested strategy, verifies, and publishes an adapter/metadata/digest.
  Keep signing keys out of repositories; rotate per the security rotation doc.
- **Gateway auth:** API keys for model/chat/status routes; `/health` is a
  public liveness probe and is not an auth oracle. No secrets in the repo.
- **Remote plugin:** post-v1.0 and mTLS-only with pinned identity. Remote
  plugin is not part of v1.0.
- **No production WAN:** multi-node demonstrations are local/LAN; WAN claims are
  explicitly not made.

## What is out of scope for v1.0

- Full-model FL, pre-training, production WAN.
- Remote plugin (post-v1.0, mTLS-only).
- Merged core/plugin binary.
- Production throughput/latency/scale claims from tiny runs.
- A full production control plane/GUI beyond the documented subset and Beta
  scope; see `docs/PRODUCT_SCOPE.md` and the phase status tables.

## Glossary

- **Contract:** versioned message/artifact schema (v1.0.0 here).
- **Placement plan:** assignment of every layer to exactly one node.
- **Shard:** one node's layer range in a plan.
- **ggml-rpc:** the llama.cpp RPC transport used by workers/external workers.
- **Adapter:** a small learned delta (tiny/LoRA shape in Beta), not the full model.
- **Digest:** SHA-256 over a canonical byte encoding; for adapter vectors,
  little-endian float64 values.
- **Beta scope:** tiny/LoRA, 2-3 LAN clients, localhost/token, no WAN/plugin/full-model.
- **Mock Gateway:** deterministic test double; not a production Gateway.
- **Clean room:** building/verifying from a fresh copy without author-local paths.

## FAQ

**Is this a production inference platform?** Not claimed as such. It is a
verified local inference fabric with a documented Beta scope and implemented
control plane/Gateway/packaging; production WAN, full-model FL, and native
arm64 hardware are not claimed. Use it for evaluation and controlled
local/LAN experiments.

**Does it need the AF_XDP plugin?** No. The core builds and runs without it;
the plugin is optional and separately licensed.

**Can I use it over the internet?** WAN is out of scope and not claimed. For
any non-local exposure, use TLS/mTLS and a security review; remote plugin is
post-v1.0/mTLS-only.

**Where do I start?** `docs/OPERATOR_QUICKSTART.md` for the mock/offline path;
`docs/SDK.md` for integration; `docs/PHASE3_FL_BETA.md` for FL scope; this
page for the big picture.

**What would change this page?** Evidence from the real Gateway, clean-room
install, security phase, or a scope decision. Status tables are updated with
evidence and re-run dates, not adjectives.