# Mohawk Fabric v1.0.0 — 2026-12-29

**Summary.** Apache-2.0 local-first inference fabric: a Go control plane, a
Gateway with an OpenAI-compatible API, auth/audit/metrics, deterministic
placement, FL Beta, packaging, SDKs, and an operator GUI. Real inference now
runs through the Gateway against a GGUF model, and both listeners support
mutual TLS with an end-to-end gate. Sharded plans are generated and validated,
but tensor-split execution through the Gateway is explicitly post-v1.0.

**License boundary.** Core Apache-2.0 (`LICENSE`, `NOTICE`). The AF_XDP plugin
is AGPL-3.0-or-later, separate repository/process, optional, not bundled, and
not installed by `install.sh`. No model weights are included in any artifact.

## What's new

- Real-inference Gateway E2E: `scripts/real_worker.py` translates the
  `mohawk.inference_job` bridge contract to an OpenAI-compatible upstream
  (Ollama/llama.cpp server); `make gateway-e2e-real` proves non-stream and SSE
  `[DONE]` responses from qwen2.5-coder:3b, including usage and fail-closed
  behavior when the worker is lost.
- mTLS wired into the Gateway and control plane via `control-plane/internal/tlscfg`
  and the reusable `security/mtls` package. `make test-mtls-e2e` proves no-cert
  rejection, valid-cert acceptance, the Gateway→control-plane https mTLS link,
  and fail-closed startup when TLS has no client CA.
- Scope correction: sharded/multi-node tensor-split **execution** is post-v1.0;
  v1.0 executes full-model replicas. `PRODUCT_SCOPE.md` and the README say so.
- Release mechanics: clean commit (`dirty_tree: false`), packaged release,
  signed manifest/SHA256SUMS with a persistent EC P-256 key, verification, and
  published GitHub release assets.

## Artifacts

Signed bundle: `release/1.0.0-signed/` (also attached to the GitHub release).
Signing certificate fingerprint: `B3:CB:33:04:B1:D5:07:B9:C7:09:52:EF:6A:C8:54:AC:AF:65:67:5A:C7:5C:A3:22:D2:3B:83:CB:90:E0:DF:D5`.

| Artifact | SHA-256 | Target | Notes |
| --- | --- | --- | --- |
| `mohawk-control-plane_1.0.0_linux_amd64.tar.gz` | see signed `SHA256SUMS` | linux/amd64 | `bin/mohawk-control-plane`, `bin/mohawk-gateway` |
| `mohawk-control-plane_1.0.0_linux_arm64.tar.gz` | see signed `SHA256SUMS` | linux/arm64 | cross-built; executed under qemu-user post-release (`make test-arm64-qemu`); native hardware not run |
| `mohawk-fabric-deployment-1.0.0.tar.gz` | see signed `SHA256SUMS` | all | K8s/Helm/compose/Dockerfile/installer/docs |
| `SHA256SUMS` + `SHA256SUMS.sig` | — | — | `sha256sum -c SHA256SUMS`; verify with `scripts/sign_release.sh --verify-only` |
| `manifest.json` + `manifest.json.sig` | — | — | release manifest (commit, dirty flag, artifact list) |

