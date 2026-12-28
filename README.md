<p align="center">
  <img src="docs/assets/social/mohawk-fabric-banner.png" alt="Mohawk Fabric: verified local inference fabric by Sovereign Mohawk Proto LLC" width="100%">
</p>

<h1 align="center">Mohawk Fabric</h1>

<p align="center"><strong>Verified local inference fabric</strong></p>

<p align="center">
  Sovereign Mohawk Proto LLC · Seattle, Washington<br>
  Ghostlink engine · tensor split · optional AF_XDP datapath · FL Beta
</p>

<p align="center">
  <a href="https://github.com/rwilliamspbg-ops/Mohawk-Fabric/actions">
    <img src="https://img.shields.io/github/actions/workflow/status/rwilliamspbg-ops/Mohawk-Fabric/ci.yml?branch=main" alt="CI status">
  </a>
  <a href="LICENSE"><img src="https://img.shields.io/badge/core-Apache--2.0-blue" alt="Core license"></a>
  <a href="https://github.com/rwilliamspbg-ops/mohawk-fabric-afxd"><img src="https://img.shields.io/badge/plugin-AGPL--3.0-orange?label=separate%20repo" alt="Plugin license"></a>
  <img src="https://img.shields.io/badge/Phase%202-verified-green" alt="Phase 2 verified">
  <img src="https://img.shields.io/badge/FL%20Beta-in%20progress-amber" alt="FL Beta in progress">
</p>

> **Status.** Phase 1 import and the Phase 2 verification harnesses are in place;
> CI is green. Phase 2 runs as a separate gate because it needs an RPC-enabled
> llama.cpp build and a GGUF. **The FL Beta orchestration slice passes (14/14,
> 0 failed, 2 notes); full FL Beta acceptance is not accepted yet.**

---

## Why Mohawk Fabric

Mohawk Fabric is a local-first inference fabric: a Go control plane, a Rust
core/plan model, and the Ghostlink inference engine, with optional tensor
splitting across workers and an optional AF_XDP datapath. The design favors
explicit contracts, separate process/license boundaries, fail-closed behavior,
and measurable Beta gates over vague claims.

The product is deliberately honest about maturity. Inference wiring, split
placement, failover, authz, and parity have local verification evidence. FL
Beta's orchestration slice passes; full FL Beta is still being accepted.
Throughput, latency, WAN, and production-readiness
claims are not made from tiny loopback runs or warmed builds.

### At a glance

| Layer | What it is | Status |
| --- | --- | --- |
| Core | Apache-2.0 product shell, contract, Go control-plane skeleton, Rust core/plan model | Active; CI green |
| Inference engine | Ghostlink (MIT), imported at `f024f9d`; llama.cpp/ggml-rpc runtime | Integrated for Phase 2 harnesses |
| Workers | External RPC-enabled llama.cpp workers / ggml-rpc | Used by Phase 2 harnesses; not built by this repo |
| Plugin | AF_XDP datapath, AGPL-3.0, separate repository/process, optional | Separate; not required by core |
| FL Beta | Coordinator/trainer/aggregation design and acceptance harness; **orchestration slice PASS** | **Not accepted** (production runtime/engine/contract integration open) |
| GUI / full production surface | Product-scope surface | Not complete in this repository |

---

## What is verified

These are functional gates, not benchmarks. The tiny model and loopback/network
setup prove wiring and invariants; they do not establish throughput, latency,
scale, or production readiness.

