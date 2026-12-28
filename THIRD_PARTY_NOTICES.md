# Third-party notices

## Ghostlink (MIT)

- Upstream: `rwilliamspbg-ops/Ghostlink`
- Frozen SHA: `f024f9d61b48e072829fbd8b390f05b48a8df73b` (2026-12-23)
- License: MIT. Full text: `third_party/Ghostlink-LICENSE`.
- Imported:
  - `crates/ghostlink-core/` (manifest, LICENSE, README, `src/`, `tests/`)
  - `crates/ghost-link/` (manifest, LICENSE, README, `src/`, `tests/`)
  - `benches/*.rs`
- Local modification: added a crate-level `#![allow(deprecated)]` in
  `crates/ghost-link/src/main.rs` for the upstream rustls 0.23 builder API.
  No behavior change. Upstream should migrate to `builder_with_provider`.

## Sovereign-Mohawk-Proto (Apache-2.0)

- Upstream: `rwilliamspbg-ops/Sovereign-Mohawk-Proto`
- Import SHA: `3446834ca7d9be7d53ee20b56f16f8ee83b0d979` (2026-12-27)
- Mohawk-Nexus pins `460db76326623132de6f0f1307ea4792554f9182` for its
  integration tree; Phase 1 uses the newer upstream SHA because it contains
  the finite-input guards referenced by the MultiKrum contract.
- License: Apache-2.0. Full text: `third_party/Sovereign-Mohawk-Proto-LICENSE.md`.
- Imported: `internal/multikrum.go`, copied to
  `control-plane/internal/flagg/multikrum.go` with the package renamed from
  `internal` to `flagg`. Added `multikrum_test.go` and the
  `control-plane/federation.go` selector wrapper.
- Not imported: `internal/federation`, TPM/DP wiring, gRPC/real transport,
  Lean proofs, benchmarks, and the rest of the research tree.

## Not imported

- `SMIP-MWP` and `SMIP-MWP-Rust` are AGPL-3.0. They remain outside the core.
  The AF_XDP datapath belongs to the separate `mohawk-fabric-afxd` repository.
- No copyleft code is vendored, linked, or built into the core.