# Mohawk Fabric v1.0.0 — Release Readiness Report

Date: 2026-12-28 (PST)
Repo: `/home/ryan/Mohawk-Fabric` (`main`, integration work committed as
pre-release tag `v1.0.0-rc.1`; final `v1.0.0` not tagged)
Scope: Apache-2.0 core; optional separate AGPL-3.0 AF_XDP plugin; FL Beta only
(tiny/LoRA, 2–3 LAN clients).

**Verdict: v1.0 candidate — integration and default gates are green, and this
tree is committed as pre-release tag `v1.0.0-rc.1` (2026-12-28). Final `v1.0.0`
is not tagged or published.** The Gateway/control plane, packaging, security
hooks, SDKs, and GUI work are implemented; the remaining items are
real-inference end-to-end proof, the multi-node tensor-split execution decision,
mTLS wiring, final clean-tag signing, and arm64 execution. See §4 and §6.
This tag is a source snapshot for review/build, not a signed final release. A
GitHub pre-release was published 2026-12-28 with a local EC P-256 signature and
attached SBOMs; final `v1.0.0` is not signed or tagged.

---

## 1. What is delivered

| Area | State | Evidence |
| --- | --- | --- |
| Go control plane `:8080` | Implemented: strict node registry, deterministic placement planning/validation with Rust parity, federation status/metrics proxy, health/version/metrics | `control-plane/main.go`, `internal/placement`, `docs/CONTROL_PLANE.md`; `make verify` + `make test-gateway` |
| Gateway `:8000` | Implemented: API-key/admin auth, routing, one-attempt fail-closed, audit JSONL, Prometheus metrics, model/node registry, deterministic full-model replica placement, OpenAI-compatible `/v1/chat/completions` (non-stream + SSE with `[DONE]`), `/v1/models`, `/ready`, `/health`, `/version`, plugin/federation status | `control-plane/cmd/gateway`, `internal/gateway`, `docs/API.md`; `make test-gateway`; `scripts/gateway_e2e.sh` PASS |
| FL coordinator | Integrated, not reimplemented: `cmd/federationd` (:8081) remains the only FL component; control plane proxies status/metrics with bearer auth/3 s timeout/503 | `control-plane/cmd/federationd`; `docs/API.md` §1 |
| Packaging / install | `install.sh` (build/tarball/release-url/uninstall/check), Dockerfile + Compose (control plane + optional Gateway + mock/external workers), K8s manifests, Helm chart, release build/check, clean-room script | `install.sh`, `Dockerfile`, `docker-compose*.yml`, `deploy/`, `docs/PHASE5_INSTALL.md`; `make package-check` |
| Security / supply chain | Reusable mTLS Go package + lab PKI/rotation tooling, CycloneDX SBOM generator, bounded Go/Rust fuzz, signing/verify script (openssl; cosign documented for OIDC/KMS), extended AGPL/copyleft gate, Phase 4 docs, security workflow | `security/mtls`, `fuzz/`, `scripts/sbom.py`, `scripts/sign_release.sh`, `scripts/gen_certs.sh`, `docs/PHASE4_SECURITY.md`; `make security` |
| SDKs | Go/Rust/Python/TypeScript thin clients, strict contract v1.0.0 parsing, canonical JSON/digest/signature checks, shared mock Gateway, conformance suite, micro-benchmark | `sdk/`, `docs/SDK.md`; `make sdk-conformance` 9/9 |
| GUI | Implemented: read-only dashboard, mock/static server, 10-check smoke, headless screenshots, live Gateway proxy; `/api/jobs` and FL-round-detail gaps fall back/state explicitly | `gui/`, `docs/GUI.md`; `make test-gui` 10/10 |
| Docs | API/control-plane, Phase 4/5, packaging dependencies, operator quickstart, outsider architecture, benchmarks, clean-room companion, SDK, WBS, this report | `docs/` |

**Not claimed:** real llama.cpp inference through the Gateway/control plane in this
integration pass; sharded/multi-node tensor-split **execution** through the
Gateway (planning only); production WAN; full-model FL/pre-training; final
clean-tag signed release; arm64 execution; production security audit.

