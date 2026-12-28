# Mohawk Fabric

Verified local inference fabric. Product: **Mohawk Fabric**. Inference engine: **Ghostlink**.

Status: **Phase 1 import**. The Ghostlink engine crates and the Proto MultiKrum
selector are imported; the GUI, full FL coordinator, and AF_XDP datapath remain
deferred. This repository contains the product shell, the v1.0 bridge contract,
a Go control-plane stub, the Rust core library/plan model, and the imported
engine/aggregation code. It does not yet contain the full GUI or federated
training loop.

## What is here

- `bridge/` — canonical v1.0 contract, schema, version manifest, examples, and hash manifest.
- `control-plane/` — Go control-plane stub with health/version/FL/plugin status endpoints.
- `crates/mohawk-fabric-core/` — Rust core library: contract types, deterministic placement-plan validation, and the default `ggml-rpc` transport trait.
- `crates/ghostlink-core/`, `crates/ghost-link/` — imported Ghostlink 3.0.1 engine crates (MIT), frozen at `f024f9d`.
- `control-plane/internal/flagg/` — imported Sovereign-Mohawk-Proto MultiKrum (Apache-2.0), frozen at `3446834`.
- `docs/` — architecture, licensing boundary, freeze record, and Phase 1 import notes.
- `.github/workflows/ci.yml` — build/test/contract/license gate.

## What is deliberately not here

- No AGPL code in this repository. The AF_XDP datapath lives in the separate
  `mohawk-fabric-afxd` repository and is installed opt-in.
- No full engine/GUI/FL implementation yet. `SMIP-MWP` and `SMIP-MWP-Rust` are
  design references only, not vendored dependencies.
- No claim of production readiness. This is a scaffold with passing checks.

## Build and verify

```sh
make verify   # lint + Go tests, Rust tests, contract hashes/schema/examples, core license gate
make lint     # clippy -D warnings, go vet, rustfmt check
```

### Phase 2.1 two-node harness

`make two-node` runs the local loopback two-worker split-inference harness.
See [docs/PHASE2_TWO_NODE.md](docs/PHASE2_TWO_NODE.md). It is not part of
`make verify` because it requires a llama.cpp build with RPC support and a
GGUF.

### Phase 2.2 worker failover

`make failover` kills one RPC worker mid-generation and expects a clean
fallback/error. It is currently red: the raw llama.cpp coordinator aborts with
`SIGABRT` and the client gets an opaque reset. See the failover section in
`docs/PHASE2_TWO_NODE.md`.

Requirements: Rust stable, Go 1.22+ (local pin 1.27.2), Python 3.10+, `jsonschema`.

Run the control-plane stub:

```sh
cd control-plane && go run .
curl -s http://127.0.0.1:8080/health
curl -s http://127.0.0.1:8080/version
```

## License boundary

- **This repository (core):** Apache-2.0. See `LICENSE` and `LICENSES.md`.
- **Plugin:** AGPL-3.0, separate repository/release, optional install.
- The core build graph must contain zero AGPL code. CI enforces this.

See `docs/LICENSING.md` before reusing or redistributing anything.