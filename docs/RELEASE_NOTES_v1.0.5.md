# Mohawk Fabric v1.0.5 — Release Notes

Date: 2026-12-29 (PST)
Repo: https://github.com/rwilliamspbg-ops/Mohawk-Fabric
Version: `1.0.5` (patch on `1.0.4`; code base `1.0.4` plus the hardening fixes
and the packaging/toolchain wiring; release commit recorded in the packaging
manifest)

## Summary

v1.0.5 fixes the hardening workflow failures found on v1.0.4 and closes the
toolchain/SBOM wiring gaps: the Dockerfile and clean-room now pin
golang:1.27.2-bookworm, and SBOM generation is wired into package/CI. No new
runtime feature is claimed; the scope is the same Apache-2.0 core + optional
separate AGPL AF_XDP plugin + FL Beta (tiny/LoRA, 2–3 LAN clients). No
production WAN, full-model FL, tensor-split execution through the Gateway,
KMS/HSM, or native arm64 hardware claim is made.

## Changes in this release

- **Hardening CI fixes** (PRs #10–#12): the secret-scan gitleaks checksum now
  verifies the publisher asset filename; `scripts/osv_gate.py` accepts the
  `osv_scanner_exit=N` form (or a bare int) with a self-test;
  `scripts/pki_revocation_check.py` skips its own CRL/OCSP example strings; and
  the deps-scan install puts the osv-scanner binary at
  `$RUNNER_TEMP/osv-scanner` (the download dir is `osv-scanner-dl`). All five
  hardening jobs are green (secret-scan, cert-expiry, pki-revocation, deps-scan,
  fuzz-long).
- **Toolchain pin**: `Dockerfile` and `deploy/cleanroom.py` pin
  `golang:1.27.2-bookworm` (was floating `golang:1.27-bookworm`, 1.27.5), so
  the image build and clean-room match the CI-pinned toolchain.
- **SBOM wiring**: `Makefile` defaults `SBOM_VERSION` to `$(VERSION)` and adds
  a `sbom-bin-image` target; `package.yml` has a `sbom` job (build the pinned
  image, generate binary/image SBOMs, `make sbom-check`, upload); `ci.yml`
  verify runs `make sbom sbom-check` on every PR. The package workflow
  (verify/package/sbom/cleanroom/docker) is green.
- **Docs** — README and this note updated.

## Gate evidence (rerun 2026-12-29)

| Check | Result | Notes |
| --- | --- | --- |
| `make verify` | exit 0 | lint, Go/Rust tests, contract 6/8, license gate, Helm check |
| `make sbom-bin-image` | exit 0 | binary 3 comps/2 binaries (go1.27.2), image 116 comps |
| `make sbom-check` | exit 0 | 5 files / 1,162 components |
| `make sbom sbom-check` (CI path) | exit 0 | merged core SBOM + check |
| `make cleanroom` | exit 0 | SUMMARY: 0 failure(s), 0 skip(s) |
| package workflow (verify/package/sbom/cleanroom/docker) | all success | sbom job builds pinned image, generates/checks SBOMs |
| ci.yml verify (with SBOM step) | pass | 4m1s |
| hardening workflow | success | all five jobs incl. fuzz-long (11m2s) |
| `make test-arm64-qemu` | see the clean download verify section | rerun with the v1.0.5 signed arm64 tarball |
| `make package`/`package-check` | see the clean download verify section | release artifacts/clean-room rerun for v1.0.5 |

## Signing / verify

- Pinned EC P-256 key (same public key as v1.0.4/rc.1, fingerprint
  `B3:CB:33:04:B1:D5:07:B9:C7:09:52:EF:6A:C8:54:AC:AF:65:67:5A:C7:5C:A3:22:D2:3B:83:CB:90:E0:DF:D5`).
- `release/1.0.5/` build manifest records the release commit and
  `dirty_tree: false`; `release/1.0.5-signed/` contains 9 signed artifacts plus
  the manifest/cert, no private key.
- Verify: `scripts/sign_release.sh --verify-only release/1.0.5-signed`
  (SHA256SUMS, both signatures, manifest chain, per-artifact digests).
- Clean download verify: **PASS** — 13 release assets downloaded to a clean
  directory; `sha256sum -c SHA256SUMS` all OK; `scripts/sign_release.sh
  --verify-only` exit 0 (9 signed artifacts, version 1.0.5, commit
  `d866540a533b28438d6779139adf6b0a65636cc8`, `dirty_tree: false, 3 build artifacts); no private key. GitHub release URL:
  https://github.com/rwilliamspbg-ops/Mohawk-Fabric/releases/tag/v1.0.5

## Sign-off

- Release commit: `d866540a533b28438d6779139adf6b0a65636cc8` (v1.0.5 VERSION-bump commit; the packaging
  manifest records `d866540a533b28438d6779139adf6b0a65636cc8`, `dirty_tree: false`).
- Tagged/published: v1.0.5 at `d866540a533b28438d6779139adf6b0a65636cc8`, GitHub release
  https://github.com/rwilliamspbg-ops/Mohawk-Fabric/releases/tag/v1.0.5
  (after `git tag -a v1.0.5` + push + GitHub release + clean download verify).
- Signer: pinned EC P-256 key, fingerprint above; no private key in the bundle.

## Historical note

v1.0.4 (`816c572`, with the post-release hardening fixes and the Dockerfile
pin/SBOM wiring on `main`) remains published; v1.0.5 includes those fixes.
v1.0.3 (`6f42241`) and v1.0.2 (`816f71f`) remain published and unchanged.