---

## 2. Verification evidence (Parent rerun, 2026-12-28)

| Command | Result | Notes |
| --- | --- | --- |
| `make verify` | **exit 0** | lint (rustfmt/clippy `-D warnings`, go vet), Go+Rust tests, contract 6 examples/8 artifacts, license gate 166 files |
| `make test-gateway` | **exit 0** | auth missing/wrong 401, routing/OpenAI shape, deterministic placement, fail-closed no in-flight retry (worker hit count 1), failover to healthy replica, streaming SSE/`[DONE]`, validation, audit redaction, metrics, admin key, federation/plugin status, no-workers/capacity, `/ready`; placement parity with Rust error strings |
| `make test-gui` | **exit 0, 10/10** | self-contained HTML, assets/endpoint wiring, public endpoints, auth 401/200 with both headers, 3-node shape, optional plugin, federation + FL round 2/3, 3 jobs, audit limit, unknown 404 |
| `scripts/gateway_e2e.sh` | PASS twice | real built CP+Gateway+stub worker; auth/OpenAI/streaming/audit/metrics/federation; worker loss -> fail-closed 502/503 + Retry-After, no in-flight retry. Uses ephemeral ports; a stale clean-room control plane on :18081 caused one false 502 before the fix |
| `make gateway-smoke` | exit 0 | release-built CP+Gateway+stub worker: health/version, auth, node/model registration, `/v1/models`, chat completion, `/ready` |
| `make gateway-smoke` | **exit 0** | release-built CP+Gateway+stub worker: health/version, auth, node/model registration, `/v1/models`, chat completion, `/ready` |
| `make docker-smoke` | **exit 0** | Docker build/smoke: CP+Gateway+mock worker, auth 401, registration, `/ready`, `/v1/models`, chat, non-root |
| `scripts/gateway_e2e.sh` | **PASS twice** | builds CP+Gateway+stub worker; asserts auth/routing/OpenAI/streaming/audit/metrics/federation-disabled; stops worker and asserts fail-closed 502/503 + `Retry-After: 2` + `/ready` 503. SKIPPED if `GATEWAY_E2E_WORKER_URL` is set (real bridge worker not exercised here) |
| `make sdk-conformance` | **exit 0, 9/9** | Python 6/6 examples, 8/8 negatives, 9/9 integration; Go 6/6, 8/8, 15/15; Rust 6/6, 8/8, 40/40; TS 6/6, 8/8, 26/26; per-SDK test suites and compile checks |
| `make security` | **exit 0** | license self-test + 166-file gate; SBOM 3 files/1,043 components (521 core, 2 Go, 520 Rust); mTLS demo PASS + 3 negative paths; Go fuzz 204,549 execs/9 interesting, no crash; Rust bounded harness no panic; signing dry-run + verify OK |
| rc.1 release signing/SBOM | **PASS** | persistent local EC P-256 key; 13-artifact manifest; fresh GitHub release `--verify-only` OK; SBOM 3 files/1,043 components; no private key in release |
| Final release signing dry-run | **PASS** | `VERSION=1.0.0` sign/verify over `release/1.0.0` (9 artifacts, manifest OK); tampered copy detected; ephemeral key, not for publication |
| `make package-check` | **exit 0** | current `release/1.0.0` (control-plane + Gateway): tarball checksums/layout/no weights/paths, amd64+arm64 ELF, Gateway full-stack smoke with mock worker |
| `make cleanroom` | **PASS 16 / FAIL 0 / SKIP 0 with Gateway** | C rerun 2026-12-28; log `deploy/evidence/clean-room.log`; includes tarball Gateway install, Docker CP+Gateway, kubectl optional gateway, Helm, and weight/AGPL/path scans |
| Real Phase 2 / FL full real | **not rerun** | host lacks `llama-server`/`ggml-rpc` and `/tmp/flvenv312`; documented PASS is carried from prior work (`make phase2`, `make fl-beta-full` require those prerequisites) |

