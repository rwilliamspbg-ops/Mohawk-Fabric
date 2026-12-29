# Phase 4 — Security, Supply Chain & Hardening

Status: implemented for the v1.0.2 release by Agent D on 2026-12-28 (PST).
The post-v1.0.2 Helm Gateway coverage fix (`d38e21d`) and the `7051614` Helm
check script version fix ship in v1.0.3 (released from `6f42241`, docs-only on
`7051614`, manifest `dirty_tree: false`). This document is the technical plan
and acceptance record for mTLS hooks, SBOM, signed-release dry-run, fuzzing,
the AGPL/copyleft gate, and rotation docs.

Hardening wave status (2026-12-29, Agent-Security): the five Phase 4 CI
candidates in §8/§9 are implemented in `.github/workflows/security-hardening.yml`
with `scripts/` checks, and the local evidence is recorded in §8.1. What is run
is separated from what remains blocked/not implemented; no production CA/HSM,
live revocation, full-model FL, or native arm64 claim is made.

## 0. Scope and non-claims

- Core remains Apache-2.0. The optional plugin (`mohawk-fabric-afxd`) remains
  AGPL-3.0-or-later in a separate repository/release and is not vendored,
  linked, or installed by default.
- No production WAN, full-model FL, remote-plugin, throughput, or latency claim
  is made. Remote plugin is post-v1.0 and mTLS-only.
- This is not a production security audit or a claim that the system is
  adversarially hardened. It provides concrete hooks, scripts, gates, and tests
  for the Phase 4 items.
- No private keys or certificates with private keys are committed. Lab certs and
  release bundles are generated locally/gitignored.

## 1. Shipped artifacts and targets

| Area | Path(s) | Make target | CI job |
| --- | --- | --- | --- |
| mTLS Go package | `security/mtls/` (`config.go`, `identity.go`, `tls.go`, `certgen.go`, tests, `cmd/demo`) | `test-mtls`, `mtls-demo` | `mtls` |
| Certificate generation/renewal | `scripts/gen_certs.sh` (`--out`, `--days`, `--ca-dir`, `--renew`, `--check`) | manual/ops | — |
| SBOM (CycloneDX 1.6, no syft) | `scripts/sbom.py` | `sbom`, `sbom-check` | `sbom` |
| Fuzz corpus generator | `scripts/gen_fuzz_corpus.py` | `fuzz-rust` (via `fuzz`) | `fuzz` |
| Go fuzz target | `fuzz/bridge/fuzz_test.go`, `fuzz/bridge/testdata/seeds/` | `fuzz-go` (via `fuzz`) | `fuzz` |
| Rust bounded harness | `fuzz/rust-harness/` (real `ghostlink-core` frame parser) | `fuzz-rust` (via `fuzz`) | `fuzz` |
| Signing/verification | `scripts/sign_release.sh` (`--dry-run` default, `--publish`, `--verify-only`, `--key`) | `sign-release` (dry-run by default) | `sign-release` |
| License gate (manifests/lockfiles) | `scripts/check_core_licenses.py` (`--self-test`) | `license-self-test` (via `security`) | `license-gate` |
| CI security jobs | `.github/workflows/security.yml` | — | all |
| Secret scanning/history | `scripts/secret_scan.py`, `scripts/secret_scan_allowlist.json` (gitleaks 8.30.1, pinned) | — | `secret-scan` |
| Certificate expiry | `scripts/cert_expiry_check.py`, `scripts/pki_common.py` | — | `cert-expiry` |
| CRL/OCSP/internal-CA config checks | `scripts/pki_revocation_check.py` | — | `pki-revocation` |
| Dependency vulnerability gate | `scripts/osv_gate.py` (+ osv-scanner 2.8.1, pinned) | — | `deps-scan` |
| Longer bounded fuzz campaign | `fuzz-long` job (existing fuzz harness/Makefile targets with larger bounds) | — | `fuzz-long` |
| Hardening workflow | `.github/workflows/security-hardening.yml` | — | all |
| Rotation/runbook | `docs/SECURITY_ROTATION.md` | — | — |
| This document | `docs/PHASE4_SECURITY.md` | — | — |

