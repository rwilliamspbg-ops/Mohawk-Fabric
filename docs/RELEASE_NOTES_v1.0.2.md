# Mohawk Fabric v1.0.2 — 2026-12-29

**Summary.** Patch release that fixes the signing script's default `VERSION`
(was hardcoded `0.1.0`; now reads `--artifacts/VERSION` or the repo `VERSION`),
so bundles signed without an override are labeled correctly. It also re-stamps
the fixed v1.0.1 tree (including the `/v1/models` fix) as 1.0.2. Core scope is
unchanged (Apache-2.0 core; optional separate AGPL-3.0 AF_XDP plugin; FL Beta
only: tiny/LoRA, 2–3 LAN clients; sharded plans are planning-only).

## Fixes

- **Signing script default.** `scripts/sign_release.sh` now resolves `VERSION`
  from `--artifacts/VERSION`, then the repo `VERSION`, with `0.1.0` only as a
  last resort; an explicit `VERSION` still overrides. The v1.0.1 bundle was
  signed with `VERSION=1.0.1`; v1.0.2 is signed using the fixed default (no
  `VERSION` override) and its manifest reads **1.0.2**. The fix was merged on
  main (`768e207`, merge `cbfa6cd`) before this release.
- No control-plane/Gateway runtime behavior changes; the packaged binaries are
  the fixed v1.0.1 tree, version-stamped 1.0.2. The SDK live conformance checks
  were updated for the Gateway's version field (below).
- **Live SDK health harness.** The SDK live health/version checks accept the
  Gateway's release `version` (the Gateway exposes `version`, not
  `contract_version`), while the mock checks stay strict on `contract_version`;
  the live script waits for the control plane `/health`. With this harness the
  live run is 24/24 (6/6 per SDK).

## Artifacts and signing

Signed bundle: `release/1.0.2-signed` (9 artifacts: three tarballs,
`SHA256SUMS` + signature, `packaging-manifest.json` + signature, and
`signing.crt`), signed with the persistent pinned EC P-256 key (certificate
fingerprint `B3:CB:33:04:...:DF:D5`, same key as v1.0.0/v1.0.1) and verified
with `--verify-only` (no private key material). The v1.0.2 commit is recorded in
the bundle's manifest with `dirty_tree: false`, and the manifest version is
**1.0.2** (signed with the fixed default, no `VERSION` override). v1.0.0 and
v1.0.1 bundles remain available; their manifests remain 1.0.0/1.0.1.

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
| `make cleanroom` | exit 0, 0 failures/skips (1.0.2 artifacts) |
| `make security` | exit 0 (targets complete; dry-run signing unless `RELEASE_DRY_RUN=0`) |
| `make package-check` / sign / `--verify-only` | run on the clean release commit; 9 artifacts, manifest 1.0.2, no private key |
| Signing-default test | default dry-run on `release/1.0.2` → manifest **1.0.2** and verifies; explicit `VERSION=0.1.0` → **0.1.0** (override intact) |

## Scope / non-claims

Same as v1.0.0/v1.0.1: no production WAN, full-model FL, sharded-execution, or
clean-tag claim beyond the signed v1.0.2 artifacts. Arm64 execution is
qemu-user, not native hardware (prior PASS 2026-12-29; not rerun here without
qemu-user-static); live SDK conformance covers the core integration path, not
mock-only fault injection. The Helm Gateway coverage fix is post-v1.0.2 (merged
`d38e21d`) and is not in v1.0.2; it ships in v1.0.3 (released from `6f42241`, docs-only on `7051614`). Native arm64
hardware and SBOM/toolchain depth remain post-v1.0.

## Post-v1.0.2 (shipped in v1.0.3)

- Helm Gateway coverage (`d38e21d`, PR #6): Gateway Deployment, Secret,
  registration Job, and `scripts/helm_gateway_check.sh`; `make helm-gateway-check`
  passes (default 2/2 no Gateway; enabled 3/3 + Secret/Job). This is merged on
  main after the v1.0.2 tag and ships in v1.0.3 (released from `6f42241`, docs-only on `7051614`).
- `make test-arm64-qemu` defaults to the v1.0.0 tarball; pass
  `ARM64_TARBALL=release/1.0.2-signed/...arm64.tar.gz` for a 1.0.2 check. This
  host lacks `qemu-aarch64-static` (preflight exit 2), so the gate was not
  rerun here.

## Upgrade / rollback

Replace v1.0.1 with v1.0.2; no schema migration or config changes required.
v1.0.1 remains available and includes the `/v1/models` fix (it was signed with
an explicit `VERSION=1.0.1`); rollback to the v1.0.1 tarballs is possible. The
signing-script fix is repository tooling and does not change runtime behavior.

## Sign-off

- Release commit: packaged with `dirty_tree: false`, signed with the pinned key
  using the fixed default, verified (9 artifacts, no private key), tagged
  `v1.0.2`, and published to GitHub with the signed assets.