The new Gateway/packaging/security/SDK gates above were rerun by the Parent after
all sub-agent edits. The Phase 2 and FL full-real gates were not rerun because
their external prerequisites are absent; that is a prerequisite limitation, not
a test failure.

---

## 3. Release checklist

### P0 — production control plane + Gateway

- [x] Control plane `:8080` replaces the skeleton; strict registry/placement/federation proxy; `docs/CONTROL_PLANE.md`
- [x] Gateway `:8000` auth/routing/audit/metrics/OpenAI API; `docs/API.md`
- [x] Integration tests with fake worker; fail-closed/no-retry; streaming; audit/metrics/admin/ready
- [x] `make verify` and `make test-gateway` green; `gateway_e2e.sh` PASS
- [ ] Real-inference end-to-end through Gateway with an RPC-enabled llama.cpp worker + GGUF (not run here)

### P0 — packaging / clean-room

- [x] `install.sh`, Dockerfile/Compose, K8s, Helm, release build/check, clean-room script; `package.py` builds/smokes both `mohawk-control-plane` and `mohawk-gateway`; `docs/PHASE5_INSTALL.md` covers the Gateway
- [x] `make package-check`, `make gateway-smoke`, and `make docker-smoke` green; packaging manifest includes the Gateway component
- [x] Full clean-room 16 PASS / 0 FAIL / 0 SKIP with Gateway (Parent rerun 2026-12-28)
- [ ] Clean build from a clean commit/tag (current release manifest records `dirty_tree: true`)

### P1 — GUI

- [x] Dashboard, 10-check smoke, `docs/GUI.md`, headless screenshots, live Gateway proxy
- [ ] Confirm Gateway `/api/jobs` and `/api/federation/rounds/latest` (or keep documented fallbacks)

### P1 — security / supply chain

- [x] mTLS package/lab PKI/rotation tooling, SBOM, fuzz, signing/verify, AGPL gate, Phase 4 docs
- [x] `make security` green (dry-run signing)
- [ ] Wire mTLS into Gateway/control plane (reusable hooks only so far)
- [ ] Sign the final clean artifact set with a pinned key/OIDC flow; verify and publish
- [ ] Arm64 execution (cross-built ELF checked, not executed; no qemu binfmt)

### P1 — SDKs / docs / FL polish

- [x] Go/Rust/Python/TS clients + conformance + mock + docs; `make sdk-conformance` 9/9
- [ ] Cross-SDK run against the real Gateway `:8000` (currently mock-based conformance)
- [ ] FL Beta remains within tiny/LoRA/2–3 LAN scope; no WAN/full-model claims

### Parent / release mechanics

- [ ] Decide scope for sharded execution (implement vs. documented non-goal)
- [ ] Clean commit, `make package`, `make security` on final artifacts, `make cleanroom`
- [ ] Sign final set, verify, arm64 execution, tag `v1.0.0`, publish notes
- [ ] Update README/phase tables/WBS with final counts and sign-off

---

## 4. Remaining risks / gaps (ordered)

1. **Real inference not run through the Gateway.** Integration and E2E use a
   deterministic stub/fake HTTP worker. The control plane/Gateway forward a
   bridge-shaped job to an external worker; the real llama.cpp/ggml-rpc path is
   proven separately by the Phase 2 harness (documented), not by this Gateway.
   *Smallest unblocking experiment:* build/run an RPC-enabled llama.cpp +
   GGUF, point `GATEWAY_E2E_WORKER_URL` (or the E2E worker) at it, and rerun
   `scripts/gateway_e2e.sh` plus a real `/v1/chat/completions` request.
2. **Sharded/multi-node execution is not executed by the Gateway.** Placement
   supports sharded plans (planning-only) and executes full-model replicas.
   `PRODUCT_SCOPE.md` lists multi-node tensor split as included; the Phase 2
   harness demonstrates split inference with llama.cpp directly, but the
   Gateway/control-plane runtime does not. This is the largest scope gap.
   *Decision needed:* implement sharded execution (large) or record it as a
   post-v1.0/external-harness capability in `PRODUCT_SCOPE.md`/README before a
   v1.0.0 tag.