`make verify` is unchanged and remains the baseline gate. `make security` runs
the new security checks (license self-test, SBOM/check, mTLS tests/demo, bounded
fuzz, dry-run signing) but is not added to the default `verify` target to keep
the fast gate fast.

## 2. mTLS plan and implementation hooks

### 2.1 Trust boundary and topology

```
external/client ──API key (Agent A edge)──> Gateway :8000
                                              │ mTLS (client cert + server cert, CA-pinned)
                                              ▼
                                   control plane :8080 ──mTLS──> workers
                                              │
                                              └── FL coordinator (existing federationd)
```

- Internal hop Gateway ↔ control plane ↔ workers is mutual TLS: every server
  requires and verifies a client certificate; every client verifies the server
  against a pinned CA pool. There is no `InsecureSkipVerify` path.
- Identity is the verified leaf certificate: SAN DNS/IP names plus EKU
  (`serverAuth` for servers, `clientAuth` for clients). Hostnames, headers, or
  request bodies are not identities.
- Default policy: TLS 1.2 minimum (TLS 1.3 preferred), client verification
  required, fail-closed on handshake/verification errors. The Go package sets
  `RequireAndVerifyClientCert` by default.
- Agent A owns the actual Gateway/control-plane wiring. This phase supplies the
  reusable package, demo, tests, and the exact hooks/interface; it does not
  modify Gateway Go implementation files.

### 2.2 Reusable package API (`security/mtls`)

- `Config` + `ServerTLSConfig()` / `ClientTLSConfig()`: file or in-memory CA,
  server/client certificates, optional `ServerName`, min/max version, cipher
  suites, and an explicit (non-default) server client-auth policy. Defaults:
  TLS 1.2+, require-and-verify client certs, no skip-verify.
- `NewListener(addr, cfg)` and `Dial(ctx, cfg, addr)`: loopback/real TCP helpers
  with already-handshaked `*tls.Conn`.
- `PeerIdentity(state, wantEKU)`, `ClientIdentity`, `IdentityFromCertificate`,
  `CertificateFingerprint`, `Identity`: verified identity summary (CN, SANs,
  URIs, serial, issuer, validity, SHA-256 leaf fingerprint).
- `RequireClientCertificate` / `ClientIdentityFromRequest` /
  `IdentityFromRequest`: HTTP middleware that returns 401 without a verified
  client certificate (403 if a cert is present but lacks the required EKU) and
  attaches the identity to the request context for audit/logging.
- `ValidateRotation(current, incoming, now, minOverlap)`: overlap, expiry, grace,
  and SAN-drift policy for runbooks.
- `GenerateBundle` / `certgen.go`: test/demo-only CA and leaf generation; not a
  production issuance service.

Example internal use (A-owned integration):

```go
cfg := mtls.Config{
    CAFile:            os.Getenv("MTLS_CA_FILE"),
    ServerCertFile:    os.Getenv("MTLS_SERVER_CERT"),
    ServerKeyFile:     os.Getenv("MTLS_SERVER_KEY"),
    ClientCertFile:    os.Getenv("MTLS_CLIENT_CERT"),
    ClientKeyFile:     os.Getenv("MTLS_CLIENT_KEY"),
    ServerName:        os.Getenv("MTLS_SERVER_NAME"),
}
serverTLS, err := cfg.ServerTLSConfig()
// http.Server{TLSConfig: serverTLS} or tls.Listen with mtls.NewListener
handler := mtls.RequireClientCertificate(productionHandler)
```

Client side uses the same fields with the peer's name in `MTLS_SERVER_NAME` and
a client certificate; worker-to-control-plane and Gateway-to-control-plane both
use this shape.

