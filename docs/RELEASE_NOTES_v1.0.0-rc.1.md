# Mohawk Fabric v1.0.0-rc.1 — Pre-Release Notes

**Tag:** `v1.0.0-rc.1` (annotated, pre-release)
**Release:** GitHub pre-release, 2026-12-28
**Signing:** local EC P-256 release key; public cert attached
**SBOM:** 3 CycloneDX 1.6 files / 1,043 components
**License:** Apache-2.0 core; the optional AF_XDP plugin remains a separate
AGPL-3.0 repository/process and is not included.

## Status

This is a **pre-release GitHub release** for integration review and clean-room
building, created 2026-12-28 from tag `v1.0.0-rc.1` (commit
`9a6076c552a4cb25e60195f4200b35d01f7eaebe`). It is **not** a final `v1.0.0`
release and is **not** signed with a KMS/HSM/OIDC identity; it is signed with a
persistent local EC P-256 release key whose public certificate is attached. The
integration tree passes the default gates listed below; arm64 execution, real
Gateway inference, sharded execution, mTLS wiring, and final `v1.0.0` signing
remain open (see "Not included").

The CI package workflow run **52328678358** completed successfully (verify,
package, docker, cleanroom). The GitHub release has 17 assets: 12 signed
release artifacts (the build tarballs, deployment bundle, packaging manifest,
version/license files, clean-room log, and three SBOMs), `signing.crt`, and
`SHA256SUMS`, `SHA256SUMS.sig`, `manifest.json`, and `manifest.json.sig`.
The signing manifest records 13 artifacts (the 12 release artifacts plus
`signing.crt`), version `1.0.0-rc.1`, commit
`9a6076c552a4cb25e60195f4200b35d01f7eaebe`, and the signing-certificate
fingerprint. Three CycloneDX SBOMs (1,043 components total) are attached.

## Included in this tag

- Production Go control plane (`:8080`) and Gateway (`:8000`): registry,
  deterministic placement, API-key/admin auth, one-attempt fail-closed routing,
  JSONL audit, Prometheus metrics, OpenAI-compatible
  `/v1/chat/completions` (non-stream + SSE with `[DONE]`), `/v1/models`,
  `/ready`, plugin/federation status, and federation status/metrics proxy.
- GUI operator dashboard with mock/static server, live Gateway proxy, 10-check
  smoke, and screenshots. Known gaps: `/api/jobs` and
  `/api/federation/rounds/latest` are not implemented; the UI falls back/state
  explicitly.
- Packaging/install: `install.sh`, Dockerfile, Compose profiles, K8s manifests
  (including optional Gateway deployment/Secret/registration Job), Helm chart,
  release build/check, and a full clean-room script. Both binaries are included
  in the control-plane tarballs and the deployment bundle.
- Security/supply chain: reusable mTLS package + lab PKI, CycloneDX SBOMs,
  bounded Go/Rust fuzzing, signing/verify script (openssl), extended AGPL
  gate, and Phase 4 documentation.
- SDKs: Go/Rust/Python/TypeScript thin clients, contract v1.0.0 parsing,
  canonical digest/signature checks, mock Gateway, conformance suite, and a
  micro-benchmark.
- Docs: API, control plane, operator quickstart, packaging dependencies,
  Phase 4/5, architecture for outsiders, benchmarks, SDK, GUI, WBS, this
  release note, and the signed-release record.

## Verified in this integration

- `make verify` — PASS (lint, Go/Rust tests, contract examples/artifacts,
  166-file license gate).
- `make test-gateway` — PASS (auth, placement, fail-closed/no-retry, failover,
  streaming, audit/metrics, `/ready`).
- `make test-gui` — PASS (10/10).
- `make sdk-conformance` — PASS (9/9).
- `make security` — PASS (SBOM 1,043 components after tag regeneration, mTLS +
  3 negatives, Go fuzz 204,549 execs/9 interesting, Rust bounded harness,
  signing dry-run/verify).
- `make package-check`, `make gateway-smoke`, `make docker-smoke` — PASS,
  including control plane + Gateway + mock worker chat.
- `make cleanroom` — **PASS 16 / 0 FAIL / 0 SKIP** with the Gateway in the
  release set.
- Release signing/SBOM — `sign_release.sh --publish` with a persistent local
  key produced a verified 13-artifact manifest; a fresh download of the GitHub
  release passes `--verify-only`; the three SBOMs pass `sbom.py check`
  (3 files, 1,043 components); no private key is present in the release.

## Signatures, SBOM, and verification

### Signing identity

| Field | Value |
| --- | --- |
| Tool | `openssl dgst -sha256` (ECDSA P-256) |
| Certificate subject/issuer | `CN=Mohawk Fabric v1.0.0-rc.1 Release Signer, O=Sovereign Mohawk Proto LLC, C=US` |
| SHA-256 fingerprint | `B3:CB:33:04:B1:D5:07:B9:C7:09:52:EF:6A:C8:54:AC:AF:65:67:5A:C7:5C:A3:22:D2:3B:83:CB:90:E0:DF:D5` |
| Validity | 2026-12-28 through 2027-12-28 (365 days) |
| Extensions | `CA:FALSE`, critical `digitalSignature`, `codeSigning` EKU |
| Private key | Local file outside the repo, mode `0600`; **not attached**; no private key in the release |
| Key type | Unencrypted local PEM, not HSM/KMS; production should use a secret store/HSM/OIDC |

