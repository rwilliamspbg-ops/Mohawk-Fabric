<p align="center">
  <img src="docs/assets/social/mohawk-fabric-banner.png" alt="Mohawk Fabric: verified local inference fabric by Sovereign Mohawk Proto LLC" width="100%">
</p>

<h1 align="center">Mohawk Fabric</h1>

<p align="center"><strong>Verified local inference fabric</strong></p>

<p align="center">
  Sovereign Mohawk Proto LLC · Seattle, Washington<br>
  Ghostlink engine · tensor-split planning (execution post-v1.0) · optional AF_XDP datapath · FL Beta
</p>

<p align="center">
  <a href="https://github.com/rwilliamspbg-ops/Mohawk-Fabric/actions">
    <img src="https://img.shields.io/github/actions/workflow/status/rwilliamspbg-ops/Mohawk-Fabric/ci.yml?branch=main" alt="CI status">
  </a>
  <a href="LICENSE"><img src="https://img.shields.io/badge/core-Apache--2.0-blue" alt="Core license"></a>
  <a href="https://github.com/rwilliamspbg-ops/mohawk-fabric-afxd"><img src="https://img.shields.io/badge/plugin-AGPL--3.0-orange?label=separate%20repo" alt="Plugin license"></a>
  <img src="https://img.shields.io/badge/Phase%202-verified-green" alt="Phase 2 verified">
  <img src="https://img.shields.io/badge/FL%20Beta-accepted-green" alt="FL Beta accepted">
</p>

