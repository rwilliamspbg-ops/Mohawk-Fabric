# Mohawk Fabric v1.0.4 — Release Notes

Date: 2026-12-29 (PST)
Repo: https://github.com/rwilliamspbg-ops/Mohawk-Fabric
Version: `1.0.4` (patch on `1.0.3`; code base `1.0.3`, release commit recorded
in the packaging manifest)

## Summary

v1.0.4 closes the documented non-blockers from the v1.0.3 readiness report.
It adds the Gateway `/api/jobs` and `/api/federation/rounds/latest` routes,
the five Phase 4 CI hardening jobs, toolchain 1.27.2 pinning plus binary/image
SBOM provenance, and arm64 qemu-user execution evidence with the v1.0.3 signed
arm64 tarball. No new runtime feature is claimed; the scope is the same
Apache-2.0 core + optional separate AGPL AF_XDP plugin + FL Beta (tiny/LoRA,
2–3 LAN clients). No production WAN, full-model FL, tensor-split execution
through the Gateway, KMS/HSM, or native arm64 hardware claim is made.

## Changes in this release

- **Gateway routes** (`control-plane/internal/gateway/server.go`):
  - `GET /api/jobs` — admin-gated when `GATEWAY_ADMIN_KEY` is set (strict 401
    `admin_unauthorized`), audit-derived/completed-only, newest first, default
    limit 50 / cap 1000, invalid limit 400, POST 405, no fabricated data.
  - `GET /api/federation/rounds/latest` — client-key-only, returns the
    coordinator status or an explicit `round:null` + reason, 503
    `federation_unavailable` when unreachable; v1.0 has no round listing/detail.
- **GUI** — the dashboard uses both routes; live proxy 51/51, client fallback
  40/40 through the live proxy / 28/28 standalone; gateway tests include the
  new routes; docs/API.md and docs/CONTROL_PLANE.md updated.
- **Hardening CI** — new `.github/workflows/security-hardening.yml` with five
  jobs: `secret-scan` (gitleaks 8.30.1, content-pinned allowlist, redacted
  SARIF), `cert-expiry` (lab PKI, 30-day gate, fail-closed self-tests),
  `pki-revocation` (CRL/OCSP/internal-CA config checks; lab PKI has no live
  revocation service), `fuzz-long` (Go 10m/15m timeout; Rust 2000 inputs/seed),
  `deps-scan` (osv-scanner 2.8.1 + CRITICAL/HIGH gate, SARIF).
- **Toolchain/SBOM** — CI and `.tool-versions` pin Go 1.27.2 (host 1.26.8
  builds via `GOTOOLCHAIN=auto`); `scripts/sbom.py binary`/`image` add
  built-binary provenance and syft 1.19.0 image inventories (`make sbom-check`:
  5 files / 1,162 components). SBOMs remain inventories, not vulnerability
  scans; grype/OSV is the Security agent's job.
- **Arm64 qemu** — `make test-arm64-qemu` rerun 2026-12-29 with
  `ARM64_TARBALL=release/1.0.3-signed/mohawk-control-plane_1.0.3_linux_arm64.tar.gz`
  and `QEMU_AARCH64`=qemu-aarch64-static 8.2.2 from the Ubuntu `qemu-user-static`
  .deb (extracted without installing; no candidate in Ubuntu 26.04): CP
  `/health` 200, Gateway `/ready` 200, full chat completion with usage. qemu-user
  is emulation, not native hardware.
- **Docs** — README, `docs/GUI.md`, `docs/WBS-v1.0.md`,
  `docs/V1_0_RELEASE_READINESS.md`, `docs/PHASE4_SECURITY.md`,
  `docs/PACKAGING_DEPENDENCIES.md`, `docs/SECURITY_ROTATION.md`, and
  `docs/PHASE5_INSTALL.md` updated to the implemented state.

## Gate evidence (rerun 2026-12-29)

| Check | Result | Notes |
| --- | --- | --- |
| `make verify` | exit 0 | lint, Go/Rust tests, contract 6/8, license gate (179 files, 0 hits), Helm check |
| `make test-gui` | exit 0 | 10/10 (mock suite, includes the new jobs route) |
| `gui/test_live_proxy.py` | **51/51** | trusted + strict live proxy, both routes; no fabricated data |
| `node gui/test_client_fallback.js` | 28/28 standalone / 40/40 live | real `gui/js/api.js` + `gui/js/app.js` |
| `make test-gateway` | exit 0 | includes `/api/jobs` (empty/shape/limit/cap/405/401) and `/api/federation/rounds/latest` (200/round:null/503) |
| `scripts/gateway_e2e.sh` | PASS | fail-closed 502/503 + Retry-After after worker loss |
| `make security` | exit 0 | license, SBOM, mTLS, fuzz, signing dry-run |
| `make sbom-check` | exit 0 | 5 files / 1,162 components |
| `actionlint` on all workflows | exit 0 | includes `security-hardening.yml` |
| `make test-arm64-qemu` | exit 0 | v1.0.3 signed tarball, qemu-aarch64-static 8.2.2, full chat completion |
| Hardening self-tests/real scans | PASS | secret 8 allowlisted/0 leaks/0 stale; expiry 4 certs OK; revocation PASS; OSV 2 UNKNOWN below threshold, gate exit 0 |
| `make package`/`package-check`/full `make cleanroom` | see the clean download verify section | release artifacts/clean-room rerun for v1.0.4 |

## Signing / verify

- Pinned EC P-256 key (same public key as v1.0.3/rc.1, fingerprint
  `B3:CB:33:04:B1:D5:07:B9:C7:09:52:EF:6A:C8:54:AC:AF:65:67:5A:C7:5C:A3:22:D2:3B:83:CB:90:E0:DF:D5`).
- `release/1.0.4/` build manifest records the release commit and
  `dirty_tree: false`; `release/1.0.4-signed/` contains 9 signed artifacts plus
  the manifest/cert, no private key.
- Verify: `scripts/sign_release.sh --verify-only release/1.0.4-signed`
  (SHA256SUMS, both signatures, manifest chain, per-artifact digests).
- Clean download verify: **PASS** — 13 release assets downloaded to a clean
directory; `sha256sum -c SHA256SUMS` all OK; `scripts/sign_release.sh
--verify-only` exit 0 (9 signed artifacts, version 1.0.4, commit `816c572`,
`dirty_tree: false`); no private key. GitHub release URL:
https://github.com/rwilliamspbg-ops/Mohawk-Fabric/releases/tag/v1.0.4

## Sign-off

- Release commit: `816c5724e9a0cbf3a84c718380792d9dc986a646` (v1.0.4
  VERSION-bump commit; the packaging manifest records `816c572`,
  `dirty_tree: false`).
- Tagged/published: v1.0.4 at `816c572`, GitHub release
  https://github.com/rwilliamspbg-ops/Mohawk-Fabric/releases/tag/v1.0.4
  (after `git tag -a v1.0.4` + push + GitHub release + clean download verify).
- Signer: pinned EC P-256 key, fingerprint above; no private key in the bundle.

## Historical note

v1.0.3 (`6f42241`, code/clean commit `7051614`) was released before this cleanup
wave; its release notes recorded the pre-cleanup 404 fallback and the arm64
not-rerun status. v1.0.4 closes those items; v1.0.2 (`816f71f`) remains published
and unchanged.