The certificate is self-signed. Consumers should pin the fingerprint above
(or verify `signing.crt` against it) rather than relying on a public CA. There
is no transparency-log entry or revocation list for this pre-release key.

### Signed assets and SBOMs

The release contains 17 assets:

- **Build artifacts (9):** amd64/arm64 control-plane tarballs, deployment
  bundle, `packaging-manifest.json`, `VERSION`, `LICENSE`, `NOTICE`,
  `THIRD_PARTY_NOTICES.md`, and `clean-room.log` (16 PASS / 0 FAIL / 0 SKIP).
- **SBOMs (3):** `mohawk-fabric-core.cdx.json` (521 components),
  `mohawk-fabric-go.cdx.json` (2), `mohawk-fabric-rust.cdx.json` (520);
  1,043 total, generated from commit `9a6076c` and validated as CycloneDX 1.6.
- **Signing metadata (5):** `SHA256SUMS`, `SHA256SUMS.sig`, `manifest.json`,
  `manifest.json.sig`, and `signing.crt`.

`manifest.json` records 13 artifacts (the 12 release artifacts plus
`signing.crt`), version `1.0.0-rc.1`, commit `9a6076c…`, mode `publish`, and
the certificate fingerprint. `SHA256SUMS` covers those 13 files. The private
key is not in the bundle; `grep -R "PRIVATE KEY"` over the release assets
returns nothing.

### Verify

```bash
gh release download v1.0.0-rc.1 -D rc1
cd rc1

# Verify the signed bundle (all manifest artifacts, both signatures,
# and the manifest digest chain).
/path/to/Mohawk-Fabric/scripts/sign_release.sh --verify-only .

# Validate the CycloneDX SBOMs.
mkdir -p sbom && cp *.cdx.json sbom/
python3 /path/to/Mohawk-Fabric/scripts/sbom.py check --dir sbom

# Check the pinned signer identity.
openssl x509 -in signing.crt -noout -fingerprint -sha256 -subject -dates
```

Expected: `VERIFY OK`, `sbom check: ok (3 files, 1043 components)`, and the
fingerprint above. The verifier checks `SHA256SUMS`, both signatures, the
manifest digest chain, and per-artifact digests; it fails on tampering,
missing files, or renamed files.

### Key handling and rotation

The private key is stored outside the repository at
`~/.config/mohawk-fabric/keys/v1.0.0-rc.1-signing.key` (mode `0600`) and is
not attached to the release. It is a local unencrypted PEM key for this
pre-release; for `v1.0.0` and production, move signing to a secret
manager/HSM or a cosign/OIDC/KMS flow. Rotate per
[`SECURITY_ROTATION.md`](SECURITY_ROTATION.md): generate a new key/certificate,
sign a new manifest/bundle, publish the new certificate/fingerprint, and keep
the old certificate available until consumers no longer rely on it. Do not
retroactively relabel old artifacts as signed by the new key.

## Not included / not claimed

- Real llama.cpp/GGUF inference through the Gateway in this pass; the Gateway
  integration uses a stub/mock worker.
- Sharded/multi-node tensor-split **execution** through the Gateway; planning
  only. The separate Phase 2 harness has its own split-inference evidence.
- mTLS wired into the Gateway/control-plane data path; the reusable package and
  lab PKI are implemented but not production-wired.
- Arm64 execution, production WAN, full-model FL, or a production security
  audit.
- Production KMS/HSM/OIDC signing, a public CA/trust store, transparency-log
  timestamping, or revocation. This pre-release uses a self-signed local key
  and pinned fingerprint.
- Final `v1.0.0` tagging/release with a production signing key; this is a
  pre-release only.
- The attached tarballs are signed with the local key above; they are not a
  production release and do not carry a KMS/HSM signature.

## Install / verify from the tag

```bash
git checkout v1.0.0-rc.1
make verify
make gateway-smoke
make package-check
make cleanroom          # full clean-room (Docker/K8s/Helm when available)
```

Install from source:

```bash
./install.sh --check
./install.sh            # builds and installs the control plane and Gateway
```

The release tarballs built by `make package` include `bin/mohawk-control-plane`
and `bin/mohawk-gateway`; `install.sh` handles both. No model weights are
bundled; workers (llama.cpp/GGUF or the mock worker) are external or mocked.

## Known gaps

- The Gateway demo uses the deterministic mock worker, not llama.cpp/GGUF.
- The optional K8s Gateway set uses placeholder keys and mock workers; replace
  the Secret and register real workers before a real deployment.
- Helm renders control plane + workers; the Gateway is covered by the optional
  plain K8s manifests, not a Helm template.
- SDK conformance runs against a mock Gateway; a real Gateway integration is a
  follow-up.
- GUI endpoint additions (`/api/jobs`, FL round detail) are documented gaps.
- Arm64 binaries are cross-built/ELF-checked but not executed; run the tarball
  install on arm64 before a tagged final release.
- SBOMs are dependency inventories, not vulnerability scans; they do not replace
  reachability/exploitability analysis.
- Signing uses a local PEM key, not HSM/KMS; move `v1.0.0` to a supported
  production signing flow.
- `release/` is build output; build from a clean commit/tag before any signed
  final release.