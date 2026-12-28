# Phase 1 import

Date: 2026-12-28

This phase imports the permissive engine and aggregation components recorded in
`docs/FREEZE.md`. It does not import the AGPL network stack.

## Imported

### Ghostlink engine (MIT)

- Upstream: `f024f9d61b48e072829fbd8b390f05b48a8df73b`
- `crates/ghostlink-core` — runtime primitives: planning, discovery, protocol,
  cluster, ring buffers, autotune, health, XDP probe, etc.
- `crates/ghost-link` — CLI/API runtime and inference engine.
- `benches/` — upstream benchmark targets.
- Change: crate-level `#![allow(deprecated)]` for the upstream rustls builder
  API; no behavior change.
- Runtime-state files from the upstream working tree (`api_key.txt`,
  `sessions.json`, `audit_log.jsonl`, `ghostlink.toml`, `.ghostlink/`) are not
  imported. `crates/ghost-link/.gitignore` enforces this boundary.

### Sovereign-Mohawk-Proto MultiKrum (Apache-2.0)

- Upstream: `3446834ca7d9be7d53ee20b56f16f8ee83b0d979`
- `internal/multikrum.go` — `MultiKrumSelect` and `MultiKrumAggregate` with
  finite-input guards.
- Copied to `control-plane/internal/flagg/multikrum.go`; package renamed to
  `flagg`.
- Added `control-plane/internal/flagg/multikrum_test.go` and
  `control-plane/federation.go` (`MultikrumSelector`).
- Mohawk-Nexus pins `460db76`; the newer upstream SHA is used because it adds
  the finite-input guards. The imported copy is pinned by this document and
  `THIRD_PARTY_NOTICES.md`.

## Verification at this phase

```sh
make verify
make lint
```

Expected/current results:

- Go: `go test ./...` passes, including `internal/flagg` and selector tests.
- Rust: `cargo test --workspace` passes, including Ghostlink core/engine tests.
- Contract: 5 examples, 7 hash-verified artifacts.
- Core license gate: no AGPL/Affero in source/manifests.
- Core builds and runs without the plugin.

## Deferred

- GUI, MCP/RAG servers, model download/launch scripts, and the full CLI surface.
- Proto `internal/federation` coordinator, TPM/DP wiring, gRPC/real transport,
  and Lean proof bundles.
- AF_XDP datapath implementation in the plugin repo.
- Core↔plugin Unix-socket integration test and installer.
- Full FL coordinator/training loop; Phase 1 provides the selection primitive
  and a thin selector seam, not a federated training run.

## Rollback

The Phase 0 tag `v0.1.0-scaffold` remains valid. Revert this import commit or
reset to the tag if the import regresses the build, tests, or license gate.