| Area | Result | Evidence |
| --- | --- | --- |
| CI / core checks | Green | `make verify` (lint, Go/Rust tests, contract hashes/schema/examples, core license gate) |
| 2-node split inference | PASS | `make two-node`: two RPC workers, 7 layers split 4/3, real layer/buffer logs, HTTP 200, expected content/usage |
| Worker failover | PASS default (supervisor) | `make failover`: in-flight 503 `rpc_failover`, worker/coordinator replacement, follow-up 200; 3/3. Raw coordinator SIGABRT remains exit 1 by design via `--mode raw` |
| API-key authz | PASS | `make authz`: missing/wrong key 401, correct key 200, `/health` public 200 in this build; 3/3 |
| Single-node parity | PASS | `make parity` `--trials 3`: identical model id/content/usage, genuine split evidence; earlier JSON-backed runs 27/27 identical |
| Phase 2 gate | PASS | `make phase2` runs failover, authz, and parity |
| FL Beta | Orchestration slice PASS (14/14, 0 failed, 2 notes); full Beta not accepted | Contract/harness pass; production runtime/engine/contract gaps remain |

Phase 2 details and caveats live in [docs/PHASE2_TWO_NODE.md](docs/PHASE2_TWO_NODE.md),
[docs/PHASE2_FAILOVER.md](docs/PHASE2_FAILOVER.md),
[docs/PHASE2_AUTHZ.md](docs/PHASE2_AUTHZ.md), and
[docs/PHASE2_PARITY.md](docs/PHASE2_PARITY.md).

> **Failover caveat.** The supervisor/gateway is a loopback harness boundary,
> not Ghostlink's production control plane. The raw llama.cpp coordinator still
> aborts with `SIGABRT` when a worker dies mid-request; `--mode raw` preserves
> that red demonstration. The supervisor returns a clear 503, replaces the
> worker/coordinator, and serves a follow-up request; the in-flight request is
> not silently retried.

> **Authz caveat.** This llama.cpp build leaves `/health` public
> (`200 {"status":"ok"}` without a key). The test treats `/health` as a
> liveness probe and documents that behavior; it is not an auth oracle.

---

## Architecture

```mermaid
flowchart TB
  subgraph Clients["Clients"]
    CLI["CLI / GUI"]
    OAIP["OpenAI-compatible API"]
  end

  subgraph Edge["Edge / control"]
    GW["Gateway :8000<br/>auth, routing, audit"]
    CP["Control plane (Go)<br/>placement, policy, FL coordinator"]
  end

  subgraph Engine["Inference engine (Rust)"]
    E["Ghostlink / ggml-rpc"]
    W[("Worker nodes")]
  end

  Plugin["AF_XDP plugin<br/>AGPL-3.0, separate repo/process"]

  CLI --> GW
  OAIP --> GW
  GW --> CP
  CP --> E
  E --> W
  E -.->|"optional, Unix socket by default"| Plugin
```

The core is Apache-2.0 and contains zero AGPL code. The AF_XDP plugin is a
separate AGPL-3.0 repository/release/process, installed opt-in. It communicates
over a localhost Unix socket by default; TCP/container transport is opt-in and
authenticated. Remote plugin is post-v1.0 and requires mTLS plus pinned identity.
The core builds and runs without the plugin; plugin crash/version mismatch gives
a clear error or falls back to `ggml-rpc`. There is no static linking, `dlopen`,
or Go `plugin` boundary.

The bridge contract v1.0.0 defines control/orchestration messages
(`mohawk.node_manifest`, `placement_plan`, `inference_job`,
`mohawk.federated_round`, and the plugin capability namespace). It does not
redefine tensor bytes; `ggml-rpc` owns those. The contract/SDK conformance work
is part of the project scope; the current repository includes the contract,
schema, examples, hash manifest, and the imported engine/aggregation code.

### FL Beta data flow (design and harness slice)

```mermaid
flowchart LR
  C1["Client 1<br/>local data + trainer"] -->|"update vector + digest"| Coord["Federation coordinator<br/>verify / select / aggregate"]
  C2["Client 2<br/>local data + trainer"] -->|"update vector + digest"| Coord
  C3["Client 3<br/>local data + trainer"] -->|"update vector + digest"| Coord
  Coord -->|"published adapter + digest"| Engine["Engine / planner"]
  Engine --> W[("Workers")]
  Note["Data stays on clients; only updates/digests/bytes leave"] -.-> Coord
```