> **Status.** Phase 1 import and the Phase 2 verification harnesses are in place;
> CI is green. Phase 2 runs as a separate gate because it needs an RPC-enabled
> llama.cpp build and a GGUF. **The FL Beta full real gate PASSES 6/6 scenarios
> (445 PASS lines, 0 failed/notes/unverified)** — rerun 2026-12-29 after
> provisioning `/tmp/flvenv312` (Python 3.14 venv with torch 2.16.0+cpu,
> transformers 5.27.1, peft 0.22.0) and the CPU llama.cpp build
> (`/home/ryan/.local/llama/src/build/bin/llama-server` plus
> `convert_lora_to_gguf.py`). It covers the real HF/PEFT trainer -> Go
> coordinator -> merged adapter -> GGUF -> llama.cpp engine path, including
> persistence, signing, auth, metrics, tamper, restart, and fail-closed
> negatives. The fast 2D orchestration harness remains 14/14, 0 failed,
> 2 notes. FL Beta is accepted for
> its Beta scope (tiny/LoRA, 2-3 LAN clients, localhost/token, no WAN/plugin/full-model).
>
> **v1.0.2 (2026-12-29).** The Go control plane (`:8080`) and Gateway
> (`:8000`) are implemented with API-key auth, routing, audit, metrics, node
> registry, deterministic placement, and OpenAI-compatible
> `/v1/chat/completions`. `make test-gateway` passes with a fake worker, and
> `make gateway-e2e-real` passes against a real GGUF model
> (qwen2.5-coder:3b through an OpenAI-compatible upstream and a thin bridge
> adapter) for non-stream and streaming requests, plus fail-closed behavior
> when the worker is lost. Sharded plans are generated and validated, but
> tensor-split **execution** through the Gateway is post-v1.0 (planning-only).
> Packaging includes `install.sh`, Docker/Compose, K8s/Helm, release artifacts,
> and a clean-room check; SBOM, mTLS, fuzzing, and signing/verify are implemented
> (`make security`), and mTLS is wired into both listeners (`make test-mtls-e2e`).
> v1.0.0, v1.0.1, and v1.0.2 are tagged and published; v1.0.1 packages the `/v1/models`
> zero-created fix (the Rust SDK rejected the zero timestamp), and v1.0.2 packages
> the signing-script default fix (`VERSION` now reads the release `VERSION` file,
> so bundles signed without an override are labeled correctly). v1.0.2 re-stamps
> the fixed v1.0.1 tree as 1.0.2; all three are on the same fixed tree. The Helm
> Gateway coverage fix (Gateway Deployment, Secret, registration Job, and the
> coverage check) merged post-v1.0.2 in `d38e21d` (PR #6) and is **not** part of
> v1.0.2; it ships in **v1.0.3** (released 2026-12-29 from the docs-only commit
> `6f42241` on top of the code/clean commit `7051614`; manifest `dirty_tree: false`).
>
> **v1.0.3 (2026-12-29).** Everything after v1.0.2 is released as v1.0.3:
> `6e57194` (post-v1.0.2 code/hardening/chart/docs, including the Helm check
> script version fix), `7051614` (code/clean commit: the Helm coverage image
> check made chart-version-aware), and the final docs-only commit `6f42241` on top of
> `7051614`. `6f42241` is the release commit and tag `v1.0.3`; the parent
> re-packages/re-signs/re-tags/publishes from `6f42241`, and the packaging manifest
> records `6f42241` with `dirty_tree: false` and names `7051614` as the code/clean
> commit. The bundle keeps the same 9 artifact kinds, the pinned EC P-256 key
> (fingerprint `B3:CB:33:04:...:DF:D5`, no private key in the bundle), and the
> `1.0.3` manifest version. v1.0.2 (`816f71f`) remains published with its
> `release/1.0.2-signed` bundle unchanged. Gate evidence on the clean commit
> `7051614`: clean-room PASS 16/0/0 with Gateway (0 failures/0 skips),
> `make fl-beta-full` 6/6 with 205 scenario checks and 445 PASS lines
> (0 failed/notes/unverified), and all other gates green (see
> [docs/V1_0_RELEASE_READINESS.md](docs/V1_0_RELEASE_READINESS.md) and
> [docs/RELEASE_NOTES_v1.0.3.md](docs/RELEASE_NOTES_v1.0.3.md)). The parent
> re-runs `make cleanroom`/`make package` on `6f42241` before publishing and appends
> the post-publication clean download verify and GitHub release URL in
> "Post-publication clean download verify" below; neither is claimed by this
> commit.
> Go/Rust/Python/TS SDKs pass conformance
> (`make sdk-conformance`, 9/9 mock; `make sdk-conformance-live`, 24/24 core
> checks against a real Gateway). See
> [docs/V1_0_RELEASE_READINESS.md](docs/V1_0_RELEASE_READINESS.md) for the
> checklist and remaining risks. These are functional gates, not benchmarks:
> no production WAN, full-model FL, sharded-execution, or clean-tag claim is
> made beyond the signed v1.0.0/v1.0.1/v1.0.2 artifacts. A pre-release GitHub
> release and tag, `v1.0.0-rc.1`, was published 2026-12-28 with a local EC
> P-256 signature and attached SBOMs (not KMS/HSM).

### 60-second walkthrough

![Mohawk Fabric setup, run, and use walkthrough](docs/demo/mohawk-demo.gif)

*48-second local demo: build and start the mock worker, control plane, and
Gateway; open the live operator dashboard; send an OpenAI-compatible chat
completion. The mock worker is a deterministic stub, not an inference engine;
no model weights are bundled. [MP4 (full quality)](docs/demo/mohawk-demo.mp4)
· [regenerate](docs/demo/README.md)*

---

## Why Mohawk Fabric

Mohawk Fabric is a local-first inference fabric: a Go control plane, a Rust
core/plan model, and the Ghostlink inference engine, with optional tensor
splitting across workers and an optional AF_XDP datapath. The design favors
explicit contracts, separate process/license boundaries, fail-closed behavior,
and measurable Beta gates over vague claims.

The product is deliberately honest about maturity. Inference wiring, split
placement, failover, authz, and parity have local verification evidence. FL Beta's full real gate passes (6/6 scenarios, 445 real-gate PASS lines); it is accepted for its Beta scope.
Throughput, latency, WAN, and production-readiness
claims are not made from tiny loopback runs or warmed builds.

### At a glance

| Layer | What it is | Status |
| --- | --- | --- |
| Core | Apache-2.0 product shell, contract, Go control plane (`:8080`), Rust core/plan model | Implemented; `make verify` green |
| Gateway | API-key auth, routing, audit, metrics, node registry, deterministic placement, OpenAI-compatible API (`:8000`) | Implemented; `make test-gateway` (fake worker) and `make gateway-e2e-real` (real GGUF model via bridge adapter) |
| Inference engine | Ghostlink (MIT), imported at `f024f9d`; llama.cpp/ggml-rpc runtime | Integrated for Phase 2 harnesses |
| Workers | External RPC-enabled llama.cpp workers / ggml-rpc | Used by Phase 2 harnesses; not built by this repo |
| Plugin | AF_XDP datapath, AGPL-3.0, separate repository/process, optional | Separate; not required by core |
| FL Beta | Full real gate PASS (6/6 scenarios, 445 PASS lines) + 2D orchestration 14/14 | **Accepted (Beta scope)**; remote/mTLS/WAN/plugin/full-model out of scope |
| Packaging / install | `install.sh`, Docker/Compose, K8s/Helm, release artifacts, clean-room script | Implemented; clean-room 16/0/0 with Gateway; package-check/gateway-smoke/docker-smoke green |
| Security / supply chain | mTLS package/wiring, SBOM, fuzz, signing/verify, rotation docs | Implemented; `make security` green; mTLS wired into both listeners (`make test-mtls-e2e` PASS); v1.0.2 signed/published; v1.0.3 released from `6f42241` (`7051614` code/clean commit, manifest `dirty_tree: false`, pinned EC P-256 key, no private key); Lean proofs not started |
| SDKs | Go/Rust/Python/TypeScript thin clients + conformance | Implemented; `make sdk-conformance` 9/9 |
| GUI | Operator dashboard (`gui/`) | Implemented; `make test-gui` 10/10; live proxy 51/51 incl. `/api/jobs` and `/api/federation/rounds/latest`; see `gui/README.md` and `docs/API.md` |

---

## What is verified

These are functional gates, not benchmarks. The tiny model and loopback/network
setup prove wiring and invariants; they do not establish throughput, latency,
scale, or production readiness.

| Area | Result | Evidence |
| --- | --- | --- |
| CI / core checks | Green | `make verify` (lint, Go/Rust tests, contract hashes/schema/examples, core license gate) |
| 2-node split inference | PASS | `make two-node`: two RPC workers, 7 layers split 4/3, real layer/buffer logs, HTTP 200, expected content/usage; rerun 2026-12-29 with `stories15M-q4_0` (4/3 split, content/usage present, exit 0; log `/tmp/two-node-run.log`) |
| Worker failover | PASS default (supervisor) | `make failover`: in-flight 503 `rpc_failover`, worker/coordinator replacement, follow-up 200; 3/3. Raw coordinator SIGABRT remains exit 1 by design via `--mode raw` |
| API-key authz | PASS | `make authz`: missing/wrong key 401, correct key 200, `/health` public 200 in this build; 3/3 |
| Single-node parity | PASS | `make parity` `--trials 3`: identical model id/content/usage, genuine split evidence; earlier JSON-backed runs 27/27 identical |
| Phase 2 gate | PASS | `make phase2` runs failover, authz, and parity |
| FL Beta | Full real gate PASS (6/6, 445 PASS lines, 0 failed/notes/unverified) + 2D 14/14, 0 failed, 2 notes | Real HF/PEFT trainer -> Go coordinator -> merged adapter -> GGUF -> llama.cpp engine; restart/auth/signature/tamper/negatives |
| Gateway control plane | PASS (integration) | `make test-gateway`: 401 auth, routing/OpenAI shape, deterministic placement, fail-closed 503/no in-flight retry, failover to healthy replica, streaming `[DONE]`, audit redaction, metrics, admin key, federation/plugin status, no-workers/capacity, `/ready` |
| Packaging / clean-room | PASS | `make package-check`, `make gateway-smoke`, `make docker-smoke`; `make cleanroom` 16 PASS / 0 FAIL / 0 SKIP with Gateway; install from tarball/source, Docker, K8s dry-run, Helm template |
| Security / supply chain | PASS | `make security`: license self-test + 176-file gate, SBOM 3 files/1,043 components (521 core, 2 Go, 520 Rust), mTLS positive + 3 negatives, Go fuzz 204,549 execs/9 interesting, Rust bounded harness; rc.1 signed with a local key and SBOMs attached, fresh-release verify OK; v1.0.2 signed/published (commit `816f71f`, manifest `dirty_tree: false`); v1.0.0 signing dry-run/verify (9 artifacts) passes, tamper detected; v1.0.3 released from `6f42241` (`7051614` code/clean commit; manifest `dirty_tree: false`, signed with the pinned EC P-256 key `B3:CB:33:04:...:DF:D5`, no private key) |
| SDK conformance | PASS (9/9) | `make sdk-conformance`: Python 6/6 examples, 8/8 negatives, 9/9 integration; Go 6/6, 8/8, 15/15; Rust 6/6, 8/8, 40/40; TS 6/6, 8/8, 26/26 |
| GUI | PASS (10/10) | `make test-gui`: self-contained dashboard, assets/endpoint wiring, public endpoints, auth both headers, nodes, optional plugin, federation + FL round, jobs, audit limit, unknown 404; headless screenshots and live Gateway proxy |
| Gateway E2E | PASS twice | `bash scripts/gateway_e2e.sh`: built CP+Gateway+stub worker; auth/OpenAI/streaming/audit/metrics/federation; worker loss -> fail-closed 502/503 + Retry-After, no in-flight retry |

Phase 2 details and caveats live in [docs/PHASE2_TWO_NODE.md](docs/PHASE2_TWO_NODE.md),
[docs/PHASE2_FAILOVER.md](docs/PHASE2_FAILOVER.md),
[docs/PHASE2_AUTHZ.md](docs/PHASE2_AUTHZ.md), and
[docs/PHASE2_PARITY.md](docs/PHASE2_PARITY.md).

> **Rerun note.** The FL Beta full real gate was rerun on 2026-12-29 after
> provisioning `/tmp/flvenv312` and the CPU llama.cpp build: PASS 6/6 scenarios,
> 445 PASS lines, 0 failed/notes/unverified (`make fl-beta-full`; log
> `/tmp/fl-full-run.log`). Phase 2 (`make phase2`) is not rerun in this
> integration; it remains a separate harness that needs an RPC-enabled llama.cpp
> build and a GGUF. The Gateway, packaging, security, SDK, GUI, and mTLS gates
> above were rerun on 2026-12-29 with the commands shown in the readiness report
> (`make verify`, `make test-gateway`, `make security`, `make test-mtls-e2e`,
> `make sdk-conformance`, `make sdk-conformance-live`, GUI 10/10 + live
> 33/33 + fallback 9/9, gateway stub/real E2E with qwen2.5-coder:3b and
> fail-closed); clean-room is 16/0/0 with Gateway.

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

## Post-v1.0.2 fixes and v1.0.3 release

`v1.0.2` (commit `816f71f`) is the published release. **v1.0.3 is released:**
it contains `6e57194` (post-v1.0.2 code/hardening/chart/docs, including the
Helm check script version fix), `7051614` (the code/clean commit, which makes
the Helm coverage image check chart-version-aware), and the final docs-only
commit `6f42241` on top of `7051614`. `6f42241` is the release commit, tag `v1.0.3`, and
packaging manifest commit (`dirty_tree: false`); the parent re-packages,
re-signs, re-tags, and publishes from `6f42241`. The post-v1.0.2 fixes recorded in
the tree:

- **Gateway SSE buffering** — `statusRecorder.Flush()` now delegates to the
  underlying `http.Flusher`, and `TestGatewayStreamsIncrementally` fails if the
  first upstream chunk arrives only after the stream completes (the recorder
  used to hide `http.Flusher` and buffer SSE until the handler returned).
  `make test-gateway` passes the regression; stub and real gateway E2E pass
  with qwen2.5-coder:3b and fail-closed worker loss.
- **SDK live harness preflight** — `scripts/sdk_conformance_live.sh` refuses to
  run if any of `SDK_LIVE_CP_PORT`/`SDK_LIVE_GW_PORT`/`SDK_LIVE_WORKER_PORT` is
  already bound, checks each spawned process is alive after startup, and asserts
  the Gateway's `/version` equals `VERSION`; mock-only fault injection stays
  strict. Live run: 24/24 integration checks on isolated ports (mock 9/9).
- **License gate content-aware exemption** — `scripts/check_core_licenses.py`
  exempts `release/*/packaging-manifest.json` only when it explicitly declares
  the AGPL plugin "not bundled"/"separate repository"; a manifest that merely
  names AGPL is still scanned. The self-test covers both cases; the current gate
  scans 176 source/manifest/lockfile files with 0 hits.
- **GUI live gates** — `gui/test_live_proxy.py` passes 51/51 (trusted + strict
  live proxy matrices and fixture scenarios) including `/api/jobs` and
  `/api/federation/rounds/latest` (200/shape; the jobs panel is
  audit-derived/completed-only, admin-gated when `GATEWAY_ADMIN_KEY` is set; the
  rounds/latest endpoint returns the coordinator status or an explicit
  `round:null` reason, never fabricated), and `gui/test_client_fallback.js`
  passes 28/28 standalone / 40/40 through the live proxy.
- **CI** — `permissions: contents: read`; Helm pinned to `v3.16.3` in `ci.yml`
  and `package.yml`; `actions/setup-go` added to the package cleanroom job.
- **Docs alignment** — README/readiness/WBS/PHASE3/PHASE4/PHASE5/quickstart/
  clean-room/benchmarks aligned with v1.0.2 (`816f71f`), the post-v1.0.2 Helm
  fix `d38e21d`, and the v1.0.3 release state (`6f42241`, code/clean commit
  `7051614`, manifest `dirty_tree: false`); arm64/qemu rerun this pass with the v1.0.3
  signed tarball under qemu-user (`make test-arm64-qemu`, exit 0, full chat
  completion; qemu-aarch64-static 8.2.2 from the Ubuntu `qemu-user-static` .deb
  without installing). Native hardware not run.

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
`mohawk.federated_round`, `mohawk.federated_adapter.beta`, and the plugin
capability namespace). It does not redefine tensor bytes; `ggml-rpc` owns those.
The contract/SDK conformance work is part of the project scope; the current
repository includes the contract, schema, examples, hash manifest, the real
adapter artifact, and the imported engine/planner.

