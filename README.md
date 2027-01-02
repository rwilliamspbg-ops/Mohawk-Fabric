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

## Phase 3 external verification — 2026-12-31

A post-Phase-3 verification run under a hard **$10.00 Vast.ai** budget reproduced the
Byzantine/Sybil matrix and the fast invariant/DP/SecAgg suite on a rented RTX 4060 Ti.

- **Report:** [VERIFICATION_REPORT.md](verification/mohawk-phase3-verification-20261231-194442/VERIFICATION_REPORT.md)
- **Commit:** `1fe7f80cc338c0b0430e7e1526e3eb5955130f26` (code/test fix); branch `verify/phase3-vast-20261231`
- **Result:** full matrix **1440/1440 runs, 288/288 cells, 0 failures** (216.5 s, 12 workers); fast suite **78 passed, 2 deselected**; DP **7/7 modes**
- **Cost:** **$0.038** total (0.38% of the $10 cap); 0 instances left running; throwaway SSH key removed
- **Scope:** toy single-process CPU harness; no BFT/Sybil-resistance, WAN, production-DP, or formal security proof. See P13 / `CLAIM_BOUNDARY.md`.
- **Evidence:** [matrix_meta.json](verification/mohawk-phase3-verification-20261231-194442/results_p3_byz/matrix_meta.json), [summary.csv](verification/mohawk-phase3-verification-20261231-194442/results_p3_byz/summary.csv), [SHA256SUMS](verification/mohawk-phase3-verification-20261231-194442/SHA256SUMS)

## Status

**Current release: v1.0.5** (2026-12-29) — built, signed, tagged, and published.
The release commit `d866540a533b28438d6779139adf6b0a65636cc8` is packaged
(`dirty_tree: false`, 3 build artifacts) and signed with the pinned EC P-256 key
(fingerprint `B3:CB:33:04:B1:D5:07:B9:C7:09:52:EF:6A:C8:54:AC:AF:65:67:5A:C7:5C:A3:22:D2:3B:83:CB:90:E0:DF:D5`;
same key as v1.0.2–v1.0.4 and v1.0.0-rc.1). `release/1.0.5-signed/` contains 9
signed artifacts plus the manifest and public certificate — no private key.
Clean-download verify **PASS** (13 assets, `sha256sum -c` OK, `--verify-only`
OK, manifest `1.0.5`/`d866540`/`false`/9, no private key). GitHub release:
<https://github.com/rwilliamspbg-ops/Mohawk-Fabric/releases/tag/v1.0.5>
(id 502765035, non-prerelease, target `main`).

