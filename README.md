# Mohawk Fabric

Verified local inference fabric. Product: **Mohawk Fabric**. Inference engine: **Ghostlink**.

Status: **Phase 0/1 scaffold**. This repository contains the product shell, the
v1.0 bridge contract, a Go control-plane stub, and the Rust core library/plan
model. It does not yet contain the full Ghostlink engine, React GUI, or FL
runtime; those are imported in Phase 1 after the freeze and license gate.

## What is here

- `bridge/` — canonical v1.0 contract, schema, version manifest, examples, and hash manifest.
- `control-plane/` — Go control-plane stub with health/version/FL/plugin status endpoints.
- `crates/mohawk-fabric-core/` — Rust core library: contract types, deterministic placement-plan validation, and the default `ggml-rpc` transport trait.
- `docs/` — architecture, licensing boundary, and product scope.
- `.github/workflows/ci.yml` — build/test/contract/license gate.

## What is deliberately not here

- No AGPL code in this repository. The AF_XDP datapath lives in the separate
  `mohawk-fabric-afxd` repository and is installed opt-in.
- No full engine/GUI/FL implementation yet. `SMIP-MWP` and `SMIP-MWP-Rust` are
  design references only, not vendored dependencies.
- No claim of production readiness. This is a scaffold with passing checks.

## Build and verify

```sh
make verify   # Go tests, Rust tests, contract hashes/schema/examples, core license gate
make lint     # clippy -D warnings, go vet, rustfmt check
```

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