3. **mTLS is not wired into the Gateway/control plane.** `security/mtls` is a
   reusable package with lab PKI, rotation checks, and a passing demo; Gateway/
   control-plane integration is Agent D's cross-agent ask and remains open.
   Remote plugin stays post-v1.0/mTLS-only.
4. **Final clean-tag signing/publishing not done.** Current `release/1.0.0`
   includes both binaries and is build output with `dirty_tree: true` and no
   signatures; a dry-run sign/verify over the final set (9 artifacts) passes and
   tamper is detected, but it uses an ephemeral key and is not for publication.
   Arm64 binaries for both components are cross-built/ELF-checked but not
   executed (no qemu binfmt). Helm renders control plane + workers only; the
   Gateway is covered by optional plain K8s manifests with placeholder keys, and
   the Gateway demo uses the mock worker, not llama.cpp/GGUF.
5. **GUI endpoint gaps (non-blocking for delivery).** The dashboard is delivered
   and passes 10/10 against the mock and a live Gateway proxy, but it falls back
   to `/api/audit` when `/api/jobs` is absent and shows a no-round message when
   `/api/federation/rounds/latest` is unavailable. Adding those two Gateway routes
   would remove the degradation; the current behavior is documented, not hidden.
6. **SDK conformance is mock-based.** All four SDKs pass contract/subset
   conformance against a shared mock Gateway; a cross-SDK run against the real
   `:8000` Gateway is not automated. No byte-for-byte cross-language differential
   fuzz.
7. **SBOM/fuzzing scope.** SBOM covers workspace/manifests, not container-image
   or binary build provenance; fuzzing is bounded/deterministic, not exhaustive.
   No CRL/OCSP/revocation, HSM, or production CA governance; lab PKI only.
8. **Toolchain drift.** Host Go is 1.26.8 while the control-plane module pins
   `go 1.27.2`; all builds/tests pass with the installed toolchain. Document the
   supported minimum or align the pin before release.
9. **Release hygiene.** `release/` and `control-plane/build/` are build output
   (now gitignored); the working tree still contains uncommitted agent changes.
   A clean commit/tag build is required before signing/publishing.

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

# Gateway E2E with the deterministic stub worker (no llama binaries needed)
bash scripts/gateway_e2e.sh

# Optional: real bridge worker
# GATEWAY_E2E_WORKER_URL=http://127.0.0.1:PORT ./scripts/gateway_e2e.sh
```

Manual install/clean-room smoke (no author-local paths):

```sh
tmp=$(mktemp -d)
./install.sh --build --prefix "$tmp/prefix"
"$tmp/prefix/bin/mohawk-control-plane" --help 2>&1 | head -5   # if supported
# or from the release tarball:
# tarball=release/1.0.0/mohawk-control-plane_1.0.0_linux_amd64.tar.gz
# sha256sum -c SHA256SUMS   # in release/1.0.0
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

**Do not tag `v1.0.0` yet.** The default gates are green and the v1.0 surface is
substantially implemented, but the release would overclaim in three places:
real inference through the Gateway, sharded multi-node execution through the
Gateway, and a final clean-tag signed release.

If the product owner accepts the reduced scope (full-model replicas only;
sharded planning-only; mock/stub integration for v1.0 candidate), the remaining
release mechanics are:

1. Clean commit with all source/docs/tests (no build outputs).
2. `make package` → `make package-check` → full `make cleanroom` with Gateway.
3. `make security` with the final artifact set; sign with a pinned key/OIDC flow,
   verify, and record the key/signature ID.
4. Arm64 execution (qemu binfmt or native arm64) and a real-inference Gateway
   smoke if that scope is retained.
5. Tag `v1.0.0`, attach signed artifacts/SBOM/checksums, update README/phase
   tables, and publish this report as the release record.

Otherwise, keep the repo as a **v1.0 candidate** and gate the tag on items 1–2
of §4 (real inference and the sharded-execution decision).