### FL Beta data flow (real Beta path)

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
trainer is a thin HF Transformers+PEFT adapter over an existing fine-tuning
runtime; the product owns orchestration, not the training math. Only update
vectors/digests (or adapter deltas) leave the client. The coordinator verifies
digests, selects participants, aggregates with a tested strategy, verifies the
result, and publishes an adapter/delta with metadata/digest; the engine then
loads/re-plans.

The bridge contract v1.0.0 now includes `mohawk.federated_adapter.beta`
(`adapter_shape`, `adapter_a`, 64-float `vector`, `selected`, LE float64
`digest`, and optional HMAC `signature`/`signature_payload`/`key_id`). The Go
`federationd` validates/aggregates/publishes that artifact; the real harness
materializes the merged PEFT adapter, converts it to a GGUF LoRA, and loads it
in llama.cpp. The 2D harness remains the fast regression gate; the full real
gate is `make fl-beta-full`.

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
| 3 | FL Beta acceptance; plugin optional and measured | Full real gate PASS; Beta accepted (Beta scope) |
| 4 | mTLS, focused Lean proofs, fuzzing, SBOM, signed releases | Complete for v1.0.0/v1.0.1/v1.0.2/v1.0.3: mTLS wired and e2e-tested, SBOM, fuzz, signing/verify; v1.0.2 signed/published (`816f71f`) and v1.0.3 released from `6f42241` (`7051614` code/clean commit, manifest `dirty_tree: false`, pinned EC P-256 key, no private key); Helm Gateway fix `d38e21d` is in v1.0.3; Lean proofs not started |
| 5 | Clean-room install and v1.0.x | v1.0.0/v1.0.1/v1.0.2/v1.0.3: install.sh, Docker/Compose, K8s/Helm, signed release artifacts, clean-room PASS |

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
| `control-plane/` | Go control plane (`:8080`), Gateway (`cmd/gateway`, `:8000`), placement, FL coordinator, metrics/audit |
| `gui/` | Operator dashboard and mock/smoke server |
| `sdk/` | Go/Rust/Python/TypeScript clients and conformance suite |
| `security/`, `fuzz/` | mTLS package/lab PKI, SBOM/signing/license scripts, fuzz harnesses |
| `deploy/`, `Dockerfile`, `docker-compose*.yml`, `install.sh` | Packaging, install, clean-room, K8s/Helm, release build/check |
| `release/` | Build output for v1.0.0/v1.0.1/v1.0.2 artifacts (gitignored; not source) |
| `crates/mohawk-fabric-core/` | Rust core library: contract types, deterministic placement-plan validation, transport trait |
| `crates/ghostlink-core/`, `crates/ghost-link/` | Imported Ghostlink engine crates (MIT), pinned at `f024f9d` |
| `control-plane/internal/flagg/` | Imported Sovereign-Mohawk-Proto MultiKrum (Apache-2.0), pinned at `3446834` |
| `scripts/` | Phase 2/FL harnesses, contract/license/SBOM/signing/cert/fuzz-corpus checks, Gateway E2E |
| `docs/` | Architecture, scope, licensing, API/control-plane, Phase 2–5, security, SDK, operator, benchmark, clean-room, WBS/release-readiness |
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