Environment mapping for A (names are proposals, confirm against A's config):

| Variable | Purpose |
| --- | --- |
| `MTLS_CA_FILE` | PEM CA/trust bundle (required) |
| `MTLS_SERVER_CERT` / `MTLS_SERVER_KEY` | server identity |
| `MTLS_CLIENT_CERT` / `MTLS_CLIENT_KEY` | client identity (mTLS peer) |
| `MTLS_SERVER_NAME` | SNI/verification name for clients (DNS SAN or IP SAN) |
| `MTLS_MIN_VERSION` / max | optional TLS floor (default TLS 1.2) |

### 2.3 Integration contract for Agent A (exact hooks)

1. **Control plane :8080 (and FL coordinator TLS, if enabled):**
   - Build `mtls.Config` from the CA/leaf/key environment (or injected config).
   - Use `cfg.ServerTLSConfig()` for the HTTP server/TLS listener; keep
     `ClientAuth` at `RequireAndVerifyClientCert` for internal routes.
   - Wrap internal API handlers with `mtls.RequireClientCertificate`; read the
     identity via `mtls.IdentityFromRequest` for audit/logs.
   - Do not add an insecure plain HTTP listener for internal routes; fail closed
     on TLS/config errors. If TLS is unavailable, refuse to start rather than
     fall back to plaintext.
2. **Gateway :8000:**
   - Inbound edge can retain Agent A's API-key auth for external clients; internal
     routes to the control plane/workers should use mTLS. Do not rely on API key
     as the only internal hop control.
   - For outbound client connections to the control plane/workers, use
     `mtls.ClientTLSConfig()` + `mtls.Dial` (or an `http.Transport` with that
     `TLSClientConfig`), pinning the CA and presenting the Gateway client cert.
   - Log/attach the verified peer identity on internal requests; keep edge API-key
     auth separate and documented.
3. **Workers:**
   - Same server/client pattern; worker certificate SANs must include the worker
     DNS/IP name(s) used by routing. Use the verified identity in placement/audit
     decisions rather than trusting a supplied node id alone.
4. **Tests/acceptance:**
   - `make test-mtls` covers file-based handshake, missing client cert, untrusted
     CA, hostname mismatch, middleware rejection, and rotation policy.
   - `make mtls-demo` prints PASS for the positive path and three negative paths
     (untrusted CA, missing client cert, hostname mismatch).
   - A should add integration tests that start Gateway/CP with the generated certs
     and assert 401/failure without client certs and 200 with them, plus that
     plaintext/internal fallbacks are refused.

The package and demo are runnable today; the Gateway/control-plane call sites are
A's integration and are not claimed as wired in this phase.

### 2.4 Certificates, renewal, and revocation

- `scripts/gen_certs.sh` creates a lab CA, gateway/worker server certs, and a
  client cert with proper EKU/SANs; `--renew --ca-dir` reuses the CA and issues
  new leaves; `--check` verifies chains.
- Rotation: issue new leaves from the existing CA into a new directory, verify
  chains, confirm overlap/SANs with `ValidateRotation`, deploy during overlap,
  keep old material until the grace window, then remove it. See
  `docs/SECURITY_ROTATION.md` for the full runbook.
- The lab PKI has no CRL/OCSP/revocation service. Production must use an
  internal CA/HSM with revocation/expiry monitoring; until then, removal from
  trust is the control. This is an open risk, not a production claim.

## 3. SBOM generation and validation

- `scripts/sbom.py` generates CycloneDX 1.6 JSON without syft:
  - Go: builds `control-plane/cmd/federationd` and parses `go version -m`
    (module + dependency graph).
  - Rust: `cargo metadata --locked` (fallback: `Cargo.lock` + workspace
    manifests) for workspace and registry packages, versions, and checksums.
  - Writes per-target and merged core SBOMs, with purls, cargo checksums,
    dependency edges, and a timestamped metadata component.
- Outputs (`make sbom`, `build/sbom/`):
  - `mohawk-fabric-go.cdx.json` (2 components: stdlib-only coordinator plus
    its module entry),
  - `mohawk-fabric-rust.cdx.json` (520 locked Rust components),
  - `mohawk-fabric-core.cdx.json` (521 components); the three files total
    1,043 components (the core SBOM does not merge the Go/Rust files).
- Validation (`make sbom-check`, `scripts/sbom.py check`) enforces CycloneDX
  1.6 structure, required metadata/components, unique BOM refs, dependency refs,
  purl schemes, and expected Go/Rust purl prefixes. The generate command also
  validates before exiting 0.
- The separate AGPL plugin is not merged into the core SBOM. For a plugin
  checkout, generate a distinct file with an explicit name/version:
  `python3 scripts/sbom.py rust --manifest /path/to/mohawk-fabric-afxd/Cargo.toml --out plugin.cdx.json --name mohawk-fabric-afxd --version 1.2.3`.
  That is a separate controlled artifact, reviewed with the plugin release.
- SBOMs are inventory, not vulnerability guarantees. Pair with dependency
  scanning in a later phase; the current gate ensures the inventory exists and
  validates.
- Note: the Rust graph includes locked dev/target dependencies (519 components);
  that is intentional for a complete locked inventory and is documented so the
  count is not mistaken for runtime-only dependencies.
- Built-binary and image provenance (added in the v1.0.4 cleanup wave):
  - `python3 scripts/sbom.py binary --out build/sbom/binary.cdx.json --version "$(cat VERSION)"`
    builds the control-plane root and `./cmd/gateway` with `-trimpath` and records
    SHA-256/SHA-512, embedded Go version, build flags, and VCS revision/modified.
    Defaults: `mohawk-control-plane:.`, `mohawk-gateway:./cmd/gateway`;
    `--binary NAME:PACKAGE` overrides (repeatable).
  - `python3 scripts/sbom.py image --image mohawk-fabric-control-plane:$(cat VERSION)
    --out build/sbom/image.cdx.json --version "$(cat VERSION)"` scans a local image
    with pinned syft 1.19.0 (sha256-verified; linux/amd64 auto-install) and adds the
    image identity (`pkg:oci/...`, `mohawk:imageRef`/`mohawk:imageDigest`) plus
    SHA-256/512 for the two in-image binaries. If syft cannot reach the Docker
    daemon it falls back to `docker save` + a `docker-archive:` scan. The image must
    exist locally (`make docker-build VERSION=$(cat VERSION)`).
  - Coverage delta: the SBOMs were dependency inventories only (3 files /
    1,043 components); `binary.cdx.json` (root + 2 binaries) and `image.cdx.json`
    (syft packages/binaries + image identity; 116 components in the 2026-12-29
    run) add artifact digests. `make sbom-check` validates all five files
    (1,162 components in this tree).
  - These remain inventories, not vulnerability scans; grype stays
    Agent-Security's dependency-scan job and is not invoked here.
- SBOMs are inventory, not vulnerability guarantees. Pair with the dependency
  scanning owned by Agent-Security (grype); the current gate ensures the
  inventory exists and validates.

## 4. Signed release path (dry-run/ephemeral and persistent)

- `scripts/sign_release.sh` defaults to `--dry-run` with a fresh ephemeral EC key.
  It stages artifacts (or a smoke bundle plus the core SBOM when `dist/` is
  empty), hashes them, creates a manifest with digests/sizes, fingerprint, commit,
  version, and mode, signs `SHA256SUMS` and `manifest.json`, verifies everything,
  writes public-only output (cert + signatures + artifacts), re-verifies the
  published copy, and asserts no `PRIVATE KEY` material leaked. The private key
  is removed via trap unless `--keep` (which warns).
- `--publish` requires `--key` (persistent PEM) and refuses an ephemeral key.
  `--verify-only DIR` re-verifies a bundle, including the manifest digest chain
  and per-artifact hashes.
- Tested here:
  - dry-run: `SIGNING OK (dry-run, ephemeral key, openssl)`, verify-only OK,
    tamper test exits 1 (`sha256sum` mismatch),
  - publish with a persistent key: `SIGNING OK (publish, persistent key,
    openssl)`, verify-only OK, no private key in output,
  - publish without a key: exits 2 with an explicit refusal.
- Cosign: the installed cosign v2.4.1/v3.1.7 builds reject local PEM keys
  (`unsupported pem type`) and expect a signing config/KMS/OIDC flow. The
  script therefore uses openssl for the offline, reproducible path. Cosign should
  be used in an OIDC/KMS pipeline; do not claim a cosign-signed local-PEM dry run
  in this environment.
- Agent C handoff: sign the final release artifacts/checksums/SBOM that C
  produces (expected layout under `dist/`; confirm exact names/paths with C).
  The script accepts any flat artifact directory via `--artifacts`. The
  `v1.0.0-rc.1` GitHub release was signed on 2026-12-28 with a persistent
  local EC P-256 key; the signed bundle and SBOMs verify from the release.
  v1.0.0, v1.0.1, and v1.0.2 are signed/published with that persistent local
  key; production KMS/HSM/OIDC signing remains.
- Make usage: `make sign-release` is a dry run (it refreshes the dry-run bundle
  with `--force`). For a persistent-key publish:
  `make sign-release RELEASE_DRY_RUN=0 SIGN_EXTRA="--artifacts dist --key /path/key"`.
  Without `--key`, publish mode exits 2 and writes nothing. Verify any bundle
  with `./scripts/sign_release.sh --verify-only <dir>`.

## 5. Fuzzing of bridge contract and critical parsers

### Go native fuzz (`fuzz/bridge`)

- Target: `FuzzBridgeContractParse` over the bridge contract parser
  (`ParseContractDocument`): size/depth caps, duplicate-key rejection, unknown
  namespace rejection, required keys, and numeric sanity for
  `total_layers`/`dimension`/`max_frame_bytes`.
- Seeds: `fuzz/bridge/testdata/seeds/` (the six contract examples plus valid
  variants). Invalid cases are explicitly rejected in `TestInvalidInputsAreRejected`
  (truncated, duplicate keys, trailing data, deep nesting, oversized, wrong
  types, unknown schema).
- Bounded run: `make fuzz-go FUZZ_TIME=20s FUZZ_TIMEOUT=90s`.
- Observed result: `go test -fuzz` completed 20s-class runs with no failures; a
  15s run executed ~242k execs with new interesting units and no crash. The seed
  corpus and invalid-input tests pass in normal `go test`.

### Rust bounded harness (`fuzz/rust-harness`)

- Runs the real `ghostlink_core::protocol` frame parser (`FrameHeader::decode`,
  `FrameKind::try_from`, protocol version, CRC over payload) under
  `catch_unwind` over a generated corpus plus deterministic bounded mutations.
- Corpus: `scripts/gen_fuzz_corpus.py` writes 9 seeds (valid discovery/health,
  truncated header, bad CRC, unknown kind, bad version, empty, oversized payload,
  exact-max frame).
- Bounded run: `make fuzz-rust RUST_FUZZ_INPUTS=200`; observed
  `seeds=9 inputs=1800 accepted=14 rejected=1786 panics=0` (no panic; most
  mutations intentionally fail CRC/kind/size checks).
- This is a replay/mutation harness, not libFuzzer/cargo-fuzz (those are not
  installed); it is bounded and deterministic per seed/input count. It does not
  prove exhaustive coverage.

`make fuzz` runs both bounded jobs. CI runs them separately with a 15-minute job
timeout. The hardening workflow adds a longer bounded campaign (`fuzz-long`):
Go `-fuzztime=10m -timeout=15m` on `FuzzBridgeContractParse` and
`RUST_FUZZ_INPUTS=2000` (9 seeds => 18,000 inputs, `--max-frame 264`) via the
existing `make fuzz-go` / `make fuzz-rust` targets. Local evidence: a 120s Go
run passed with 3,478,054 execs and 38 new interesting units; a 200-input Rust
run passed with 1,800 inputs. These remain bounded, deterministic Go/Rust runs;
the Rust harness is not libFuzzer/cargo-fuzz coverage guidance (§8 item 4).

## 6. AGPL/copyleft gate and CI

- `scripts/check_core_licenses.py` now scans source **and manifest/lockfile**
  extensions (`.rs`, `.go`, `.toml`, `.mod`, `.sum`, `.lock`, `.json`,
  `.yaml`, `.yml`), skips generated `build/`/`dist/`/vendor/target trees, and
  ignores documentation prose (which may discuss licensing).
- `--self-test` proves the gate fails on an injected source/manifest leak, passes
  a clean tree, and does not scan prose. CI runs both the real gate and the
  self-test, so the gate cannot silently become a no-op.
- The generated `release/<version>/packaging-manifest.json` that explicitly
  records the separate AGPL plugin as "not bundled" is the only exempt generated
  path (it is packaging metadata, not core source). All other files under
  `release/`, including source, are scanned; the self-test places an AGPL source
  file there and confirms it is caught.
- `make verify` still runs the gate; `make security` adds the self-test.
- `.github/workflows/security.yml` adds blocking jobs for the license gate,
  SBOM generation/validation, bounded fuzzing, mTLS tests/demo, and a dry-run
  signing/verification check, with read-only contents permissions and artifact
  upload for the SBOM.

## 7. Phase 4 acceptance status

| Item | Status | Evidence |
| --- | --- | --- |
| mTLS reusable package + demo + tests | implemented | `make test-mtls`, `make mtls-demo` PASS |
| mTLS wiring into Gateway/control plane | implemented and e2e-tested | `control-plane/internal/tlscfg` + both mains; `make test-mtls-e2e` PASS (no-cert rejection, valid certs, Gateway→CP https link, no-CA fail-closed) |
| Cert generation/renewal/rotation docs | implemented/runner documented | `gen_certs.sh`, `--renew`, `SECURITY_ROTATION.md` |
| SBOM core + validation | implemented | `make sbom`/`sbom-check`, 3 files/1,043 components (521 core, 2 Go, 520 Rust) |
| SBOM plugin path | documented (separate AGPL artifact) | §3 command |
| Signed release dry-run/ephemeral | implemented/tested | `sign-release`, verify-only, tamper exit 1 |
| Persistent publish path | rc.1 published with local key | `--publish --key` OK; no-key exit 2; fresh-release verify-only OK; SBOMs attached |
| Fuzz Go/Rust compile and bounded runs | implemented | `make fuzz`, results §5 |
| AGPL gate intact + manifests/lockfiles | implemented | self-test and `make verify` |
| `security.yml` CI | added | license/SBOM/fuzz/mtls/sign jobs |
| `SECURITY_ROTATION.md` updated | implemented | §1–§9 |
| Production WAN/full-model/remote-plugin claims | none | §0, scope |

Final local verification (2026-12-29): `make verify` exit 0; `make security` exit 0
(license self-test, 176-file gate, 3-file/1,043-component SBOM, mTLS demo PASS,
Go fuzz 204,549 execs/9 interesting with no crash, Rust harness bounded run no
panic, dry-run signing/verification OK). v1.0.0–v1.0.2 were signed with a
persistent local EC P-256 key and their SBOMs attached; fresh GitHub release
downloads pass `--verify-only` and SBOM checks (13 artifacts for rc.1; 9 for
v1.0.2), with no private key in the release. v1.0.3 is signed/published from
`6f42241` (docs-only on `7051614`, manifest `dirty_tree: false`) with the same pinned
key and the same 9-artifact bundle shape. The post-v1.0.2 Helm fixes `d38e21d`
and `7051614` are in v1.0.3. Publish without
`--key` exits 2; publish with a key verifies; tampered bundles and invalid
SBOMs both exit 1; `security.yml` parses with jobs `license-gate`, `sbom`,
`fuzz`, `mtls`, `sign-release`.

## 8. Open risks and limitations

Status (2026-12-29, hardening wave): items 1-7 remain open risks/limits as
written. The five CI hardening candidates are implemented and gated
(§8.1); CI does not close the production PKI/HSM, live-revocation, or
coverage-guidance gaps below. No production WAN, full-model FL, remote-plugin,
KMS/HSM, or native arm64 claim is made by this wave.

1. mTLS is wired and e2e-tested; the remaining PKI risk is production CA/HSM
   governance and revocation, not call-site wiring (see §7). CI now checks the
   configuration/CI surface (CRL/OCSP references, key material, CRL freshness)
   but still has no revocation service or HSM (§8.1c).
2. No CRL/OCSP/revocation or HSM in the lab PKI; production needs an internal
   CA/HSM and revocation/expiry monitoring. CI checks that any referenced CRL
   is real/current and that configs do not claim checking without material;
   the lab still has no revocation list, so removal-from-trust is the control.
3. Cosign local-PEM flow is unavailable in the installed cosign builds; use
   OIDC/KMS/signing-config or the openssl script. This is a tool limitation.
4. Fuzzing is bounded and deterministic, not exhaustive; no libFuzzer/cargo-fuzz
   coverage guidance. A longer bounded campaign now runs in CI (Go 10m,
   Rust 2000 inputs/seed; §8.1d) and locally passed (120s Go: 3.48M execs,
   38 new interesting; 200-input Rust: 1,800 inputs). Corpus persistence/growth
   and coverage guidance remain advisable; the Rust harness is still a
   replay/mutation harness, not cargo-fuzz.
5. SBOM is an inventory; it does not scan for vulnerabilities. Dependency
   vulnerability scanning is now a separate gated job (§8.1e, osv-scanner with
   a CRITICAL/HIGH gate), but it is not a substitute for the SBOM inventory,
   and the Rust graph still includes dev/target dependencies.
6. No production WAN/full-model/remote-plugin claims; remote plugin remains
   post-v1.0/mTLS-only.
7. Agent C artifact names/paths and Agent A auth header/port assumptions must be
   confirmed before a real release bundle is signed.

### 8.1 Phase 4 hardening implemented in CI (2026-12-29, Agent-Security)

Implemented in a new workflow, `.github/workflows/security-hardening.yml`
(jobs `secret-scan`, `cert-expiry`, `pki-revocation`, `fuzz-long`, `deps-scan`;
read-only `contents: permission`, pinned tools verified against publisher
checksums, no secrets required, redacted SARIF artifacts). Scripts live in
`scripts/`; no existing workflow, Makefile target, or product path was modified.
`actionlint` passes on the workflow (v1.7.12, exit 0); all scripts pass
`py_compile` and their own self-tests locally.

| Item | Implementation | Gate / threshold | Local evidence (2026-12-29) | Limits / not claimed |
| --- | --- | --- | --- | --- |
| (a) Secret scanning/history | `scripts/secret_scan.py` + `scripts/secret_scan_allowlist.json`; gitleaks 8.30.1 installed in CI with publisher checksum verification; history pass (`--log-opts=--all`) + working-tree pass (`--no-git`), deduped by (rule, file, sha256(match)); redacted SARIF artifact | Any unallowlisted finding or stale allowlist entry exits 1; tool/usage error exits 2 (fail closed). Allowlist is content-addressed, not line-based | Self-test PASS (logic: allow, block, changed-bytes blocked, orphan entry stale; real tree 8 allowlisted / 0 leaks / 0 stale, exit 0). Real tree scan exit 0, SARIF 8 notes / 0 errors, no match text. Negative test: synthetic `ghp_` token in a temp repo exits 1 with value redacted and no secret in SARIF/log | gitleaks rule coverage, not a guarantee; GitHub push protection / secret-scanning API not enabled; allowlist entries are non-secret placeholders/known false positives and must be pruned when fixtures change. Nine current entries are documented in the allowlist with reasons |
| (b) Expiry monitoring | `scripts/cert_expiry_check.py` + `scripts/pki_common.py`; job generates a fresh lab PKI (`gen_certs.sh --days 90 --ca-days 3650`) and gates it at a 30-day threshold, then runs the self-test and `gen_certs.sh --check` | Expired or <30 days remaining, or chain verification failure, exits 1; unreadable/non-cert path exits 2 | Self-test PASS: 90d leaf passes, 1d leaf fails, backdated 2020 leaf fails, mixed set names offenders, non-cert file exits 2, wrong-CA chain exits 1, JSON summary correct. Real PKI: 4 certs (3x 90d leaves + 3650d CA) all OK/chains OK, exit 0; a `--days 1` PKI exits 1 | Lab/CI certificates only. No production store, ACME/renewal automation, or external expiry alerting; production CA/HSM governance remains open |
| (c) CRL/OCSP/internal-CA config checks | `scripts/pki_revocation_check.py` + self-test. Checks committed private keys/key material; CRL references (explicit `crl_file/path/location` or `*.crl`) must exist, parse, match the scan-root CA issuer, have `nextUpdate` in the future and `lastUpdate` within 30d; `http://` OCSP fails, `https://` is informational (external, not validated); enable flags without material fail; CRL from a different CA fails | Any failure exits 1; no CRL/OCSP configured is an explicit PASS with the documented lab-PKI/removal-from-trust statement | Self-test PASS 13/13 (clean, valid CRL, missing CRL, stale CRL, invalid CRL, http OCSP, https OCSP, enable-flag-without-material, committed key, wrong-CA CRL, CLI exit 0/1, plus the negative controls). Repo scan: PASS, "no CRL/OCSP/revocation configuration found" (lab PKI has no revocation service) | Configuration/CI checks only. No live OCSP/CRL fetching, CDP crawling, HSM, or production CA; lab PKI has no revocation service (removal-from-trust + reissue, SECURITY_ROTATION §4/§7). CRL issuer comparison is by DN (a CRL carries no CA cert) |
| (d) Longer fuzz campaign | `fuzz-long` job: `make fuzz-go FUZZ_TIME=10m FUZZ_TIMEOUT=15m` (target `FuzzBridgeContractParse`) and `make fuzz-rust RUST_FUZZ_INPUTS=2000` (9 seeds, `--max-frame 264`), job timeout 30m | Go bounded by `-fuzztime`/`-timeout`; Rust bounded by 2000 inputs/seed and the harness's 264-byte frame cap; job timeout 30m | Local: `make fuzz-go FUZZ_TIME=120s` PASS (3,478,054 execs, 38 new interesting, 2m1s); `make fuzz-rust RUST_FUZZ_INPUTS=200` PASS (1,800 inputs, 0 panics); the exact job bound `RUST_FUZZ_INPUTS=2000` PASS (18,000 inputs, 0 panics, max-frame 264); 30s Go run PASS (107,658 execs) | The Go target is coverage-guided but still bounded; the Rust harness is deterministic replay/mutation, not libFuzzer/cargo-fuzz, with no corpus persistence/growth and no coverage guidance. Exhaustive/coverage-guided fuzzing remains open (item 4) |
| (e) Dependency vulnerability scanning | `deps-scan` job installs osv-scanner 2.8.1 (publisher checksum verified), scans all lockfiles (root and `fuzz/rust-harness` Cargo.lock, Go modules, TS manifests), writes JSON, then `scripts/osv_gate.py` gates on CRITICAL/HIGH and writes SARIF; `--ignore` file for accepted IDs | Default `--fail-on critical,high`; UNKNOWN (no advisory severity) is reported but non-blocking; scanner exit outside 0/1, missing/malformed report, or missing ignore file exits 2 (fail closed) | Self-test PASS 12/12 (HIGH blocks, LOW/UNKNOWN do not, widening threshold blocks UNKNOWN, ignore works, missing ignore/malformed report/scanner exit 3 fail closed). Real scan: 3 findings, all RUSTSEC "unmaintained" UNKNOWN (chrono 0.4.46; gcc 0.3.55 in root and fuzz lockfiles) -> 0 gating, exit 0, SARIF 3 warnings | OSV data is point-in-time; no call-graph/reachability analysis (`--call-analysis` not enabled), no container/image scanning, no license scanning (separate SBOM/license gate), and no npm audit (no committed TS lockfile). Unmaintained crates are reviewed, not silently ignored |

Not implemented by this wave (deliberately, no scope expansion): live CRL/OCSP
fetching or a revocation service; production CA/HSM and key custody; automated
issuance/renewal; coverage-guided Rust fuzzing with corpus growth; Code
Scanning upload (SARIF is a workflow artifact because GitHub Code Scanning
requires GHAS/org setup); container/image and license scans; native arm64
CI execution.

## 9. Cross-agent interfaces and next steps

- **Agent A:** confirm Gateway :8000 and control-plane :8080, the edge API-key
  header/name, and whether internal TLS should wrap the existing HTTP servers.
  Integrate `mtls.Config`/middleware on internal routes; add fail-closed tests.
- **Agent C:** confirm final artifact directory/names (`dist/*`, checksums, SBOM)
  and Docker image digest/signing handoff; then run
  `scripts/sign_release.sh --publish --artifacts <dir> --key <secret>`.
- **Agent E:** link this document/rotation runbook from operator/architecture docs
  without changing the bridge schema; keep plugin SBOM separate.
- **Parent:** run `make security` and `make verify` on the integrated tree, review
  diffs, and decide the real signing identity (persistent key vs cosign/OIDC)
  before tagging a release (v1.0.3, the post-v1.0.2 Helm fix release from `6f42241`,
  or any later release).

Phase 4 hardening candidates status (2026-12-29): CI secret scanning/history
checks, expiry monitoring, CRL/OCSP/internal-CA configuration checks, longer
fuzz campaigns, and dependency vulnerability scanning are implemented in
`.github/workflows/security-hardening.yml` + `scripts/` and evidenced in §8.1.
Remaining (still open, and not closed by CI): production CA/HSM governance and
live revocation/issuance, coverage-guided fuzzing/corpus growth, Code Scanning
upload, container/image and license scans, and any production WAN/full-model/
remote-plugin claim (explicitly out of scope).