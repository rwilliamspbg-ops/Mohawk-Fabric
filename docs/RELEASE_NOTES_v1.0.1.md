# Mohawk Fabric v1.0.1 — 2026-12-29

**Summary.** Patch release on top of v1.0.0: fixes the `/v1/models` zero
`created` timestamp that the Rust SDK rejected, and includes the post-release
live SDK conformance and arm64 qemu validation tooling in the tree. Core scope
is unchanged (Apache-2.0 core; optional separate AGPL-3.0 AF_XDP plugin; FL Beta
only: tiny/LoRA, 2–3 LAN clients; sharded plans are planning-only).

## Fixes

- **`/v1/models` zero `created` timestamp (the v1.0.1 fix).** Models loaded
  without `created_at` previously emitted `created: -62135596800` (Go zero
  time), which the Rust SDK's `u64` parser rejected, making the model
  invisible to that SDK. The Gateway now defaults a zero `created_at` to the
  load time and emits a positive Unix timestamp. Regression test:
  `TestOpenAIModelsZeroCreatedUsesNow`; `make test-gateway` passes. v1.0.0
  artifacts predate this fix; v1.0.1 includes it.

## Also in this release (post-release tooling/validation)

- `make sdk-conformance-live`: all four SDK suites (manifest, examples,
  negatives, integration) run against a real control plane + Gateway + mock
  worker built from source. 24/24 core integration checks (6/6 per SDK) on
  2026-12-29; the mock suite remains 9/9. Live mode covers the core
  integration path; mock-only fault injection (503/no-retry, optional 404s)
  stays in the mock suite, and Gateway fail-closed is covered by
  `make gateway-e2e-real`.
- `make test-arm64-qemu`: released-style arm64 control plane + Gateway binaries
  executed under qemu-user (`/ready` 200, full chat completion). Native arm64
  hardware was not run.
- Docs: readiness report and release notes updated for v1.0.1; v1.0.0 remains
  the prior published release.

## Artifacts and signing

Signed bundle: `release/1.0.1-signed` (9 artifacts: three tarballs, `SHA256SUMS`
+ signature, `packaging-manifest.json` + signature, and `signing.crt`), signed
with the persistent pinned EC P-256 key (certificate fingerprint
`B3:CB:33:04:...:DF:D5`, same key as v1.0.0) and verified with
`--verify-only` (no private key material). The v1.0.1 commit is recorded in the
bundle's manifest with `dirty_tree: false`. The v1.0.0 bundle remains available;
its tarballs predate the `/v1/models` fix. GitHub release v1.0.1 is attached
to the signed commit; `SHA256SUMS` in the bundle is authoritative for hashes.

## Verification evidence (2026-12-29)

| Gate | Result |
|---|---|
| `make verify` | exit 0 (license gate 170 files, Go/Rust tests, contract checks) |
| `make test-gateway` | exit 0, including `TestOpenAIModelsZeroCreatedUsesNow` |
| `make gateway-e2e-real` | exit 0 (real GGUF inference, streaming, fail-closed worker loss) |
| `make test-mtls-e2e` | exit 0 (valid client cert, CP rejects without cert, Gateway→CP mTLS, fail-closed startup) |
| `make test-gui` | exit 0 (10 checks) |
| `make sdk-conformance` (mock) | exit 0, 9/9 |
| `make sdk-conformance-live` | exit 0, 24/24 core integration checks (6/6 per SDK) |
| `make cleanroom` | exit 0, 0 failures/skips (1.0.1 artifacts) |
| `make security` | exit 0 (targets complete; dry-run signing unless `RELEASE_DRY_RUN=0`) |
| `make package-check` / sign / `--verify-only` | run on the clean release commit; 9 artifacts, no private key |

## Scope / non-claims

Same as v1.0.0: no production WAN, full-model FL, sharded-execution, or
clean-tag claim beyond the signed v1.0.0/v1.0.1 artifacts. Arm64 execution is
qemu-user, not native hardware; live SDK conformance covers the core
integration path, not mock-only fault injection; Helm Gateway coverage,
native arm64 hardware, and SBOM/toolchain depth remain deferred/post-v1.0.

## Upgrade / rollback

Replace v1.0.0 with v1.0.1; no schema migration or config changes required.
Rollback: reinstall the v1.0.0 tarballs (they predate the `/v1/models` fix, so
the Rust SDK's `/v1/models` visibility issue returns).

## Sign-off

- Release commit: packaged with `dirty_tree: false`, signed with the pinned
  key, verified (9 artifacts, no private key), tagged `v1.0.1`, and published
  to GitHub with the signed assets.