Run the FL Beta gates (separate from default `make verify`/CI; the full real
gate needs an HF/PEFT Python environment and a llama.cpp checkout):

```sh
make fl-beta          # fast 2D orchestration harness (14/14, 0 failed, 2 notes)
make fl-beta-full     # full real gate: HF/PEFT trainer + Go coordinator + llama.cpp engine
```

`make fl-beta-full` defaults to `/tmp/flvenv312/bin/python` and
`/home/ryan/.local/llama/src` when present. For a portable setup, run
`make fl-real-env` (creates `.venv-fl` and installs `requirements-fl.txt`) and
set `FL_REAL_PYTHON` / `FL_REAL_LLAMA_SRC`. The real gate is intentionally
outside the default verify/CI because those external prerequisites are not
part of the hosted default job.

Run the control plane and Gateway (both built by `make gateway`):

```sh
make gateway
# terminal 1: internal control plane (:8080)
./control-plane/tmp/mohawk-control-plane
# terminal 2: Gateway (:8000), with at least one client key
export GATEWAY_API_KEYS='dev-key-1'
export GATEWAY_ADMIN_KEY='dev-admin'
./control-plane/tmp/mohawk-gateway
curl -fsS http://127.0.0.1:8000/health
curl -fsS -H 'X-API-Key: dev-key-1' http://127.0.0.1:8000/v1/models
```