Per-artifact digests are authoritative in the signed `SHA256SUMS`; verify the
bundle before use. Full machine-readable manifest: `packaging-manifest.json`
(commit, dirty flag, Go version, smoke results, exclusions; commit recorded in
the bundle's `manifest.json`). Signing: `signing.crt` (public) +
`manifest.json.sig`. No private key material is included.

## Verification evidence

| Check | Command | Result |
| --- | --- | --- |
| Default gates | `make verify` | exit 0 (lint, Go/Rust tests, contract, 169-file license gate) |
| Gateway integration | `make test-gateway` | exit 0 (auth, routing, placement, fail-closed/no-retry, streaming, audit/metrics, `/ready`) |
| Real inference | `make gateway-e2e-real` | exit 0 (qwen2.5-coder:3b via bridge adapter; non-stream + SSE + worker-loss fail-closed) |
| mTLS | `make test-mtls-e2e` | exit 0 (both listeners, CP link, no-CA startup failure) |
| GUI | `make test-gui` | exit 0, 10/10 |
| SDK conformance | `make sdk-conformance` | exit 0, 9/9 (mock Gateway; live cross-SDK is deferred) |
| Security/SBOM/fuzz/signing dry-run | `make security` | exit 0 (license, SBOM, mTLS demo, fuzz, signing verify) |
| Release package | `make package-check` | exit 0 (checksums/layout/no weights, amd64+arm64 ELF, Gateway full-stack smoke) |
| Clean-room | `make cleanroom` | PASS, 0 failures / 0 skips with Gateway (log `deploy/evidence/clean-room.log`) |
| Final signing | `scripts/sign_release.sh --publish` + `--verify-only` | OK, 9 artifacts, fingerprint above, no private key |

## Scope and non-claims

- Local inference fabric control plane; no production WAN claim.
- v1.0 executes full-model replicas. Sharded plans are planning-only;
  tensor-split execution through the Gateway is post-v1.0. The Phase 2 harness
  runs llama.cpp directly, not through the Gateway.
- FL Beta stays within its Beta scope (tiny/LoRA, 2–3 LAN clients, localhost/token
  auth, no WAN/plugin/full-model). It is accepted for that scope, not beyond it.
- The AF_XDP datapath is optional and AGPL-3.0; core runs without it.
- No throughput, latency, or production-readiness numbers are claimed from tiny
  loopback or warm-build runs.
- The GUI demo uses the deterministic mock worker; the real-inference gate uses
  a separate bridge adapter and a real GGUF model.
- arm64 binaries are cross-built and were executed under qemu-user after the
  release (`make test-arm64-qemu`): released CP+Gateway, `/ready` 200, full
  chat completion with usage. Native arm64 hardware was not run. A live
  cross-SDK run against `:8000` is automated via `make sdk-conformance-live`
  (24/24 core checks, 6/6 per SDK; mock-only fault injection stays mock-based).
  The live run exposed and fixed a `/v1/models` zero-created timestamp bug that
  the Rust SDK rejected; v1.0.0 artifacts predate the fix (next release). Helm renders control plane + workers only; the Gateway is
  covered by optional plain K8s manifests with placeholder keys. These are
  explicit post-v1.0 items, not v1.0 claims.

## Known limitations

- Helm Gateway coverage, native arm64 hardware validation, and deeper
  SBOM/provenance (container/binary build provenance) are deferred/post-v1.0.
  Live SDK conformance is validated (`make sdk-conformance-live`, 24/24 core
  checks); arm64 execution was validated under qemu-user after the release
  (`make test-arm64-qemu`). The v1.0.0 tarball predates the `/v1/models`
  zero-created fix, which ships in the next release.
- SBOM covers workspace/manifests, not container-image or binary build provenance;
  fuzzing is bounded/deterministic. No CRL/OCSP/revocation, HSM, or production CA
  governance; the signing key is a local pinned key, not KMS/HSM/OIDC.
- Host Go is 1.26.8 while the control-plane module pins `go 1.27.2`; builds/tests
  pass with the installed toolchain. Document or align the supported minimum.
- GUI falls back to `/api/audit` when `/api/jobs` is absent and shows a no-round
  message when `/api/federation/rounds/latest` is unavailable; behavior is
  documented, not hidden.

## Upgrade / rollback

- Install: `./install.sh --tarball <artifact> --prefix <dir>`, Docker Compose, or
  the K8s/Helm assets in the deployment bundle.
- Rollback: reinstall the previous tarball or revert the image/Helm tag. The v1.0
  control plane does not claim a schema-migration path; registries are configured
  via files/API per the operator docs.
- Backups: back up any node/model/audit files you configure; the core does not
  ship a durable migration/backup tool in v1.0.0.

## Sign-off

- Release engineering/packaging/signing: 2026-12-29, pinned EC P-256 key,
  fingerprint `B3:CB:33:04:...:DF:D5`, bundle `release/1.0.0-signed`, verify OK.
- Owner sign-off: product owner (scope decision: sharded execution post-v1.0;
  Helm/native-arm64 deferrals accepted for v1.0.0; arm64 qemu and live SDK
  conformance validated post-release).

## Post-release validation (2026-12-29)

`make test-arm64-qemu` (requires qemu-user-static) extracted the released
linux/arm64 tarball and ran both arm64 binaries under qemu-aarch64 with the
mock worker: control plane `/health` 200, Gateway `/ready` 200 (1 healthy node),
and a full `/v1/chat/completions` returning the mock echo with usage. This
validated the released arm64 ELFs after the tag; the artifacts themselves were
not rebuilt.

`make sdk-conformance-live` ran all four SDK suites (manifest/examples/negatives
plus integration) against a real control plane + Gateway + mock worker built
from source: 24/24 integration checks (6/6 per SDK), exit 0; the mock suite is
9/9. The live run exposed a real Gateway bug — `/v1/models` returned
`created: -62135596800` (zero time) for models loaded without `created_at`,
which the Rust SDK rejected — now fixed with a regression test
(`TestOpenAIModelsZeroCreatedUsesNow`); `make test-gateway` passes. The v1.0.0
tarball predates that fix, so it ships in v1.0.1 after a clean package/sign.
Remaining post-v1.0 items: Helm Gateway coverage, native arm64 hardware, and
toolchain/SBOM depth.

## Appendix — clean-room commands

```sh
make verify
make gateway-e2e-real        # requires an OpenAI-compatible upstream + model
make test-mtls-e2e
make package
make package-check
make cleanroom
scripts/sign_release.sh --verify-only release/1.0.0-signed
```

Attach `deploy/evidence/clean-room.log` and note any `SKIP` lines and why. The
signed bundle and its verification transcript are the release record.