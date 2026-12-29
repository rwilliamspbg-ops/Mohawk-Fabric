# Mohawk Fabric v1.0.3 — Release Readiness Report

> **Historical (2026-12-29).** This report covers the v1.0.3 release and the
> v1.0.4 candidate. v1.0.4 (`816c572`) and v1.0.5 (`d866540`) are signed,
> published, and tagged; v1.0.5 is the latest release. Use the current status
> in `docs/PRODUCT_SCOPE.md` (v1.0.5 addendum) and `docs/WBS-v1.0.md` (v1.0.5
> addendum, release checklist) for post-v1.0.5 work. This file is retained for
> the historical v1.0.3/v1.0.4-candidate record and should not be treated as
> the current release gate.

Date: 2026-12-29 (PST)
Repo: `/home/ryan/Mohawk-Fabric` (`main`; `v1.0.0`, `v1.0.1`, `v1.0.2`, and
`v1.0.3` signed and published). v1.0.2 is from commit `816f71f` and is recorded
in its `manifest.json`; v1.0.3 is from the docs-only commit `6f42241` on top of the
code/clean commit `7051614`, and its packaging manifest records `6f42241` with
`dirty_tree: false`. The Helm Gateway coverage fix (`d38e21d`, PR #6) merged
after v1.0.2 and ships in v1.0.3; `7051614` makes the Helm coverage image check
chart-version-aware. Pre-release `v1.0.0-rc.1` also exists.

Scope: Apache-2.0 core; optional separate AGPL-3.0 AF_XDP plugin; FL Beta only
(tiny/LoRA, 2–3 LAN clients).

**v1.0.4 candidate (cleanup wave, 2026-12-29):** the cleanup wave closes the
documented non-blockers — Gateway `/api/jobs` and `/api/federation/rounds/latest`
(51/51 live, 40/40 client, gateway tests), the five §8 CI hardening jobs
(`security-hardening.yml`, self-tests/real scans), toolchain 1.27.2 pin +
binary/image SBOM provenance (5 files/1,162 components), and arm64 qemu PASS
with the v1.0.3 signed tarball. v1.0.4 is packaged/signed/tagged/published after
the final gates; the clean download verify/URL are filled in the v1.0.4 release
notes after publication. v1.0.3 remains the last published release until then.

**Verdict: v1.0.3 — released; v1.0.2 remains published.** Integration,
real-inference E2E, mTLS, packaging, arm64 qemu execution, and live SDK
conformance are green. The Gateway/control plane, packaging, security hooks,
SDKs, and GUI work are implemented; real inference now runs through the Gateway
against a GGUF model via a thin bridge adapter (`make gateway-e2e-real`, PASS),
mTLS is wired into both listeners (`make test-mtls-e2e`, PASS, including the
Gateway→control-plane mTLS link and fail-closed startup), arm64 binaries execute
under qemu-user (`make test-arm64-qemu`, PASS 2026-12-29 rerun with the v1.0.3
signed arm64 tarball, exit 0; qemu-aarch64-static 8.2.2 from the Ubuntu
`qemu-user-static` .deb without installing because `qemu-user-static` has no
candidate in resolute), and all four
SDK suites run against a real Gateway (`make sdk-conformance-live`, 24/24 core
checks; mock 9/9). v1.0.0 was packaged with `dirty_tree: false`, signed with the pinned EC P-256 key
(fingerprint `B3:CB:33:04:...:DF:D5`), and published with 9 signed artifacts;
v1.0.1 re-signs the fixed tree with the same key, v1.0.2 re-signs with the same
key using the fixed signing default (VERSION resolved from the release VERSION
file, so no 0.1.0 mislabel), and **v1.0.3 is released from the docs-only commit
`6f42241` on top of the code/clean commit `7051614`** (Helm coverage image check made
chart-version-aware), with the packaging manifest recording `6f42241` and
`dirty_tree: false`. Remaining: native arm64 hardware (qemu is not native), image/CI toolchain
parity (Dockerfile base image is floating), and the Phase 2 harness (not rerun
in this integration). The FL Beta full real gate was rerun 2026-12-29 after
provisioning `/tmp/flvenv312` and the CPU llama.cpp build: PASS 6/6 scenarios,
445 PASS lines, 0 failed/notes/unverified (205 scenario checks). Helm Gateway
coverage is resolved in `d38e21d` (post-v1.0.2) and the `7051614` Helm check
fix is in v1.0.3. See §4 and §6. A GitHub
pre-release `v1.0.0-rc.1` was published 2026-12-28 with a local EC P-256
signature and attached SBOMs. The post-publication clean download verify and
GitHub release URL are run by the parent after `6f42241` and are recorded in
"Post-publication clean download verify" below; this report does not claim them.

---

## 1. What is delivered

| Area | State | Evidence |
| --- | --- | --- |
| Go control plane `:8080` | Implemented: strict node registry, deterministic placement planning/validation with Rust parity, federation status/metrics proxy, health/version/metrics | `control-plane/main.go`, `internal/placement`, `docs/CONTROL_PLANE.md`; `make verify` + `make test-gateway` |
| Gateway `:8000` | Implemented: API-key/admin auth, routing, one-attempt fail-closed, audit JSONL, Prometheus metrics, model/node registry, deterministic full-model replica placement, OpenAI-compatible `/v1/chat/completions` (non-stream + SSE with `[DONE]`), `/v1/models`, `/ready`, `/health`, `/version`, plugin/federation status, optional mTLS (client certs required) | `control-plane/cmd/gateway`, `internal/gateway`, `docs/API.md`; `make test-gateway`; `scripts/gateway_e2e.sh` PASS; `make gateway-e2e-real` PASS with a real GGUF model through a bridge adapter; `make test-mtls-e2e` PASS |
| FL coordinator | Integrated, not reimplemented: `cmd/federationd` (:8081) remains the only FL component; control plane proxies status/metrics with bearer auth/3 s timeout/503 | `control-plane/cmd/federationd`; `docs/API.md` §1 |
| Packaging / install | `install.sh` (build/tarball/release-url/uninstall/check), Dockerfile + Compose (control plane + optional Gateway + mock/external workers), K8s manifests, Helm chart, release build/check, clean-room script | `install.sh`, `Dockerfile`, `docker-compose*.yml`, `deploy/`, `docs/PHASE5_INSTALL.md`; `make package-check` |
| Security / supply chain | Reusable mTLS Go package + lab PKI/rotation tooling, **mTLS wired into both listeners with an e2e gate** (Gateway→control-plane https link, no-cert rejection, TLS-without-CA startup failure), CycloneDX SBOM generator, bounded Go/Rust fuzz, signing/verify script (openssl; cosign documented for OIDC/KMS), extended AGPL/copyleft gate, Phase 4 docs, security workflow | `security/mtls`, `control-plane/internal/tlscfg`, `scripts/test_mtls_e2e.sh`, `fuzz/`, `scripts/sbom.py`, `scripts/sign_release.sh`, `scripts/gen_certs.sh`, `docs/PHASE4_SECURITY.md`; `make security` and `make test-mtls-e2e` PASS |
| SDKs | Go/Rust/Python/TypeScript thin clients, strict contract v1.0.0 parsing, canonical JSON/digest/signature checks, shared mock Gateway, conformance suite, micro-benchmark | `sdk/`, `docs/SDK.md`; `make sdk-conformance` 9/9 |
| GUI | Implemented: read-only dashboard, mock/static server, 10-check smoke, headless screenshots, live Gateway proxy; `/api/jobs` and FL-round-detail gaps fall back/state explicitly | `gui/`, `docs/GUI.md`; `make test-gui` 10/10 |
| Docs | API/control-plane, Phase 4/5, packaging dependencies, operator quickstart, outsider architecture, benchmarks, clean-room companion, SDK, WBS, this report | `docs/` |

**Not claimed:** sharded/multi-node tensor-split **execution** through the
Gateway (planning only; v1.0/v1.0.3 execute full-model replicas); production
WAN; full-model FL/pre-training; native arm64 hardware (arm64 binaries execute
under qemu-user; qemu is not native hardware); clean-tag build/publish of
post-v1.0.2 changes beyond v1.0.3 itself; production security audit. v1.0.2 and
v1.0.3 are packaged, signed, and published from clean commits with
`dirty_tree: false` (`816f71f` and `6f42241`, respectively).
Real inference through the Gateway is now demonstrated (`make gateway-e2e-real`)
with a real GGUF model via a thin bridge adapter to an OpenAI-compatible
upstream; mTLS is wired and e2e-tested.

---

## 2. Verification evidence (rerun, 2026-12-29)

| Command | Result | Notes |
| --- | --- | --- |
| `make verify` | **exit 0** | lint (rustfmt/clippy `-D warnings`, go vet), Go+Rust tests, contract 6 examples/8 artifacts, license gate 176 files |
| `make test-gateway` | **exit 0** | auth missing/wrong 401, routing/OpenAI shape, deterministic placement, fail-closed no in-flight retry (worker hit count 1), failover to healthy replica, streaming SSE/`[DONE]` incl. `TestGatewayStreamsIncrementally` (`statusRecorder.Flush` delegation), validation, audit redaction, metrics, admin key, federation/plugin status, no-workers/capacity, `/ready`; placement parity with Rust error strings |
| `make two-node` | **exit 0** | rerun 2026-12-29: `stories15M-q4_0`, two RPC workers, 4/3 layer split (7 layers), content/usage present; log `/tmp/two-node-run.log` |
| Post-v1.0.2 fixes (`6e57194`) | **exit 0 / PASS** | Gateway `statusRecorder.Flush` + incremental streaming regression; SDK live harness port preflight/`require_alive`/version==VERSION; license content-aware exemption self-test (a manifest naming AGPL without a "not bundled" marker is scanned); CI Helm v3.16.3/setup-go/permissions; docs alignment |
| `make gateway-e2e-real` | **exit 0** | real inference through the real Gateway: qwen2.5-coder:3b via an OpenAI-compatible upstream and `scripts/real_worker.py` bridge adapter; non-stream and SSE `[DONE]` both contain the model answer ("Paris"), usage present, worker-loss fail-closed 502/503 + `Retry-After: 2` with no in-flight retry; no stub content in real mode |
| `make test-mtls-e2e` | **exit 0** | control plane and Gateway require client certs (no-cert rejected), valid cert accepted, Gateway→control-plane https mTLS link returns `/api/federation/status` 200, and a Gateway with TLS but no client CA refuses to start (fail-closed) |
| `make test-gui` | **exit 0, 10/10** | self-contained HTML, assets/endpoint wiring, public endpoints, auth 401/200 with both headers, 3-node shape, optional plugin, federation + FL round 2/3, 3 jobs, audit limit, unknown 404 |
| `gui/test_live_proxy.py` | **33/33 passed, 0 failed** | trusted (no `GATEWAY_ADMIN_KEY`) and strict (`GATEWAY_ADMIN_KEY` set) live proxy matrices plus fixture scenarios; asserts `/api/jobs` and `/api/federation/rounds/latest` 404 and the audit/no-round fallbacks |
| `node gui/test_client_fallback.js` | **9/9 checks passed** | real `gui/js/api.js` + `gui/js/app.js` in a DOM stub against the live proxy; strict mode expects the X-Admin-Key 401 note |
| `scripts/sdk_conformance_live.sh` preflight | exit 0 | refuses in-use ports, `require_alive` per process, Gateway `/version` == `VERSION`; mock suite remains strict 9/9 |
| `scripts/gateway_e2e.sh` | **PASS twice** | builds CP+Gateway+stub worker; asserts auth/routing/OpenAI/streaming/audit/metrics/federation-disabled; stops worker and asserts fail-closed 502/503 + `Retry-After: 2` + `/ready` 503. Uses ephemeral ports; a stale clean-room control plane on :18081 caused one false 502 before the fix. Real mode: `GATEWAY_E2E_REAL_WORKER=1` starts the bridge adapter and asserts real model output; `GATEWAY_E2E_WORKER_URL` uses an external worker and skips only the fail-closed phase (not owned by the script) |
| `make gateway-smoke` | exit 0 | release-built CP+Gateway+stub worker: health/version, auth, node/model registration, `/v1/models`, chat completion, `/ready` |
| `make docker-smoke` | **exit 0** | Docker build/smoke: CP+Gateway+mock worker, auth 401, registration, `/ready`, `/v1/models`, chat, non-root |
| `make sdk-conformance` | **exit 0, 9/9** | Python 6/6 examples, 8/8 negatives, 9/9 integration; Go 6/6, 8/8, 15/15; Rust 6/6, 8/8, 40/40; TS 6/6, 8/8, 26/26; per-SDK test suites and compile checks |
| `make security` | **exit 0** | license self-test + 176-file gate (0 hits); SBOM 3 files/1,043 components (521 core, 2 Go, 520 Rust); mTLS demo PASS + 3 negative paths; Go fuzz 204,549 execs/9 interesting, no crash; Rust bounded harness no panic; signing dry-run + verify OK |
| rc.1 release signing/SBOM | **PASS** | persistent local EC P-256 key; 13-artifact manifest; fresh GitHub release `--verify-only` OK; SBOM 3 files/1,043 components; no private key in release |
| Final release signing dry-run | **PASS** | `VERSION=1.0.0` sign/verify over `release/1.0.0` (9 artifacts, manifest OK); tampered copy detected; ephemeral key, not for publication |
| `make package-check` | **exit 0** | current `release/1.0.2` (control-plane + Gateway): tarball checksums/layout/no weights/paths, amd64+arm64 ELF, Gateway full-stack smoke with mock worker |
| `make helm-gateway-check` | **exit 0** | default render 2 Deployments/2 Services/0 Jobs/no Gateway; enabled render 3 Deployments/3 Services/1 Job/1 Secret; Gateway core image, MF_SERVICE=gateway, :8000, CP URL, secret refs, `/ready`/`/health`, registration Job |
| `make test-arm64-qemu` | **exit 0, PASS** | rerun 2026-12-29 with the signed v1.0.3 tarball: `ARM64_TARBALL=release/1.0.3-signed/mohawk-control-plane_1.0.3_linux_arm64.tar.gz` and `QEMU_AARCH64=<qemu-aarch64-static 8.2.2 from the qemu-user-static .deb>` `make test-arm64-qemu`; arm64 CP `/health` 200, Gateway `/ready` 200, full chat completion with usage (5 tokens); native hardware not run |
| `make cleanroom` | **PASS (0 failures / 0 skips) with Gateway** | rerun 2026-12-29; log `deploy/evidence/clean-room.log`; includes tarball Gateway install, Docker CP+Gateway, kubectl optional gateway, Helm (default 2/2 and enabled 3/3 + Secret/Job), and weight/AGPL/path scans; release check uses 1.0.2 artifacts and includes the Gateway full-stack smoke |
| Real Phase 2 / FL full real | Phase 2 **not rerun in this integration**; FL full real **RERUN PASS 6/6, 445 PASS lines, 0 failed/notes/unverified** | `make phase2` needs a separate RPC-enabled llama.cpp/GGUF harness (not invoked here). `make fl-beta-full` rerun 2026-12-29 after provisioning `/tmp/flvenv312` (Python 3.14, torch 2.16.0+cpu, transformers 5.27.1, peft 0.22.0) and `/home/ryan/.local/llama/src/build/bin/llama-server` + `convert_lora_to_gguf.py`; per-scenario summary 46/39/43/10/23/44 (205 checks); log `/tmp/fl-full-run.log` |

The new Gateway/packaging/security/SDK gates above were rerun by the Parent after
all sub-agent edits. The FL full real gate was rerun 2026-12-29 after
provisioning `/tmp/flvenv312` and the CPU llama.cpp build (`make fl-beta-full`:
6/6, 445 PASS lines, 0 failed/notes/unverified). Phase 2 (`make phase2`) is not
rerun in this integration; it remains a separate RPC/GGUF harness. That is a
harness scope limitation, not a test failure.

---

## 3. Release checklist

### P0 — production control plane + Gateway

- [x] Control plane `:8080` replaces the skeleton; strict registry/placement/federation proxy; `docs/CONTROL_PLANE.md`
- [x] Gateway `:8000` auth/routing/audit/metrics/OpenAI API; `docs/API.md`
- [x] Integration tests with fake worker; fail-closed/no-retry; streaming (incl.
      `TestGatewayStreamsIncrementally` guarding `statusRecorder.Flush`);
      audit/metrics/admin/ready
- [x] 2-node split inference rerun 2026-12-29 (`make two-node`, exit 0:
      `stories15M-q4_0`, 4/3 layer split, content/usage)
- [x] `make verify` and `make test-gateway` green; `gateway_e2e.sh` PASS
- [x] Real-inference end-to-end through Gateway with a GGUF model: `make gateway-e2e-real` PASS (qwen2.5-coder:3b via a thin bridge adapter to an OpenAI-compatible upstream; non-stream + SSE + worker-loss fail-closed)

### P0 — packaging / clean-room

- [x] `install.sh`, Dockerfile/Compose, K8s, Helm, release build/check, clean-room script; `package.py` builds/smokes both `mohawk-control-plane` and `mohawk-gateway`; `docs/PHASE5_INSTALL.md` covers the Gateway
- [x] `make package-check`, `make gateway-smoke`, and `make docker-smoke` green; packaging manifest includes the Gateway component
- [x] Full clean-room PASS (0 failures / 0 skips) with Gateway (rerun 2026-12-29)
- [x] v1.0.2 clean build/tag/sign/publish: manifest records `dirty_tree: false`
- [x] Helm fix `d38e21d` clean package/sign/tag/publish for v1.0.3 (release commit `6f42241`, docs-only on `7051614`; manifest `dirty_tree: false`, signed/published)

### P1 — GUI

- [x] Dashboard, 10-check smoke, `docs/GUI.md`, headless screenshots, live Gateway proxy
- [x] Live proxy gate `gui/test_live_proxy.py` 33/33 (trusted + strict + fixtures)
      and `gui/test_client_fallback.js` 9/9; SDK live harness preflight
      (port-in-use refusal, `require_alive`, Gateway `/version` == VERSION)
- [x] Gateway `/api/jobs` and `/api/federation/rounds/latest` remain undefined;
      documented fallbacks (`/api/audit`, no-round message) are implemented and
      `make test-gui` passes 10/10 (non-blocking)

### P1 — security / supply chain

- [x] mTLS package/lab PKI/rotation tooling, SBOM, fuzz, signing/verify, AGPL gate, Phase 4 docs
- [x] `make security` green (dry-run signing)
- [x] Wire mTLS into Gateway/control plane (`control-plane/internal/tlscfg` + both mains); `make test-mtls-e2e` PASS: both listeners require client certs, the Gateway→CP https link works, and TLS-without-CA refuses to start
- [x] Sign the final clean artifact set with a pinned key/OIDC flow; verify and publish (pinned EC P-256 key, fingerprint `B3:CB:33:04:...:DF:D5`, bundle `release/1.0.2-signed`, verify OK; v1.0.2 is tagged/published)
- [x] Arm64 execution via qemu-user — PASS 2026-12-29 (`make test-arm64-qemu`, rerun this pass with the v1.0.3 signed tarball, exit 0): arm64 CP+Gateway run, `/health` 200, `/ready` 200, chat completion with usage; qemu-aarch64-static 8.2.2 from the Ubuntu `qemu-user-static` .deb extracted without installing (`qemu-user-static` has no candidate in resolute); native hardware not run. Helm Gateway coverage is resolved post-v1.0.2 in `d38e21d` (not in v1.0.2; see item 5).

### P1 — SDKs / docs / FL polish

- [x] Go/Rust/Python/TS clients + conformance + mock + docs; `make sdk-conformance` 9/9
- [x] Cross-SDK live conformance against a real CP+Gateway+worker: `make sdk-conformance-live` 24/24 core integration checks (6/6 per SDK); mock-only fault injection stays in the mock suite
- [x] FL Beta full real gate rerun 2026-12-29 after provisioning `/tmp/flvenv312` + CPU llama-server: `make fl-beta-full` 6/6, 445 PASS lines, 0 failed/notes/unverified (per-scenario summary 46/39/43/10/23/44; fast 2D 14/14, 2 notes)
- [x] FL Beta remains within tiny/LoRA/2–3 LAN scope; no WAN/full-model claims (scope guardrail)

### Parent / release mechanics

- [x] Decide scope for sharded execution: planning-only; tensor-split execution is post-v1.0, and PRODUCT_SCOPE/README say so.
- [x] v1.0.2 clean commit, `make package`, `make security` on final artifacts, `make cleanroom`, sign/verify/tag/publish (manifest `dirty_tree: false`)
- [x] Post-v1.0.2 fixes (`6e57194`) verified: Gateway SSE Flush/incremental streaming regression; SDK harness preflight/version assertion; license content-aware exemption/self-test; GUI live 33/33 + fallback 9/9; CI Helm v3.16.3/setup-go/permissions; docs alignment
- [x] Helm fix `d38e21d` clean package/sign/tag/publish for v1.0.3 (release commit `6f42241`, docs-only on top of the code/clean commit `7051614`, which includes the Helm check script version fix; code/hardening/chart/docs in `6e57194`; clean `make package`/`package-check`/`docker-smoke`/`gateway-smoke`/`cleanroom` and `make fl-beta-full` re-run; v1.0.3 released)
- [x] Update README/phase tables/WBS/release notes with v1.0.2 counts and the v1.0.3 released state (`6f42241`, code/clean commit `7051614`); FL full real gate rerun 6/6 (445 PASS lines) on `7051614`

---

## 4. Remaining risks / gaps (ordered)

1. **RESOLVED — real inference runs through the Gateway.** `make gateway-e2e-real`
   PASSes with qwen2.5-coder:3b via `scripts/real_worker.py` (a thin bridge
   adapter to an OpenAI-compatible upstream): non-stream and SSE `[DONE]` both
   contain the model answer, usage is present, and worker loss yields fail-closed
   502/503 + `Retry-After: 2` with no in-flight retry. Stub mode remains the
   offline plumbing gate; external-worker mode is supported (`GATEWAY_E2E_WORKER_URL`,
   with the unowned fail-closed phase printed as SKIP).
2. **DECIDED — sharded execution is planning-only for v1.0.** Placement builds
   and validates sharded plans, but the Gateway/control-plane runtime executes
   full-model replicas. `PRODUCT_SCOPE.md` and the README now say tensor-split
   execution is post-v1.0; the Phase 2 harness runs llama.cpp directly, not
   through the Gateway. This is an explicit scope decision, not a silent lie.
3. **RESOLVED — mTLS is wired into both listeners.** `control-plane/internal/tlscfg`
   uses the reusable `security/mtls` package; any TLS configuration requires a
   client CA and mutual certificates, and an https control-plane URL requires
   client-certificate material. `make test-mtls-e2e` PASSes: no-cert rejection
   on both servers, valid-cert acceptance, the Gateway→CP https mTLS link, and
   fail-closed startup when TLS has no CA. Remote plugin remains post-v1.0/mTLS-only.
4. **SIGNED AND PUBLISHED — clean-tag packaging done for v1.0.0–v1.0.3;
   v1.0.3 is from `6f42241` (docs-only on `7051614`).** Each release
   commit (recorded in the bundle's `manifest.json`) was packaged with
   `dirty_tree: false`, signed with the persistent pinned EC P-256 key
   (certificate fingerprint `B3:CB:33:04:B1:D5:07:B9:C7:09:52:EF:6A:C8:54:AC:AF:65:67:5A:C7:5C:A3:22:D2:3B:83:CB:90:E0:DF:D5`),
   and `scripts/sign_release.sh --verify-only release/1.0.0-signed` passes
   (9 artifacts, no private key material). The tagged `v1.0.0` and GitHub release
   carry the signed tarballs, `SHA256SUMS` + signature, manifest + signature, and
   `signing.crt`. Rotation is documented in `docs/SECURITY_ROTATION.md`; the key
   is a local pinned key, not KMS/HSM/OIDC. v1.0.1 was re-signed with the same
   pinned key after the `/v1/models` fix; its bundle is `release/1.0.1-signed`
   (commit/dirty flag recorded in its manifest). v1.0.2 re-signs with the same
   key using the fixed signing default (VERSION resolved from the release
   VERSION file); its bundle is `release/1.0.2-signed`, and the v1.0.0/v1.0.1
   bundles remain available. v1.0.3 is signed/published from `6f42241` (the docs-only
   commit on top of `7051614`) with the same 9-artifact bundle shape, pinned
   EC P-256 key, and no private key in the bundle; the parent records the
   bundle path at packaging.
5. **RESOLVED (post-release) — arm64 execution via qemu-user.** `make
   test-arm64-qemu` runs the released arm64 control plane + Gateway under
   qemu-aarch64 with a mock worker; rerun 2026-12-29 with the v1.0.3 signed
   tarball (`ARM64_TARBALL=release/1.0.3-signed/…arm64.tar.gz`,
   `QEMU_AARCH64` pointing at qemu-aarch64-static 8.2.2 from the Ubuntu
   `qemu-user-static` .deb without installing), exit 0, `/health` 200,
   `/ready` 200, full chat completion with usage. The script still defaults to
   the v1.0.0 tarball, so pass `ARM64_TARBALL` for current checks;
   `qemu-user-static` has no candidate in resolute, which is why the gate uses
   the noble `qemu-user-static` .deb extracted without installing. Native arm64
   hardware is still not run here.
   **RESOLVED (post-v1.0.2, merged `d38e21d`) — Helm Gateway coverage.** The chart
   now renders the Gateway when `gateway.enabled=true`: the core image with
   MF_SERVICE=gateway (:8000), a placeholder secret (replace before use or use
   an ExternalSecret/SealedSecret), and a one-shot registration Job that
   registers the mock worker. The default remains control plane + workers.
   `scripts/helm_gateway_check.sh` (and the cleanroom) assert the default
   2/2 and the enabled 3/3 + Secret/Job, including the core image, CP URL,
   secret refs, probes, and registration endpoints. `make helm-gateway-check`
   passes (exit 0). This change is **not in v1.0.2** and ships in v1.0.3;
   `7051614` makes the coverage check chart-version-aware, so the 1.0.3 chart
   bump passes. The optional plain manifests remain an alternative.
6. **GUI endpoint gaps (non-blocking for delivery).** The dashboard is delivered
   and passes 10/10 against the mock and a live Gateway proxy, but it falls back
   to `/api/audit` when `/api/jobs` is absent and shows a no-round message when
   `/api/federation/rounds/latest` is unavailable. Adding those two Gateway routes
   would remove the degradation; the current behavior is documented, not hidden.
7. **DONE — live SDK conformance mode (`make sdk-conformance-live`).** All four
   SDK suites (manifest, examples, negatives, integration) run against a real
   control plane + Gateway + worker built from source; integration covers
   health/version/models/chat/stream parity/anonymous 401. 2026-12-29: 24/24
   integration checks (6/6 per SDK), exit 0; the mock suite is 9/9 with
   15/15 integration for Go/Rust/TS and 9/9 for Python. Live mode covers the
   core integration path; mock-only fault injection (503/no-retry, optional 404s)
   stays in the mock suite, and the Gateway fail-closed path is covered by
   `make gateway-e2e-real`. The live run exposed a real Gateway bug:
   `/v1/models` emitted `created: -62135596800` (zero time) for models loaded
   without `created_at`, which the Rust SDK's u64 parser rejected. Fixed in
   `control-plane/internal/gateway/server.go` with regression test
   `TestOpenAIModelsZeroCreatedUsesNow`; `make test-gateway` passes. Fixed and
   shipped in v1.0.1 (signed/published); v1.0.0 predates the fix.
   The live harness waits for the control plane `/health`; the SDK live
   health/version checks accept the Gateway's release `version` (the Gateway
   exposes `version`, not `contract_version`), while mock checks stay strict.
   The harness also refuses in-use ports, requires each process to stay alive,
   and asserts the Gateway version equals `VERSION` (`6e57194`), so it fails
   fast instead of testing a foreign/stale service.
8. **RESOLVED — FL Beta full real gate rerun (`make fl-beta-full`).** With
   `/tmp/flvenv312` (Python 3.14, torch 2.16.0+cpu, transformers 5.27.1,
   peft 0.22.0) and the CPU llama.cpp build
   (`/home/ryan/.local/llama/src/build/bin/llama-server` +
   `convert_lora_to_gguf.py`) provisioned on 2026-12-29, the gate passes
   6/6 scenarios with 445 PASS lines, 0 failed/notes/unverified. Per-scenario
   summary counts: real-1 FedAvg 46, real-2 median/outlier 39, real-3 MultiKrum
   43, real-4 determinism 10, real-5 restart/auth/metrics/tamper 23, real-6
   negatives 44 (205 scenario checks); the 445 count includes the fast 2D
   harness (14/14, 2 notes), preflight/engine assertions, and per-scenario PASS
   lines. Exit 0; log `/tmp/fl-full-run.log`. This was previously carried from
   prior work; it is now a fresh rerun on the current tree.
9. **SBOM/fuzzing scope.** SBOM coverage now includes built-binary provenance and
   container-image inventories (`scripts/sbom.py binary`/`image`, pinned syft
   1.19.0), but SBOMs remain inventories, not vulnerability scans (grype is
   Agent-Security's), and fuzzing is bounded/deterministic, not exhaustive. No
   CRL/OCSP/revocation, HSM, or production CA governance; lab PKI only.
10. **Toolchain.** CI and `.tool-versions` pin Go 1.27.2; the host default 1.26.8
    builds via `GOTOOLCHAIN=auto` (verified). The Docker build still uses floating
    `golang:1.27-bookworm` (1.27.5), so image binaries differ from CI 1.27.2
    builds by hash; pin the Dockerfile base for parity.
11. **Release hygiene.** `release/` and `control-plane/build/` are build output
    (gitignored). v1.0.2 was built, tagged, signed, and published from clean
    commit `816f71f` (`dirty_tree: false` in the 1.0.2 manifest), and v1.0.3
    from `6f42241` (the docs-only commit on top of `7051614`; manifest records `6f42241`,
    `dirty_tree: false`). The post-v1.0.2 Helm fix in `d38e21d` and the
    `7051614` Helm check fix are both in v1.0.3.

---

## 5. Exact clean-room / verification commands

From the repo root:

```sh
# Default gates
make verify
make test-gateway
make test-gui
make sdk-conformance
make security

# Packaging + clean-room (full; Docker/K8s/Helm when available)
make package
make package-check
make cleanroom
# quick, no Docker:
make cleanroom-quick

# Gateway E2E: stub worker (plumbing only) or real GGUF model through a
# thin bridge adapter to an OpenAI-compatible upstream (default Ollama).
bash scripts/gateway_e2e.sh                                  # stub
GATEWAY_E2E_REAL_WORKER=1 bash scripts/gateway_e2e.sh         # real model output
make gateway-e2e-real                                        # same via make
make test-mtls-e2e                                           # mTLS e2e + fail-closed

# Optional: external bridge worker (the fail-closed phase is skipped because
# the script does not own that worker).
# GATEWAY_E2E_WORKER_URL=http://127.0.0.1:PORT ./scripts/gateway_e2e.sh
```

Manual install/clean-room smoke (no author-local paths):

```sh
tmp=$(mktemp -d)
./install.sh --build --prefix "$tmp/prefix"
"$tmp/prefix/bin/mohawk-control-plane" --help 2>&1 | head -5   # if supported
# or from the release tarball:
# tarball=release/1.0.2/mohawk-control-plane_1.0.2_linux_amd64.tar.gz
# sha256sum -c SHA256SUMS   # in release/1.0.2
# ./install.sh --tarball "$tarball" --prefix "$tmp/prefix"
"$tmp/prefix/bin/mohawk-control-plane"   # default :8080
curl -fsS http://127.0.0.1:8080/health
curl -fsS http://127.0.0.1:8080/version
```

Gateway smoke (after `make gateway`):

```sh
make gateway
./control-plane/tmp/mohawk-control-plane &
GATEWAY_API_KEYS='dev-key-1' GATEWAY_ADMIN_KEY='dev-admin' \
  ./control-plane/tmp/mohawk-gateway &
curl -fsS http://127.0.0.1:8000/health
curl -fsS -H 'X-API-Key: dev-key-1' http://127.0.0.1:8000/v1/models
```

`make cleanroom` is the authoritative Phase 5 check: it snapshots the working
tree (excluding build outputs/VCS/fixtures/weights), builds/installs in a
clean `golang:1.27` container with `env -i`, installs the release tarball with
no toolchain, builds/smokes the Docker image, dry-runs K8s, renders Helm, and
scans for weights/AGPL/author-local paths. It writes `deploy/evidence/clean-room.log`
and exits non-zero on hard failures. SKIPs are reported, not passed.

---

## 6. Go / no-go recommendation

**v1.0.3 is the current release: packaged, signed, and published from the
docs-only commit `6f42241` on top of the code/clean commit `7051614`**; v1.0.2
(`816f71f`) remains published and unchanged. The sharded-planning-only scope
decision remains; Helm Gateway coverage is resolved in `d38e21d` (post-v1.0.2)
and `7051614` makes the coverage check chart-version-aware, and both ship in
v1.0.3. Real inference, mTLS, arm64 qemu execution (PASS 2026-12-29, rerun with the
v1.0.3 signed tarball under qemu-aarch64-static 8.2.2 from the Ubuntu
`qemu-user-static` .deb without installing; `qemu-user-static` has no candidate in
resolute), and live SDK conformance are green.
The FL Beta full real gate was rerun 2026-12-29 after provisioning
`/tmp/flvenv312` and the CPU llama.cpp build: PASS 6/6 scenarios, 445 PASS
lines, 0 failed/notes/unverified (205 scenario checks). Phase 2 (`make phase2`)
is not rerun in this integration; it remains a separate RPC/GGUF harness.

Release mechanics:

1. v1.0.2 — complete: clean commit `816f71f`, `make package`, `make package-check`,
   `make cleanroom` with Gateway, `make security`, sign/verify/tag/publish
   (`release/1.0.2-signed`, manifest `dirty_tree: false`).
2. v1.0.3 — released from `6f42241`: the docs-only commit on top of
   `7051614` (code/clean commit, Helm coverage image check made
   chart-version-aware). Parent runs `make package`, `make package-check`, full
   `make cleanroom` with Gateway, `make security`, sign/verify/tag/publish
   (`release/1.0.3-signed`, manifest records `6f42241`, `dirty_tree: false`), then
   appends the post-publication clean download verify and GitHub release URL.
   README/phase tables/WBS/release notes are updated to the released state.
3. v1.0.4 candidate — pending the cleanup wave: the cleanup commit (GUI routes,
   §8 hardening CI, toolchain/SBOM provenance, arm64 qemu PASS, docs) then a
   docs-only release-state commit (README/RELEASE_NOTES_v1.0.4 with the
   `<parent to fill>` clean download verify section). Parent runs `make package`,
   `make package-check`, full `make cleanroom` with Gateway, `make security`,
   sign/verify/tag/publish (`release/1.0.4-signed`, manifest records the
   docs-only commit, `dirty_tree: false`), then appends the post-publication
   clean download verify and GitHub release URL. README/WBS/release notes are
   updated to the v1.0.4 released state.
4. Post-v1.0 (tracked, not tag blockers if deferred): native arm64 hardware
   validation (qemu is not native), image/CI toolchain parity, and the
   cross-SDK live-suite expansion beyond core integration checks.