Gateway env vars include `GATEWAY_ADDR`, `GATEWAY_API_KEYS`,
`GATEWAY_ADMIN_KEY`, `GATEWAY_CONTROL_PLANE_URL` (default
`http://127.0.0.1:8080`), `GATEWAY_NODES_FILE`, `GATEWAY_MODELS_FILE`, and
`GATEWAY_AUDIT_LOG`. See [docs/API.md](docs/API.md) for endpoints, errors,
streaming, and the one-attempt/no-retry fail-closed behavior. The control plane
has no auth of its own; keep it on loopback or a private network.
`make run-gateway` runs the Gateway in the foreground; `make test-gateway`
runs the integration suite.

### Useful checks

```sh
make lint             # rustfmt/clippy -D warnings, go vet
make test             # Go + Rust tests
make contract         # schema/hash/example validation
make licenses         # core no-AGPL gate
make build            # Rust + Go builds
make test-gateway     # Gateway/placement integration tests (fake worker)
make test-gui          # dashboard 10-check smoke (mock + live proxy 33/33, fallback 9/9)
make sdk-conformance  # Go/Rust/Python/TS contract + Gateway-subset conformance
make security         # license self-test, SBOM, mTLS, fuzz, signing dry-run
make package-check    # verify release/1.0.0 layout, checksums, Gateway smoke
make docker-smoke     # Docker build/smoke: control plane + Gateway + mock worker
make cleanroom        # full Phase 5 clean-room (Docker/K8s/Helm when available)
```