v1.0.5 is a patch: hardening CI fixes (PRs #10–#12), the `golang:1.27.2-bookworm`
pin in the `Dockerfile` and clean-room, and SBOM generation wired into CI
(`package.yml` `sbom` job; `ci.yml` verify runs `make sbom sbom-check`). Scope is
unchanged: Apache-2.0 core + optional separate AGPL AF_XDP plugin + FL Beta
(tiny/LoRA, 2–3 LAN clients). See [docs/RELEASE_NOTES_v1.0.5.md](docs/RELEASE_NOTES_v1.0.5.md).
Previous releases: v1.0.4 (`816c572`), v1.0.3 (`6f42241`), v1.0.2 (`816f71f`),
v1.0.0-rc.1, v1.0.0 — all signed/published on their release commits.

## 60-second walkthrough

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
placement, failover, authz, and parity have local verification evidence. FL
Beta's full real gate passes (6/6 scenarios, 233 real-gate PASS lines / 205 harness assertions); it is
accepted for its Beta scope. Throughput, latency, WAN, and production-readiness
claims are not made from tiny loopback runs or warmed builds.

### At a glance

| Layer | What it is | Status |
| --- | --- | --- |
| Core | Apache-2.0 product shell, contract, Go control plane (`:8080`), Rust core/plan model | Implemented; `make verify` green |
| Gateway | API-key auth, routing, audit, metrics, node registry, deterministic placement, OpenAI-compatible API (`:8000`) | Implemented; `make test-gateway` (fake worker) and `make gateway-e2e-real` (real GGUF via bridge adapter) |
| Inference engine | Ghostlink (MIT), imported at `f024f9d`; llama.cpp/ggml-rpc runtime | Integrated for Phase 2 harnesses |
| Workers | External RPC-enabled llama.cpp workers / ggml-rpc | Used by Phase 2 harnesses; not built by this repo |
| Plugin | AF_XDP datapath, AGPL-3.0, separate repository/process, optional | Separate; not required by core |
| FL Beta | Full real gate PASS (6/6 scenarios, 233 PASS lines; 205 harness assertions) + 2D orchestration 14/14 | **Accepted (Beta scope)**; remote/mTLS/WAN/plugin/full-model out of scope |
| Packaging / install | `install.sh`, Docker/Compose, K8s/Helm, release artifacts, clean-room script | Implemented; clean-room PASS (0 failures/0 skips); package-check/gateway-smoke/docker-smoke green |
| Security / supply chain | mTLS package/wiring, SBOM, fuzz, signing/verify, rotation docs, hardening CI | Implemented; `make security` green; hardening workflow success (5 jobs incl. fuzz-long); SBOM 5 files/1,162 components; Go 1.27.2 pin; v1.0.5 signed/published (`d866540`, manifest `dirty_tree: false`, 9 artifacts, no private key) |
| SDKs | Go/Rust/Python/TypeScript thin clients + conformance | Implemented; `make sdk-conformance` 9/9 mock |
| GUI | Operator dashboard (`gui/`) | Implemented; `make test-gui` 10/10; live proxy 51/51 incl. `/api/jobs` and `/api/federation/rounds/latest`; see `gui/README.md` and `docs/API.md` |

---

## What is verified

These are functional gates, not benchmarks. The tiny model and loopback/network
setup prove wiring and invariants; they do not establish throughput, latency,
scale, or production readiness.

| Area | Result | Evidence |
| --- | --- | --- |
| CI / core checks | Green | `make verify` (lint, Go/Rust tests, contract hashes/schema/examples, core license gate) |
| 2-node split inference | PASS | `make two-node`: two RPC workers, 7 layers split 4/3, real layer/buffer logs, HTTP 200, expected content/usage; rerun 2026-12-29 with `stories15M-q4_0` (log `/tmp/two-node-run.log`) |
| Cross-LAN split inference (direct RPC) | PASS | B coordinator 10.0.0.29 -> A/WSL workers via A relay 10.0.0.87:5600/5601; layers 4/3; both endpoints model/KV buffers; content == full baseline; 2026-12-29; see `docs/lan-split/` |
| Worker failover | PASS default (supervisor) | `make failover`: in-flight 503 `rpc_failover`, worker/coordinator replacement, follow-up 200; 3/3. Raw coordinator SIGABRT remains exit 1 by design via `--mode raw` |
| API-key authz | PASS | `make authz`: missing/wrong key 401, correct key 200, `/health` public 200 in this build; 3/3 |
| Single-node parity | PASS | `make parity` `--trials 3`: identical model id/content/usage, genuine split evidence |
| Phase 2 gate | PASS | `make phase2` (failover + authz + parity) rerun 2026-12-29 on loopback CPU: failover/authz PASS, parity 3/3 trials (model id, exact content, usage, genuine two-worker RPC split, same build); `stories15M-q4_0.gguf`, llama.cpp 1.1.1-dev (7f6ead1). Loopback/CPU only, not hardware/GPU/LAN/latency/throughput |
| FL Beta | Full real gate PASS (6/6, 233 PASS lines / 205 harness assertions, 0 failed/notes/unverified) + 2D 14/14, 0 failed, 2 notes | Real HF/PEFT trainer -> Go coordinator -> merged adapter -> GGUF -> llama.cpp engine; restart/auth/signature/tamper/negatives; rerun 2027-01-02 |
| Gateway control plane | PASS (integration) | `make test-gateway`: 401 auth, routing/OpenAI shape, deterministic placement, fail-closed 503/no in-flight retry, failover to healthy replica, streaming `[DONE]`, audit redaction, metrics, admin key, federation/plugin status, no-workers/capacity, `/ready` |
| Packaging / clean-room | PASS | `make package-check`, `make gateway-smoke`, `make docker-smoke`; `make cleanroom` 0 failures/0 skips; install from tarball/source, Docker, K8s dry-run, Helm template |
| Security / supply chain | PASS | `make security`: license self-test + 176-file gate, SBOM 5 files/1,162 components (521 core, 2 Go, 520 Rust), mTLS positive + 3 negatives, Go fuzz, Rust bounded harness; v1.0.5 signed/published (`d866540`, manifest `dirty_tree: false`, 9 artifacts, no private key); hardening workflow success (5 jobs); actionlint clean |
| SDK conformance | PASS (9/9 mock) | `make sdk-conformance`: Python 6/6, Go 6/6, Rust 6/6, TS 6/6 (plus negatives/integration); `make sdk-conformance-live` 24/24 |
| GUI | PASS (10/10) | `make test-gui`: dashboard, asset/endpoint wiring, public endpoints, auth both headers, nodes, optional plugin, federation + FL round, jobs, audit limit, unknown 404; live proxy 51/51; client fallback 28/28 / 40/40 |
| Gateway E2E | PASS | `bash scripts/gateway_e2e.sh`: built CP+Gateway+stub worker; auth/OpenAI/streaming/audit/metrics/federation; worker loss -> fail-closed 502/503 + Retry-After, no in-flight retry |
| arm64 (qemu) | PASS | `make test-arm64-qemu` with the v1.0.5 signed arm64 tarball (qemu-aarch64-static 8.2.2 from the noble `qemu-user-static` .deb): `/health` 200, `/ready` 200, full chat completion with usage. Native hardware not run |

Phase 2 details and caveats live in
[docs/PHASE2_TWO_NODE.md](docs/PHASE2_TWO_NODE.md),
[docs/PHASE2_FAILOVER.md](docs/PHASE2_FAILOVER.md),
[docs/PHASE2_AUTHZ.md](docs/PHASE2_AUTHZ.md), and
[docs/PHASE2_PARITY.md](docs/PHASE2_PARITY.md).

### Fed-Eval harness (`experiments/fed_eval/`)

This is a separate toy single-process FL/security harness, not the product FL
Beta and not a production WAN/DP/aggregation deployment claim. Current harness
status:

- **P0** — CI gates, a bounded secure-vs-plain residual, and a single
  `CLAIM_BOUNDARY.md`; no real SecAgg/formal DP.
- **P1** — `--secagg-mode=native_secagg` single-process X25519/HKDF pairwise-mask
  skeleton with abort-and-retry dropout; `toy` remains the baseline/default;
  Flower SecAgg+ integration is blocked in `flwr` 1.47.0 and `flower_secagg`
  raises.
- **P2** — `--dp-mode=dp-sgd` real per-example clipped-sum DP-SGD with Poisson
  sampling and integer-order sampled-Gaussian RDP; `update-noise` is
  non-accounting; the 63-run matrix defaults to `none`.
- **Phase 3** — Byzantine/Sybil matrix implemented and pushed (not merged):
  separate `--byzantine-f` / `--sybil-identities` (Sybil = extra cloned
  Byzantine IDs, not honest clients), FedAvg/Multi-Krum/Coordinate Median/
  Trimmed Mean/FedNova registry, label-flip/scale/sign-flip/Gaussian/ALIE
  attacks, and a 1,440-run/288-cell matrix with 0 failures. Toy single-process
  only; no BFT/Sybil-resistance/production/WAN/DP guarantee.

Details: [`experiments/fed_eval/README.md`](experiments/fed_eval/README.md),
[P13_BYZANTINE_SYBIL.md](experiments/fed_eval/P13_BYZANTINE_SYBIL.md),
[P10_DP_ACCOUNTANT_WAN.md](experiments/fed_eval/P10_DP_ACCOUNTANT_WAN.md),
[P11_SECURE_AGGREGATION.md](experiments/fed_eval/P11_SECURE_AGGREGATION.md),
[P2_DP_SGD.md](experiments/fed_eval/P2_DP_SGD.md), and
[CLAIM_BOUNDARY.md](experiments/fed_eval/CLAIM_BOUNDARY.md).

> **Rerun note.** Phase 2 (`make phase2`) was rerun 2026-12-29 on the environment
> described above (loopback CPU; the FL gate uses `/tmp/flvenv312` and the CPU
> llama.cpp build). The FL Beta full real gate was rerun 2027-01-02 (6/6,
> 233 PASS lines / 205 harness assertions) with the same loopback/CPU setup. The Gateway, packaging,
> security, SDK, GUI, mTLS, and arm64-qemu gates were rerun on 2026-12-29 with
> the commands shown in
> [docs/V1_0_RELEASE_READINESS.md](docs/V1_0_RELEASE_READINESS.md);
> clean-room is 0 failures/0 skips. These are functional gates, not benchmarks.

> **Failover caveat.** The supervisor/gateway is a loopback harness boundary,
> not Ghostlink's production control plane. The raw llama.cpp coordinator still
> aborts with `SIGABRT` when a worker dies mid-request; `--mode raw` preserves
> that red demonstration. The supervisor returns a clear 503, replaces the
> worker/coordinator, and serves a follow-up request; the in-flight request is
> not silently retried.

> **Authz caveat.** This llama.cpp build leaves `/health` public (`200
> {"status":"ok"}` without a key). The test treats `/health` as a liveness
> probe and documents that behavior; it is not an auth oracle.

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

See [docs/PHASE3_FL_CONTRACT.md](docs/PHASE3_FL_CONTRACT.md),
[docs/PHASE3_FL_BETA.md](docs/PHASE3_FL_BETA.md), and
[docs/PHASE3_FL_REAL_CONTRACT.md](docs/PHASE3_FL_REAL_CONTRACT.md).

---

## Phases

| Phase | Scope | Status |
| --- | --- | --- |
| 0 | License sign-off, freeze SHAs, inventory, baseline CI | Complete |
| 1 | Import Ghostlink/Proto, core/contract/CI, plugin boundary | Complete for import/contract |
| 2 | 2-node split, failover, authz, single-node parity | Verified by separate gate; not in default CI |
| 3 | FL Beta acceptance; plugin optional and measured | Full real gate PASS; Beta accepted (Beta scope); real env setup reproducible/committed |
| 4 | mTLS, focused Lean proofs, fuzzing, SBOM, signed releases, hardening CI | Complete for v1.0.0–v1.0.5: mTLS wired and e2e-tested, SBOM, fuzz, signing/verify, hardening CI (5 jobs); v1.0.5 released (`d866540`, manifest `dirty_tree: false`, 9 artifacts, no private key); Lean proofs not started |
| 5 | Clean-room install and v1.0.x | v1.0.0–v1.0.5: install.sh, Docker/Compose, K8s/Helm, signed release artifacts, clean-room PASS |

```mermaid
flowchart LR
  P0["Phase 0<br/>freeze / licenses"] --> P1["Phase 1<br/>import / contract"]
  P1 --> P2["Phase 2<br/>split / failover / authz / parity"]
  P2 --> P3["Phase 3<br/>FL Beta acceptance"]
  P3 --> P4["Phase 4<br/>mTLS / proofs / fuzz / SBOM"]
  P4 --> P5["Phase 5<br/>clean-room / v1.0.x"]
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
| `release/` | Build output for v1.0.0–v1.0.5 artifacts (gitignored; not source) |
| `crates/mohawk-fabric-core/` | Rust core library: contract types, deterministic placement-plan validation, transport trait |
| `crates/ghostlink-core/`, `crates/ghost-link/` | Imported Ghostlink engine crates (MIT), pinned at `f024f9d` |
| `control-plane/internal/flagg/` | Imported Sovereign-Mohawk-Proto MultiKrum (Apache-2.0), pinned at `3446834` |
| `scripts/` | Phase 2/FL harnesses, contract/license/SBOM/signing/cert/fuzz-corpus checks, FL env build/check, Gateway E2E |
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

### Cross-LAN split inference (direct llama.cpp RPC, not the Gateway)

This runs a direct llama.cpp tensor split with the coordinator on one host and
two `ggml-rpc-server` workers on another, reached through an A-side TCP relay
when the workers are in WSL (whose loopback is not routable from the coordinator).
It does not use the Mohawk Fabric Gateway/control plane/contract and makes no
claim about them.

Recorded topology: coordinator on B (Linux, 10.0.0.29) with
`--rpc 10.0.0.87:5600,5601`; an A-side Windows TCP relay forwards those ports
to WSL Ubuntu on 127.0.0.1:5555/5556; tensor split `4,3,0` (4 layers on one RPC
device, 3 on the other, 0 local). The harness verifies both endpoints carry
model/KV buffers, two RPC devices receive layers, and the chat content matches
a full-model baseline on B. It also runs a loopback control for comparison.

```sh
# On A/WSL: two ggml-rpc-server workers on 127.0.0.1:5555/5556 (same build/libs/model)
# On A/Windows: A-side TCP relay 10.0.0.87:5600 -> 127.0.0.1:5555, 5601 -> 5556
python3 relay.py 0.0.0.0 5600 127.0.0.1 5555 relay-5600.log
python3 relay.py 0.0.0.0 5601 127.0.0.1 5556 relay-5601.log

# On B:
python3 scripts/two_node_lan.py \
  --model ~/Ghostlink/models/stories15M-q4_0.gguf \
  --llama-server ~/.local/llama/src/build/bin/llama-server \
  --rpc-server ~/.local/llama/src/build/bin/ggml-rpc-server \
  --tensor-split 4,3,0 --ctx-size 128 \
  --coordinator-host 10.0.0.29 \
  --rpc-host 10.0.0.87 --rpc-ports 5600,5601 \
  --compare-baseline --loopback-control --trials 3 \
  --require-non-loopback --log-dir /tmp/mf-lan-logs \
  --json-out /tmp/mf-lan-results.json
```

Recorded 2026-12-29: PASS, layers RPC0=4/RPC1=3, both endpoints have non-zero
model/KV buffers, content identical to the full-model baseline. Median of 3
after warm-up: LAN 1585 ms / 10.09 tok/s; full baseline on B 26.1 ms /
612.81 tok/s; loopback split 44.8 ms / 357.53 tok/s. The cross-LAN number is
~61x the baseline and ~35x loopback for this 24M-param model because the
measured B↔A RTT (11-19 ms) dominates per-token RPC round trips; this is a
correctness/topology result, not a throughput claim. See
[`docs/lan-split/`](docs/lan-split/) for the topology, exact commands, raw
logs, results JSON, and limitations (direct llama.cpp RPC only, no Gateway,
plain TCP, CPU-only, log label quirk).

Run the FL Beta gates (separate from default `make verify`/CI; the full real
gate needs an HF/PEFT Python environment and a llama.cpp checkout):

```sh
make fl-beta          # fast 2D orchestration harness (14/14, 0 failed, 2 notes)
make fl-beta-full     # full real gate: HF/PEFT trainer + Go coordinator + llama.cpp engine
```

For a reproducible real env, run `make fl-real-env` (creates `.venv-fl` and
installs `requirements-fl.txt`) and `make fl-llama-build` (pinned llama.cpp
commit `7f6ead1`, builds `build/bin/llama-server` + `convert_lora_to_gguf.py`),
then verify with `make fl-real-env-check` (FL python deps + llama build +
fixture). `make fl-beta-full` defaults to `/tmp/flvenv312/bin/python` and
`/home/ryan/.local/llama/src` when present; for a portable setup set
`FL_REAL_PYTHON`/`FL_REAL_LLAMA_SRC`. The real gate is intentionally outside
the default verify/CI because those external prerequisites are not part of the
hosted default job.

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
make test-gui          # dashboard 10-check smoke (mock + live proxy 51/51, fallback 28/28 & 40/40)
make sdk-conformance  # Go/Rust/Python/TS contract + Gateway-subset conformance
make security         # license self-test, SBOM, mTLS, fuzz, signing dry-run
make package-check    # verify release/1.0.5 layout, checksums, Gateway smoke
make docker-smoke     # Docker build/smoke: control plane + Gateway + mock worker
make cleanroom        # full Phase 5 clean-room (Docker/K8s/Helm when available)
make fl-real-env-check # FL real-env prerequisites (venv + llama build + fixture)
```

---

## FL Beta acceptance

FL Beta is accepted only when the full path works: thin trainer over an existing
fine-tuning runtime, data-local clients, digest-verified updates, a tested
aggregation strategy, a verifiable published adapter/delta, and the real engine
loading/running it on small models/LoRA adapters with 2–3 LAN clients.

Current status:

- **Design/contract:** [PHASE3_FL_CONTRACT.md](docs/PHASE3_FL_CONTRACT.md),
  [PHASE3_FL_REAL_CONTRACT.md](docs/PHASE3_FL_REAL_CONTRACT.md), and
  [PHASE3_FL_BETA.md](docs/PHASE3_FL_BETA.md) define the internal/real API,
  artifact/digest/signature rules, strategies, persistence, auth/transport
  boundary, and acceptance scenarios.
- **Full real gate:** PASS **6/6 scenarios, 233 PASS lines / 205 harness assertions,
  0 failed/notes/unverified** — real-1 FedAvg 46, real-2 median/outlier 39,
  real-3 MultiKrum 43, real-4 determinism 10, real-5 restart/auth/metrics/tamper
  23, real-6 negatives 44 (205 scenario checks). The 233 `[PASS]` lines include
  205 harness assertions plus preflight/probe/engine evidence; the fast 2D
  harness (14/14, 2 notes) is separate and reruns as 14/14. It uses the real HF Transformers+PEFT trainer (shared frozen A, B-only
  updates), the Go coordinator (A/B, HMAC signature/key_id, durable state, bearer
  auth, metrics, tamper), merged adapter -> GGUF LoRA -> llama.cpp `/completion`
  HTTP 200, restart/survive, 401s, metrics, and fail-closed negatives. The fast
  2D harness remains **14/14, 0 failed, 2 notes**.
- **Accepted (Beta scope):** tiny 1-layer Llama, one shared-A LoRA, 2–3 LAN
  clients (5-client MultiKrum robustness), localhost/token/optional TLS. No
  full-model training, pre-training, production WAN, plugin requirement, or
  remote mTLS is claimed.
- **Not in default CI/verify:** `make fl-beta-full` needs the external HF/PEFT
  environment and llama.cpp checkout; it is a separate first-class gate with
  documented prerequisites, not folded into the default hosted job. The real env
  setup is reproducible/committed (`make fl-real-env`, `make fl-llama-build`,
  `make fl-real-env-check`, `docs/PHASE3_FL_REAL_CONTRACT.md` §6).

The full gate is `make fl-beta-full` (2D + real); `make fl-beta` is the fast
2D gate. If the Beta scope criteria are not met, it stays research/off and
v1.0 ships inference-only. No throughput or learning-quality numbers are claimed
by the tiny/loopback runs.

### Controlled WAN/BFT matrix — 2027-01-02 (toy harness, one host)

This is a separate controlled experiment, not a production WAN/BFT deployment.
It uses `run_wan_bft.py`: 20 clients, f=7 (35.0%), sybil=0, 4 aggregators
(fedavg, multi-krum, coordinate-median, trimmed-mean), 6 attacks, 3 seeds,
5 rounds, lr=0.01, 30 ms RTT, 1% frame loss, 21 processes on one host.
The 8-round convergence run uses lr=0.001 and 0% loss, same 20/f=7 topology.

- **FL Beta 2D:** 14/14 PASS, 0 failed, 2 notes.
- **WAN/BFT 35% matrix:** **72/72 OK** (24 aggregator/attack cells × 3 seeds)
  after one transient flaky `trimmed-mean/gaussian/seed43` rerun. Final MSE is
  high and not converged at lr=0.01/5 rounds, so use the 8-round run for
  convergence claims.
- **8-round convergence:** **8/8 OK**, monotonic curves for all aggregators/
  attacks; final MSE 18.61–20.79. Label-flip deltas: fedavg +2.093,
  coordinate-median +1.857, trimmed-mean +1.862, multi-krum +0.720.
- 5-round label-flip deltas: fedavg +2.328, coordinate-median +2.339,
  trimmed-mean +2.316, multi-krum -0.366. ALIE deltas: fedavg +0.380,
  multi-krum +0.026, coordinate-median +0.397, trimmed-mean +0.403.
  Gaussian is ~neutral for all aggregators. Scale/sign-flip have negative
  deltas for every aggregator in this toy setup (training/attack artifact,
  not a claim that they help).
- MultiKrum selects 13/20 and keeps 4 Byzantine in for none/label-flip/
  gaussian/alie; it is outside its f<n/3 guarantee at 7/20. Median/trimmed-mean
  use all 20 clients (Byz=7 is expected; robustness comes from the statistic).
- Throughput: mean 3.272 Mbps per round, p95 4.478; mean run 26.7 s;
  16,634 sent / 147 dropped frames. Retries/ack-timeout counters are nonzero
  from a flaky stop-and-wait link; all final runs succeeded.
- Limits: toy 32-dim MLP, one host, app-level Link, not multi-region/production
  BFT; the real HF/PEFT Llama FL Beta gate was run 2027-01-02 (6/6,
  233 PASS lines / 205 harness assertions) on the tiny 1-layer fixture; the
  5-round WAN matrix is not a converged training claim.
- Artifacts: [`WAN_FL_BETA_RESULTS_20270102.md`](WAN_FL_BETA_RESULTS_20270102.md),
  `experiments/fed_eval/results_wan35_20270102_final/` (72/72),
  `experiments/fed_eval/results_wan35_convergence8_noloss_20270102/` (8/8),
  `experiments/fed_eval/results_fl_beta_2d_20270102/`,
  `experiments/fed_eval/results_fl_beta_real_20270102/` (log, summary, engine
  GGUF), `SHA256SUMS`.

---

## Security and licensing

### License boundary

- **This repository (core):** Apache-2.0. See [LICENSE](LICENSE) and
  [LICENSES.md](LICENSES.md).
- **Imported Ghostlink:** MIT, upstream `f024f9d`, notices preserved.
- **Imported MultiKrum:** Apache-2.0, upstream `3446834`, notices preserved.
- **AF_XDP plugin:** AGPL-3.0-or-later, separate repository/release/process,
  optional install. This repo contains no AGPL code and must not link/vendor it.

CI enforces the core no-AGPL gate. Review `THIRD_PARTY_NOTICES.md` and `NOTICE`
before redistributing. SBOM, mTLS (wired into both listeners and e2e-tested),
fuzzing, and a signing/verify path are implemented (`make security`); v1.0.5 is
signed/published from `d866540` (manifest `dirty_tree: false`, 9 artifacts, no
private key), including the post-v1.0.2 Helm Gateway fix `d38e21d`. The signing
key is the same pinned EC P-256 key (fingerprint
`B3:CB:33:04:...:DF:D5`) as v1.0.2–v1.0.4 and v1.0.0-rc.1. Lean proofs are not
started. See [docs/PHASE4_SECURITY.md](docs/PHASE4_SECURITY.md).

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
signing/verify path; Lean proofs are not started. v1.0.5 is signed/published
from `d866540` (manifest `dirty_tree: false`, 9 artifacts, no private key).

---

## Non-goals and limits

- No production WAN, full-model FL, pre-training, or production-readiness claim.
- The plugin is optional; the core must not require it.
- No merged core/plugin binary; no static/`dlopen`/Go-plugin coupling.
- No clean-room claims from warmed builds; upstream inputs are pinned/frozen.
- No throughput/latency numbers carried across models, hardware, or domains.
  Phase 2 numbers are functional loopback/CI evidence, not benchmarks.
- v1.0.5 is released (signed/published from `d866540`, manifest
  `dirty_tree: false`, 9 artifacts), but the repository is not a finished
  production release: the control plane/Gateway, packaging, security hooks, and
  SDKs are implemented and tested with fake/mock workers. Real llama.cpp
  inference is demonstrated through the Gateway with a real GGUF via a bridge
  adapter (`make gateway-e2e-real`), but production WAN, full-model FL, native
  arm64 hardware (qemu-user only), and a production security audit are not
  claimed.

### Remaining risks

- **Native arm64 hardware:** arm64 binaries execute only under qemu-user
  (`make test-arm64-qemu`, PASS 2026-12-29 with the v1.0.5 signed arm64 tarball,
  exit 0; `/health` 200, `/ready` 200, full chat completion with usage).
  `qemu-user-static` has no candidate in Ubuntu 26.04, so the gate used the noble
  `qemu-user-static` .deb (qemu-aarch64-static 8.2.2) extracted without
  installing. Native hardware is not run and not claimed.
- **Toolchain/SBOM depth:** CI (`ci.yml`, `package.yml`) and `.tool-versions`
  pin Go 1.27.2; the host default 1.26.8 still builds via `GOTOOLCHAIN=auto`.
  SBOM generation includes built-binary provenance (`scripts/sbom.py binary`:
  SHA-256/512, Go version, build flags, VCS revision) and image SBOMs
  (`scripts/sbom.py image`: pinned syft 1.19.0 inventory of image
  packages/binaries plus image digest). SBOM generation is wired into CI:
  `package.yml` has a `sbom` job (pinned `golang:1.27.2-bookworm` base,
  binary/image SBOMs, `make sbom-check`); `ci.yml` runs
  `make sbom sbom-check` on every PR. The Dockerfile and `deploy/cleanroom.py`
  both pin `golang:1.27.2-bookworm`. Neither SBOM is a vulnerability scan
  (grype remains separate).
- **Real GGUF/FL prerequisites:** the full real FL Beta gate was rerun
  2027-01-02 on loopback CPU (6/6, 233 PASS lines / 205 harness assertions;
  `/tmp/flvenv312` + CPU llama.cpp build), and Phase 2 was rerun 2026-12-29
  (`stories15M-q4_0.gguf`, llama.cpp 1.1.1-dev). The FL real env setup
  is reproducible/committed (`make fl-real-env`, `make fl-llama-build` pinned to
  `7f6ead1`, `make fl-real-env-check`); `/tmp` is tmpfs and can be pressured,
  so a clean host uses the committed setup. Full Phase 2 (`make phase2`) was
  rerun 2026-12-29: failover/authz PASS, parity 3/3 trials. Loopback/CPU only —
  not a hardware/GPU/LAN/latency/throughput test; native arm64 hardware is not
  run (qemu-user only).
- **GUI routes (resolved):** `/api/jobs` (admin-gated, audit-derived/completed-only,
  limit/cap, no fabrication) and `/api/federation/rounds/latest` (client-key-only,
  coordinator status or explicit `round:null` + reason, 503 `federation_unavailable`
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
- **Release state:** v1.0.5 (`d866540`, the release commit; manifest
  `dirty_tree: false`, 9 artifacts, no private key) and the prior v1.0.4
  (`816c572`), v1.0.3 (`6f42241`), and v1.0.2 (`816f71f`) are signed/published.
  The Helm fix `d38e21d` is included in v1.0.3 with the `7051614` Helm check
  script fix.

### Post-publication clean download verify

v1.0.5 is tagged `v1.0.5` and published from `d866540` (manifest
`dirty_tree: false`; 9 signed artifacts, no private key). The clean download
verify was run from the published GitHub release and passed.

Status: **PASS — clean download verified from the GitHub release.**

- 13 release assets downloaded to a clean directory; `sha256sum -c SHA256SUMS`
  all OK; `scripts/sign_release.sh --verify-only` exit 0 (9 signed artifacts,
  version 1.0.5, commit `d866540a533b28438d6779139adf6b0a65636cc8`,
  `dirty_tree: false`, 3 build artifacts); no private key material.
- GitHub release URL:
  https://github.com/rwilliamspbg-ops/Mohawk-Fabric/releases/tag/v1.0.5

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