FL Beta is scoped to **small models/LoRA adapters on 2–3 LAN clients**. The
trainer is a thin adapter interface over an existing fine-tuning runtime; the
product owns orchestration, not the training math. Only update vectors/digests
(or adapter deltas) leave the client. The coordinator verifies digests, selects
participants, aggregates with a tested strategy, verifies the result, and
publishes an adapter/delta with metadata/digest; the engine then loads/re-plans.

The published `mohawk.federated_round` contract currently has participants with
`update_digest`/`bytes` and statuses, but no vector/aggregate/adapter artifact
message. Extending that contract and integrating the result with the Rust
engine are gate blockers. The current internal `federationd` API and the tiny
reference trainer/engine are an orchestration harness slice, not proof of the
production runtime/engine path.

**Scope guardrails:** no full-model training, no pre-training, no production
WAN claims, no plugin requirement, and no merged core/plugin binary. If FL Beta
does not meet its acceptance criteria by the Phase 3 gate, it stays research/off
and v1.0 ships inference-only.

See [docs/PHASE3_FL_CONTRACT.md](docs/PHASE3_FL_CONTRACT.md) and
[docs/PHASE3_FL_BETA.md](docs/PHASE3_FL_BETA.md).

---

## Phases

| Phase | Scope | Status |
| --- | --- | --- |
| 0 | License sign-off, freeze SHAs, inventory, baseline CI | Complete |
| 1 | Import Ghostlink/Proto, core/contract/CI, plugin boundary | Complete for import/contract |
| 2 | 2-node split, failover, authz, single-node parity | Verified by separate gate; not in default CI |
| 3 | FL Beta acceptance; plugin optional and measured | Orchestration slice PASS; full Beta **not accepted** |
| 4 | mTLS, focused Lean proofs, fuzzing, SBOM, signed releases | Planned |
| 5 | Clean-room install and v1.0.0 | Planned |

```mermaid
flowchart LR
  P0["Phase 0<br/>freeze / licenses"] --> P1["Phase 1<br/>import / contract"]
  P1 --> P2["Phase 2<br/>split / failover / authz / parity"]
  P2 --> P3["Phase 3<br/>FL Beta acceptance"]
  P3 --> P4["Phase 4<br/>mTLS / proofs / fuzz / SBOM"]
  P4 --> P5["Phase 5<br/>clean-room / v1.0.0"]
```

Phase 2 is intentionally outside `make verify`/CI because the harnesses require
an RPC-enabled llama.cpp build and a GGUF. That is a prerequisite limitation,
not a test failure. The default `make verify` gate remains the core/contract
check that can run without those assets.

---

## Repository layout

| Path | Contents |
| --- | --- |
| `bridge/` | Contract v1.0.0 schema, version manifest, examples, hash manifest, validator |
| `control-plane/` | Go control-plane skeleton, FL aggregation helper, federation harness command (in progress) |
| `crates/mohawk-fabric-core/` | Rust core library: contract types, deterministic placement-plan validation, transport trait |
| `crates/ghostlink-core/`, `crates/ghost-link/` | Imported Ghostlink engine crates (MIT), pinned at `f024f9d` |
| `control-plane/internal/flagg/` | Imported Sovereign-Mohawk-Proto MultiKrum (Apache-2.0), pinned at `3446834` |
| `scripts/` | Phase 2 harnesses, FL trainer/acceptance harness, contract/license checks, social image generator |
| `docs/` | Architecture, scope, licensing, freeze/import/Phase 2/Phase 3 notes |
| `third_party/`, `THIRD_PARTY_NOTICES.md`, `NOTICE` | Upstream notices and license boundary |
| `benches/` | Ghostlink benchmarks (imported) |