---

## FL Beta acceptance

FL Beta is accepted only when the full path works: thin trainer over an existing
fine-tuning runtime, data-local clients, digest-verified updates, a tested
aggregation strategy, a verifiable published adapter/delta, and the real engine
loading/running it on small models/LoRA adapters with 2–3 LAN clients.

Current status:

- **Design/contract:** [PHASE3_FL_CONTRACT.md](docs/PHASE3_FL_CONTRACT.md) and
  [PHASE3_FL_REAL_CONTRACT.md](docs/PHASE3_FL_REAL_CONTRACT.md) define the
  internal/real API, artifact/digest/signature rules, strategies, persistence,
  auth/transport boundary, and acceptance scenarios.
- **Full real gate:** PASS **6/6 scenarios, 445 PASS lines, 0 failed/notes/unverified** — the
  per-scenario summary counts are real-1 FedAvg 46, real-2 median/outlier 39,
  real-3 MultiKrum 43, real-4 determinism 10, real-5 restart/auth/metrics/tamper
  23, real-6 negatives 44 (205 scenario checks); 445 counts every `[PASS]` line
  in the run, including the fast 2D harness (14/14, 2 notes), preflight/engine
  assertions, and per-scenario PASS lines. It uses the real HF Transformers+PEFT trainer (shared frozen A, B-only updates),
  the Go coordinator (A/B, HMAC signature/key_id, durable state, bearer auth,
  metrics, tamper), merged adapter -> GGUF LoRA -> llama.cpp `/completion`
  HTTP 200, restart/survive, 401s, metrics, and fail-closed negatives. The fast
  2D harness remains **14/14, 0 failed, 2 notes**.
