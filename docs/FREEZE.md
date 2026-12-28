# Phase 0 freeze

Date: 2026-12-28

This freeze precedes the Phase 1 import. The product repositories are tagged and
pushed; upstream inputs are pinned at exact SHAs and are not modified.

## Product repositories

| Repo | Tag | Commit | Notes |
|---|---|---|---|
| `rwilliamspbg-ops/Mohawk-Fabric` | `v0.1.0-scaffold` | `1365507ee874c0b53f03d08eee5df4a5d86f1c46` | Apache-2.0 core scaffold |
| `rwilliamspbg-ops/mohawk-fabric-afxd` | `v0.1.0-scaffold` | `6a82fff9b274ec9b87ce96433503caad61ac2a6d` | AGPL-3.0 plugin scaffold |

Both tags were pushed after the initial commits. The plugin remains a separate
repository/build graph; no AGPL code is in the core.

## Upstream inputs

| Input | SHA | Date | License | Phase 1 action |
|---|---|---|---|---|
| Ghostlink | `f024f9d61b48e072829fbd8b390f05b48a8df73b` | 2026-12-23 | MIT | Import `crates/ghostlink-core` and `crates/ghost-link` |
| Sovereign-Mohawk-Proto | `3446834ca7d9be7d53ee20b56f16f8ee83b0d979` (upstream HEAD); Mohawk-Nexus pins `460db76326623132de6f0f1307ea4792554f9182` | 2026-12-27 | Apache-2.0 | Import the MultiKrum selector/aggregator with finite-input guards |
| Mohawk-Nexus (integration root) | `24dda18d426fc8a82614dba4c498cfc19a9f667d` | 2026-12-27 | Mixed | Reference only; not imported |
| SMIP-MWP | `b99e31e1cf130cd2b867e6b41e19dbd4031ac72a` | 2026-12-10 | AGPL-3.0 | Not imported |
| SMIP-MWP-Rust | `44390193be477f0b403337e04ea839a1d60ed874` | 2026-12-10 | AGPL-3.0 | Plugin source reference only; not imported |

The Proto pinned SHA is the SHA recorded by Mohawk-Nexus. The upstream `main`
HEAD has moved since; this freeze uses the pinned SHA for reproducibility.

## Baselines at freeze

- Mohawk-Fabric scaffold: `make verify` and `make lint` pass.
- `mohawk-fabric-afxd` scaffold: `cargo test --all-targets --all-features` and
  `cargo clippy --all-targets --all-features -- -D warnings` pass.
- Ghostlink: `cargo test --workspace` passes at `f024f9d`.
- Sovereign-Mohawk-Proto: `go test ./internal` passes at `460db76`.

These results are the baseline for the Phase 1 diff. Any regression in the
imported code must be explained or reverted.

## Import boundary for Phase 1

In:

- Ghostlink `ghostlink-core` and `ghost-link` crates, including their
  manifests, READMEs, licenses, sources, tests, and benchmark targets.
- Proto `internal/multikrum.go` (self-contained MultiKrum select/aggregate),
  imported as a Go package with attribution.

Deferred to later phases:

- GUI, Python MCP/RAG servers, model download/launch scripts, and the full
  Ghostlink CLI surface beyond the imported crates.
- Proto `internal/federation` coordinator, TPM/DP wiring, gRPC/real transport,
  and Lean proof bundles.
- AGPL AF_XDP datapath implementation.
- Core↔plugin Unix-socket integration test and installer.

No code from `SMIP-MWP` or `SMIP-MWP-Rust` is imported into the core.