The core must build without the plugin. The plugin repository is
[`rwilliamspbg-ops/mohawk-fabric-afxd`](https://github.com/rwilliamspbg-ops/mohawk-fabric-afxd);
it is not vendored, linked, or required here.

---

## Quick start

### Prerequisites

- Rust stable; Go 1.22+ (local pin 1.27.2); Python 3.10+; `jsonschema` for the
  contract validator.
- For Phase 2 harnesses: a llama.cpp build with RPC support (`llama-server` and
  `ggml-rpc-server`) and a small GGUF. The recorded check uses a 15M-parameter
  Q4_0 model with `n_ctx` 128; the repository does not bundle model weights.
- For the FL harness: Go and Python; the current slice uses a tiny stdlib
  reference model, not a local LLM runtime.

Run the core/contract gate:

```sh
make verify
```

Run the Phase 2 gate (requires the RPC build and GGUF; pass paths explicitly):

```sh
python3 scripts/two_node_split_harness.py \
  --model /path/to/model.gguf \
  --llama-server /path/to/llama-server \
  --rpc-server /path/to/ggml-rpc-server

python3 scripts/two_node_failover_test.py \
  --model /path/to/model.gguf \
  --llama-server /path/to/llama-server \
  --rpc-server /path/to/ggml-rpc-server

python3 scripts/two_node_authz_test.py \
  --model /path/to/model.gguf \
  --llama-server /path/to/llama-server \
  --rpc-server /path/to/ggml-rpc-server

python3 scripts/two_node_parity_test.py --trials 3 \
  --model /path/to/model.gguf \
  --llama-server /path/to/llama-server \
  --rpc-server /path/to/ggml-rpc-server

make phase2
```

The scripts accept the same paths through their flags; see the individual docs
for defaults, timeouts, `--mode raw`, `--kill-worker`, and other options.
`make phase2` runs failover, authz, and parity.

Run the FL Beta harness (separate gate; orchestration slice passes, full Beta
not accepted; no llama.cpp required for the tiny reference slice):

```sh
make fl-beta
```

Run the control-plane skeleton:

```sh
cd control-plane
go run .
curl -s http://127.0.0.1:8080/health
curl -s http://127.0.0.1:8080/version
```

The control plane is a skeleton; the full gateway/GUI/production control-plane
surfaces are not complete in this repository.

### Useful checks

```sh
make lint       # rustfmt/clippy -D warnings, go vet
make test       # Go + Rust tests
make contract   # schema/hash/example validation
make licenses   # core no-AGPL gate
make build      # Rust + Go builds
```

---

## FL Beta acceptance

FL Beta is accepted only when the full path works: thin trainer over an existing
fine-tuning runtime, data-local clients, digest-verified updates, a tested
aggregation strategy, a verifiable published adapter/delta, and the real engine
loading/running it on small models/LoRA adapters with 2–3 LAN clients.

Current status:

- **Design/contract:** [PHASE3_FL_CONTRACT.md](docs/PHASE3_FL_CONTRACT.md) defines
  the internal API, digest format, strategies, artifact, and acceptance scenarios.
- **Harness slice:** a Go `federationd` and a stdlib Python reference trainer/engine
  exercise 3-client FedAvg, 3-client median with one extreme valid-digest outlier,
  optional 5-client MultiKrum f=1, negative/fail-closed cases, determinism, and
  data-locality checks. The real-HTTP harness passes **14/14 suites, 0 failed,
  2 documented notes** (duplicate/unknown updates rejected/ignored; contract now
  explicit). It is not part of `make verify`/CI yet.
- **Not accepted:** the reference trainer is not an existing fine-tuning runtime;
  the reference engine is not Rust Ghostlink loading a production LoRA adapter;
  the published contract extension and production persistence/signing/auth/transport
  are open. The overall FL Beta gate remains **NOT ACCEPTED** until those close
  and the full harness passes.

If FL Beta does not meet its acceptance criteria by the Phase 3 gate, it stays
research/off and v1.0 ships inference-only. No throughput or learning-quality
numbers are claimed by the tiny slice.

---

## Security and licensing

### License boundary

- **This repository (core):** Apache-2.0. See [LICENSE](LICENSE) and
  [LICENSES.md](LICENSES.md).
- **Imported Ghostlink:** MIT, upstream `f024f9d`, notices preserved.
- **Imported MultiKrum:** Apache-2.0, upstream `3446834`, notices preserved.
- **AF_XDP plugin:** AGPL-3.0-or-later, separate repository/release/process,
  optional install. This repo contains no AGPL code and must not link/vendor it.
- CI enforces the core no-AGPL gate. Review `THIRD_PARTY_NOTICES.md` and
  `NOTICE` before redistributing. SBOM/signed-release work is planned for
  Phase 4.

### Plugin boundary

- Separate process/container; no static linking, `dlopen`, or Go `plugin`.
- Default localhost Unix socket, mode `0660`, core-issued token or peer
  credential, capability handshake, health exposure.
- TCP/container transport opt-in and authenticated; remote plugin post-v1.0
  with mTLS and pinned identity.
- Core declares supported plugin API versions; mismatch is a clear error.
- Plugin crash/version mismatch falls back to `ggml-rpc` or returns a clear
  error; the core remains usable without the plugin.

### Security notes

Do not commit credentials, runtime keys, or tokens. Use environment/secret
management for local development; the repository keeps local key material
untracked and mode `0600`. See [docs/SECURITY_ROTATION.md](docs/SECURITY_ROTATION.md)
for the rotation record. Use GitHub private vulnerability reporting for security
issues; this repository is not a production security audit. mTLS, Lean proofs,
fuzzing, SBOM, and signed releases are Phase 4 work.

---

## Non-goals and limits

- No production WAN, full-model FL, pre-training, or production-readiness claim.
- The plugin is optional; the core must not require it.
- No merged core/plugin binary; no static/`dlopen`/Go-plugin coupling.
- No clean-room claims from warmed builds; upstream inputs are pinned/frozen.
- No throughput/latency numbers carried across models, hardware, or domains.
  Phase 2 numbers are functional loopback/CI evidence, not benchmarks.
- The current repository is a verified scaffold/harness; the full GUI, production
  control plane, and signed release pipeline are not complete.

---

## Social preview

![Mohawk Fabric social preview](docs/assets/social/mohawk-fabric-og.png)

- **Open Graph / social card:** `docs/assets/social/mohawk-fabric-og.png`
  (1200×630; includes the GitHub URL and a QR code for the repository).
- **README banner:** `docs/assets/social/mohawk-fabric-banner.png` (1600×600).
- **Avatar:** `docs/assets/social/mohawk-fabric-avatar.png` (512×512).
- **Public raw URL:**
  `https://raw.githubusercontent.com/rwilliamspbg-ops/Mohawk-Fabric/main/docs/assets/social/mohawk-fabric-og.png`
- To use it as the repository social preview, open the repository's **Settings →
  General → Social preview** and upload the OG image (the API endpoint is not
  exposed in this environment). The QR code encodes
  `https://github.com/rwilliamspbg-ops/Mohawk-Fabric`.

The social assets are generated by `scripts/generate_social_image.py` (requires
Pillow and qrcode). The generator is deterministic; the committed PNGs are the
published artifacts.

---

## Contributing

Contributions are welcome through pull requests. Keep the core Apache-2.0 and
free of AGPL code; keep the plugin in its separate repository/process. Run
`make verify` before opening a PR, and add a regression test for behavior
changes. One reversible PR per phase is preferred. Use the project's GitHub
identity/commit process; do not commit credentials or runtime keys. By
contributing, you agree to the project's license and contribution terms.

Questions/design discussion: open a GitHub issue or discussion. Security reports:
use private vulnerability reporting.

---

<p align="center">
  <strong>Sovereign Mohawk Proto LLC</strong> · Seattle, Washington<br>
  Local-first inference. Explicit contracts. Separate licenses. Measurable Beta.
</p>