- **Accepted (Beta scope):** tiny 1-layer Llama, one shared-A LoRA, 2–3 LAN
  clients (5-client MultiKrum robustness), localhost/token/optional TLS. No
  full-model training, pre-training, production WAN, plugin requirement, or
  remote mTLS is claimed.
- **Not in default CI/verify:** `make fl-beta-full` needs the external HF/PEFT
  environment and llama.cpp checkout; it is a separate first-class gate with
  documented prerequisites, not folded into the default hosted job.

The full gate is `make fl-beta-full` (2D + real); `make fl-beta` is the fast
2D gate. If the Beta scope criteria are not met, it stays research/off and
v1.0 ships inference-only. No throughput or learning-quality numbers are claimed
by the tiny/loopback runs.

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
  `NOTICE` before redistributing. SBOM, mTLS (wired into both listeners and
  e2e-tested), fuzzing, and a signing/verify path are implemented (`make
  security`); v1.0.2 is signed/published with a pinned EC P-256 key, and **v1.0.3 is
  released** from `6f42241` (`7051614` code/clean commit, manifest `dirty_tree: false`),
  including the post-v1.0.2 Helm Gateway fix `d38e21d`; the signing key is the
  same pinned EC P-256 key (fingerprint `B3:CB:33:04:...:DF:D5`) with no
  private key in the bundle. Lean proofs are not started. See [docs/PHASE4_SECURITY.md](docs/PHASE4_SECURITY.md).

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
issues; this repository is not a production security audit. Phase 4 has mTLS
wired into both listeners (`make test-mtls-e2e` PASS), SBOM, fuzzing, and a
signing/verify path; Lean proofs are not started. v1.0.2 is signed/published; **v1.0.3 is released** from `6f42241`
(`7051614` code/clean commit, manifest `dirty_tree: false`) and includes the
Helm Gateway coverage fix merged post-v1.0.2 in `d38e21d`.

---

## Non-goals and limits

- No production WAN, full-model FL, pre-training, or production-readiness claim.
- The plugin is optional; the core must not require it.
- No merged core/plugin binary; no static/`dlopen`/Go-plugin coupling.
- No clean-room claims from warmed builds; upstream inputs are pinned/frozen.
- No throughput/latency numbers carried across models, hardware, or domains.
  Phase 2 numbers are functional loopback/CI evidence, not benchmarks.
- v1.0.3 is released (signed/published from `6f42241`, manifest `dirty_tree: false`),
  but the repository is not a finished production release: the control
  plane/Gateway, packaging, security hooks, and SDKs are implemented and tested
  with fake/mock workers. Real llama.cpp inference is demonstrated through the
  Gateway with a real GGUF via a bridge adapter (`make gateway-e2e-real`), but
  production WAN, full-model FL, native arm64 hardware (qemu-user only), and a
  production security audit are not claimed.

### Remaining risks

- **Native arm64 hardware:** arm64 binaries execute only under qemu-user
  (`make test-arm64-qemu`, PASS 2026-12-29 with
  `release/1.0.3-signed/mohawk-control-plane_1.0.3_linux_arm64.tar.gz`, exit 0;
  `/health` 200, `/ready` 200, full chat completion with usage); this pass
  reran it that way. `qemu-user-static` has no candidate in Ubuntu 26.04,
  so the gate used the noble `qemu-user-static` .deb (qemu-aarch64-static
  8.2.2) extracted without installing. Native hardware is not run and not claimed.
- **Toolchain/SBOM depth:** CI (`ci.yml`, `package.yml`) and `.tool-versions`
  pin Go 1.27.2; the host default 1.26.8 still builds via `GOTOOLCHAIN=auto`
  (verified: `go build ./...` succeeds and binaries report go1.27.2). SBOM
  generation includes built-binary provenance (`scripts/sbom.py binary`:
  SHA-256/512, Go version, build flags, VCS revision) and image SBOMs
  (`scripts/sbom.py image`: pinned syft 1.19.0 inventory of image
  packages/binaries plus image digest). SBOM generation is wired into CI:
  `package.yml` has a `sbom` job that builds the image with the pinned
  `golang:1.27.2-bookworm` base, generates the binary/image SBOMs, and runs
  `make sbom-check`; `ci.yml` runs `make sbom sbom-check` on every PR. The
  Dockerfile and `deploy/cleanroom.py` both pin `golang:1.27.2-bookworm`
  (verified: the image build and the SBOM binary report go1.27.2). Neither SBOM
  is a vulnerability scan (grype remains Agent-Security's).
- **Real GGUF/FL prerequisites:** the full real FL Beta gate was rerun on
  2026-12-29 after provisioning `/tmp/flvenv312` and the CPU llama.cpp build:
  PASS 6/6 scenarios, 445 PASS lines, 0 failed/notes/unverified
  (`make fl-beta-full`). Those paths are author-local, not committed; `/tmp` is
  tmpfs and can be pressured/evicted, so a clean host needs `make fl-real-env`
  plus a llama.cpp build with the LoRA converter. Full Phase 2 (`make phase2`: failover/authz/parity) was rerun
  2026-12-29 on loopback CPU with `stories15M-q4_0.gguf` and the llama.cpp
  1.1.1-dev build: failover/authz PASS, parity 3/3 trials (model id, exact
  content, usage, genuine two-worker RPC split, same build). Loopback/CPU
  only — not a hardware/GPU/LAN/latency/throughput test; native arm64
  hardware is not run (qemu-user only).
- **GUI routes (resolved this pass):** `/api/jobs` (admin-gated,
  audit-derived/completed-only, limit/cap, no fabrication) and
  `/api/federation/rounds/latest` (client-key-only, returns the coordinator
  status or an explicit `round:null` + reason, 503 `federation_unavailable`
  when unreachable) are implemented. With `GATEWAY_ADMIN_KEY` set, strict
  `/api/jobs` returns 401 `admin_unauthorized` and the dashboard shows a clear
  admin note; the `/api/audit` admin-key requirement remains documented.
  Non-blocking: none for the routes; the 401/admin note is documented behavior.
- **Sharded scope:** tensor-split execution through the Gateway is planning-only
  post-v1.0; the Phase 2 harness runs llama.cpp directly, not through the
  Gateway.
- **Hardening:** the five Phase 4 CI candidates are implemented in
  `.github/workflows/security-hardening.yml` (secret scanning/history, cert
  expiry, CRL/OCSP/internal-CA config, longer bounded fuzz, dependency
  vulnerability gate) with `scripts/` checks and local evidence; `make security`
  remains the license/fuzz/signing gate. Residual: production PKI/HSM, live
  revocation/coverage guidance, and reachability/container/license analysis are
  not implemented (see `docs/PHASE4_SECURITY.md` §8/§8.1).
- **Release state:** v1.0.2 (`816f71f`) and v1.0.3 (`6f42241`, the docs-only commit
  on top of the code/clean commit `7051614`) are signed/published, with manifest
  `dirty_tree: false`. The Helm fix `d38e21d` is included in v1.0.3 together
  with the `7051614` Helm check script fix.
- **v1.0.4 (cleanup wave, released):** the GUI routes, §8 hardening CI,
  toolchain/SBOM provenance, and arm64 qemu PASS are implemented; v1.0.4 is
  packaged/signed/tagged/published from commit `816c572` (VERSION 1.0.4;
  manifest `dirty_tree: false`, 9 signed artifacts, no private key) with the
  clean download verify PASS (13 assets, sha256sum -c OK,
  `sign_release.sh --verify-only` OK, manifest `1.0.4`/`816c572`/`false`/9
  signed artifacts). GitHub release URL:
  https://github.com/rwilliamspbg-ops/Mohawk-Fabric/releases/tag/v1.0.4

### Post-publication clean download verify

`v1.0.3` is tagged `v1.0.3` and published from `6f42241` (manifest
`dirty_tree: false`; code/clean commit `7051614`). The clean download verify
was run from the published GitHub release and passed.

Status: **PASS — clean download verified from the GitHub release.**
- Actual: 13 release assets downloaded to a clean directory; `sha256sum -c
  SHA256SUMS` all OK; `scripts/sign_release.sh --verify-only` exit 0 (9
  artifacts, version 1.0.3, commit `6f42241`, `dirty_tree: false`); no
  private key material.
- GitHub release URL: https://github.com/rwilliamspbg-ops/Mohawk-Fabric/releases/tag/v1.0.3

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