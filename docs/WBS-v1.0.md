# Mohawk Fabric v1.0 — Work Breakdown & Status Board

Updated: 2026-12-29 (PST)
Parent: Parent Orchestrator (desk-mini)
Repo: `/home/ryan/Mohawk-Fabric` (branch `main`; `v1.0.0`–`v1.0.5` tagged/published; v1.0.4 is `816c572`, v1.0.5 is `d866540`; v1.0.3 was the docs-only commit `6f42241` on top of `7051614`, manifest `dirty_tree: false`; the Helm Gateway coverage fix `d38e21d` merged post-v1.0.2 and ships in v1.0.3). This PR (post-v1.0.5, branch `docs/v1.0.5-status-bench-tooling`) adds bench harnesses, preflight, and docs only.

## Current verified state (checked 2026-12-29)

| Item | Result | Evidence |
| --- | --- | --- |
| `make verify` | **PASS (exit 0)** | lint (rustfmt/clippy `-D warnings`, go vet), Go+Rust tests, contract (6 examples / 8 artifacts), license gate |
| Core license gate | PASS | no AGPL/Affero in source/manifests |
| Phase 2 gates | Documented PASS; **not rerun in this integration** | README + `docs/PHASE2_*.md`; separate RPC-enabled llama.cpp/GGUF harness, not invoked here |
| FL Beta full real gate | **RERUN PASS 6/6 (445 PASS lines, 0 failed/notes/unverified)** 2026-12-29 | `make fl-beta-full` with `/tmp/flvenv312` (Python 3.14, torch 2.16.0+cpu, transformers 5.27.1, peft 0.22.0) and `/home/ryan/.local/llama/src/build/bin/llama-server` + `convert_lora_to_gguf.py`; per-scenario summary 46/39/43/10/23/44 (205 checks); log `/tmp/fl-full-run.log` |
| Control plane + Gateway | Implemented: :8080 production control plane + :8000 Gateway (auth/routing/audit/metrics/placement/OpenAI), federationd proxy | `control-plane/main.go`, `cmd/gateway`, `internal/gateway`, `docs/API.md`; `make verify`, `make test-gateway` |
| Gateway real inference | PASS via bridge adapter | `make gateway-e2e-real`: real GGUF qwen2.5-coder:3b through `scripts/real_worker.py`; non-stream/SSE, worker-loss fail-closed |
| mTLS wiring | PASS e2e | `make test-mtls-e2e`: both listeners require client certs, Gateway→CP https link, no-CA startup fails closed |
| GUI | Implemented: read-only dashboard + mock/static server + 10-check smoke + screenshots | `gui/`, `docs/GUI.md`; `make test-gui` 10/10 |
| Packaging / clean-room | Implemented: install.sh, Docker/Compose, K8s/Helm, release build/check, clean-room; Helm Gateway coverage post-v1.0.2; v1.0.4/v1.0.5 packaging/toolchain/SBOM wiring | `install.sh`, `Dockerfile`, `deploy/`, `docs/PHASE5_INSTALL.md`; `make package-check` |
- Bench harnesses / preflight (this PR) | Added `scripts/bench_edge.py`/`make bench-edge` and `scripts/bench_real.py`/`make bench-real`; `make preflight`/`verify-full`; fail-loud Helm check (exit 2, no 77/SKIP, explicit opt-out) | Desk-mini: preflight/verify exit 0; edge COMPLETED 100/100 and 64/64 at c1/8/32, backlog 1024 peak 224/0 rejects; real final COMPARED exit 0 (Gateway +7.49% p50, no faster signals), earlier run INCONCLUSIVE (mixed/faster signals) |
| Helm Gateway coverage | PASS (`d38e21d`, in v1.0.3) | `make helm-gateway-check` exit 0: default 2/2 no Gateway; enabled 3/3 + Secret + Job; `scripts/helm_gateway_check.sh`; `7051614` makes the check chart-version-aware |
| Security / supply chain | Implemented: mTLS wired/e2e, SBOM, fuzz, signing/verify, AGPL gate | `security/`, `fuzz/`, `scripts/sbom.py`, `scripts/sign_release.sh`; `make security` exit 0; v1.0.2–v1.0.5 signed/published |
| SDKs / docs | Implemented: Go/Rust/Python/TS clients + conformance + operator/architecture/benchmark/clean-room docs | `sdk/`, `docs/SDK.md`; `make sdk-conformance` 9/9 mock; `make sdk-conformance-live` 24/24 |
| Release state | v1.0.2 signed/published from `816f71f`, manifest `dirty_tree: false`; v1.0.3 from `6f42241` (docs-only on `7051614`), manifest `dirty_tree: false`, pinned EC P-256 key, no private key; v1.0.4 from `816c572`, v1.0.5 from `d866540` (9 signed artifacts, no private key) | `release/1.0.2-signed`, v1.0.3–v1.0.5 bundles from their release commits, GitHub releases; Helm fix `d38e21d` + `7051614` Helm check fix in v1.0.3 |

Important: the prompt's "control plane is a skeleton" was true for the original
:8080 process, but not for the FL coordinator. Agent A has since replaced the
:8080 skeleton with a production control plane and added Gateway :8000, so that
statement is superseded by the integration results below.

## v1.0.5 addendum (post-release docs/tooling PR, 2026-12-29)

v1.0.5 (`d866540`) remains the latest published release. This PR
(`docs/v1.0.5-status-bench-tooling`, post-v1.0.5 on `main`) adds bench harnesses,
preflight, and docs, with no runtime behavior change:

- `scripts/bench_edge.py` + `make bench-edge`: real control plane + Gateway +
  deterministic stub, 100 sequential and 64 requests at concurrency 1/8/32, and
  a >=128 backlog probe; JSON with `claim_level`/`microbenchmark`/non-claims.
  Desk-mini run: COMPLETED, 100/100 sequential, 64/64 at each concurrency, peak
  backlog depth 224 with 0 rejects.
- `scripts/bench_real.py` + `make bench-real`: Gateway vs direct
  OpenAI-compatible upstream with the same model/prompt/`max_tokens`, warm
  paired/interleaved repeats, streaming TTFT, and a concurrency sweep. It marks
  INCONCLUSIVE (never a product claim) when the proxied path is faster or the
  harness is confounded. Desk-mini run 1: INCONCLUSIVE (aggregate p50 and
  concurrency-1 favor Gateway). Final rerun on 7b4d178: COMPARED (Gateway
  +7.49% p50, no faster signals); run-to-run variance is large (p95 8139 ms,
  mean delta 519.6 ms). No product claim.
- `make preflight` / `verify-full`: actionable toolchain/Helm/Docker preflight;
  `make verify` now fails with exit 2 and install/PATH guidance when Helm is
  missing instead of SKIP/exit 77 (explicit printed
  `MF_ALLOW_MISSING_HELM_CHECK=1` opt-out). Docker remains optional for `verify`
  and required for `verify-full`.
- `docs/BENCHMARKS.md` §7: commands, environment, exit codes, and the raw
  summaries; `docs/ARCHITECTURE.md` no longer claims Gateway rate limits and
  states that v1.0 has no per-key rate limiting (see `docs/PHASE2_AUTHZ.md`).

`docs/V1_0_RELEASE_READINESS.md` is a v1.0.3/v1.0.4-candidate report; treat it
as historical and use this addendum plus `docs/PRODUCT_SCOPE.md` for the current
status. This PR changes no release tags and does not modify core Go/Rust
behavior, the bridge/contract, or packaged artifacts.

## Task status (2026-12-28 integration pass)

| Task | Owner | Status | Gate / evidence |
| --- | --- | --- | --- |
| A — Control plane + Gateway | Agent A | **Complete**; :8080 production control plane + :8000 Gateway, federationd proxy, placement parity, integration tests, `docs/API.md` | `make verify` exit 0; `make test-gateway` all named tests pass; `scripts/gateway_e2e.sh` PASS twice (stub worker) |
| B — GUI | Agent B | **Complete**; read-only dashboard, mock/static server, 10-check smoke, docs, headless screenshots, live Gateway proxy | `gui/`, `docs/GUI.md`; `make test-gui` 10/10; live smoke shows node/audit fallback/plugin/FL-disabled/25 metrics; known `/api/jobs` and FL-round-detail gaps documented |
| C — Packaging / clean-room | Agent C | **Complete**; `package.py` builds/smokes Gateway, release tarballs/manifests include it, Docker/compose/K8s optional docs cover it; full clean-room 16/0/0 with 1.0.2 and Gateway | `make package-check`, `make gateway-smoke`, `make cleanroom` (16 PASS/0 FAIL/0 SKIP), `make docker-smoke` |
| D — Security / supply chain | Agent D | **Complete**; mTLS package/lab PKI, SBOM, fuzz, signing/verify, AGPL gate, Phase 4 docs | `make security` exit 0: license self-test, SBOM 3 files/1,043 components, mTLS PASS + 3 negatives, Go fuzz 204,549 execs/9 interesting, Rust bounded harness, signing dry-run/verify |
| E — SDKs / docs / FL polish | Agent E | **Complete**; Go/Rust/Python/TS clients, conformance, mock gateway, docs | `make sdk-conformance` 9/9; per-SDK suites pass; clean-room copy passes |

### Integration checks rerun by Parent (2026-12-29)

| Check | Result | Notes |
| --- | --- | --- |
| `make verify` | exit 0 | lint, Go+Rust tests, contract 6 examples/8 artifacts, license gate |
| `make test-gateway` | exit 0 | auth, routing/OpenAI shape, deterministic placement, fail-closed no-retry, failover, streaming, validation, audit, metrics, admin key, federation/plugin, no-workers/capacity, ready, plus new `/api/jobs` (empty/shape/limit/cap/405/401) and `/api/federation/rounds/latest` (200/round:null/503) gateway tests |
| `make two-node` | exit 0 | rerun 2026-12-29: `stories15M-q4_0`, RPC workers with 4/3 layer split (7 layers), content/usage present; log `/tmp/two-node-run.log` |
| `make test-gui` | exit 0 | 10/10 checks: self-contained HTML, assets/endpoint wiring, public endpoints, auth 401/200 both headers, nodes, optional plugin, federation + FL round 2/3, 3 jobs, audit limit, unknown 404 |
| `scripts/gateway_e2e.sh` | PASS twice | real built CP+Gateway+stub worker; auth/OpenAI/streaming/audit/metrics/federation; worker loss -> fail-closed 502/503 + Retry-After, no in-flight retry. Uses ephemeral ports; a stale clean-room control plane on :18081 caused one false 502 before the fix |
| `make gateway-smoke` | **exit 0** | release-built CP+Gateway+stub worker: health/version, auth, node/model registration, `/v1/models`, chat completion, `/ready` |
| `make docker-smoke` | exit 0 | Docker build/smoke: CP+Gateway+mock worker, auth 401, registration, `/ready`, `/v1/models`, chat, non-root |
| `make sdk-conformance` | exit 0 | 9/9 checks; Python 6/6 + 8/8 + 9/9; Go 6/6 + 8/8 + 15/15; Rust 6/6 + 8/8 + 40/40; TS 6/6 + 8/8 + 26/26 |
| `make sdk-conformance-live` | exit 0, 24/24 | 6/6 core integration checks per SDK against a real CP+Gateway+worker |
| `scripts/sdk_conformance_live.sh` preflight | exit 0 | refuses in-use ports, `require_alive` per process, Gateway `/version` == VERSION (mock suite stays strict 9/9) |
| `gui/test_live_proxy.py` | **51/51** | trusted + strict live proxy matrices and fixture scenarios; `/api/jobs` (200/shape, admin strict 401, limit/cap) and `/api/federation/rounds/latest` (200/round:null+reason, 503) implemented; no fabricated data |
| `node gui/test_client_fallback.js` | **9/9** | real `gui/js/api.js` + `gui/js/app.js` in a DOM stub against the live proxy; strict X-Admin-Key note |
| `make security` | exit 0 | license self-test + 179-file gate (0 hits); SBOM 5 files/1,162 components (binary/image provenance); mTLS PASS + 3 negatives; Go fuzz 204,549 execs/9 interesting; Rust harness; signing dry-run/verify. Hardening CI (`.github/workflows/security-hardening.yml`: secret scanning, cert expiry, PKI revocation, longer fuzz, OSV gate) implemented with local self-test/real-scan evidence; workflow not yet run by GitHub Actions |
| `make package-check` | exit 0 | v1.0.2 release/1.0.2 artifacts (control-plane + Gateway): checksums/layout/no weights/paths + amd64 smoke + arm64 ELF |
| `make helm-gateway-check` | exit 0 | default 2/2 no Gateway; enabled 3/3 + Secret/Job; Gateway image/MF_SERVICE/:8000/CP URL/probes/registration |
| Full clean-room with Gateway | **PASS 16 / 0 / 0** | rerun 2026-12-29 with 1.0.2 artifacts; `deploy/evidence/clean-room.log` |
| `make test-arm64-qemu` | **exit 0, PASS** | rerun 2026-12-29 with the signed v1.0.3 tarball (`ARM64_TARBALL=release/1.0.3-signed/...arm64.tar.gz`, `QEMU_AARCH64`=qemu-aarch64-static 8.2.2 from the Ubuntu `qemu-user-static` .deb extracted without installing); arm64 CP `/health` 200, Gateway `/ready` 200, full chat completion with usage; native hardware not run; script defaults to the 1.0.0 tarball |

## Priority order (default)

1. **P0** — Production control plane + Gateway + OpenAI API (Agent A)
2. **P0** — Clean packaging path + Docker/K8s + clean-room (Agent C)
3. **P1** — GUI MVP (Agent B)
4. **P1** — mTLS + SBOM + signed release + fuzzing + license gate (Agent D)
5. **P1** — SDKs + operator docs + clean-room companion + FL polish (Agent E)
6. **P2** — narrow Lean proofs, advanced fuzzing, benchmarks, polish

## Task cards

### A — Control Plane & Gateway (P0, owner: Agent A)

**Goal.** Replace the :8080 skeleton with a production Go control plane and add
Gateway :8000 (API-key auth, routing, audit, metrics, node registry,
deterministic placement, OpenAI-compatible API). Integrate the existing FL
coordinator (`cmd/federationd`) rather than duplicating it; expose federation
status through the Gateway.

**Inputs.** `control-plane/`, `bridge/`, `docs/PHASE3_FL_REAL_CONTRACT.md`,
`docs/PHASE2_*.md`, `scripts/two_node_*.py` patterns, Go 1.27.2.

**Constraints.** Apache-2.0 core, zero AGPL; fail-closed; no silent retry of
in-flight requests (clear 503); no plugin requirement; no production WAN or
full-model FL claims; no merged core/plugin binary; reversible, phase-aligned
changes; keep `make verify` green. Do not modify FL contract, FL acceptance
scripts, or AGPL plugin code without parent sign-off.

**Owned paths.** `control-plane/**`, `docs/API.md`, `docs/CONTROL_PLANE.md`,
and additive `Makefile` targets (`gateway`, `test-gateway`, `run-gateway`).
Do not edit `README.md` (Parent/E), Docker/packaging files (C), security CI
(D), or SDK paths (E).

**Deliverable / DoD.**
- Gateway with API-key auth (401 missing/wrong), routing, append-only audit
  log, Prometheus-style metrics, node registry, deterministic placement.
- OpenAI-compatible `/v1/chat/completions` (and documented
  `/v1/models`, `/health`, `/version`, plugin/federation status). Real
  inference path to external llama-server/ggml-rpc workers; when binaries are
  absent, integration tests use a deterministic fake inference worker and the
  real-worker path is a documented e2e script.
- Failover: clear 503, no in-flight silent retry; consistent with Phase 2
  evidence.
- `make verify` green; `make test-gateway` green with named tests: auth,
  routing, placement determinism, 503 fail-closed, audit, metrics,
  OpenAI response shape.
- `docs/API.md` with request/response examples and error codes.
- No "skeleton" language in control-plane docs once true; README update is
  Parent/E's call.

**Evidence required.** `git diff --stat`, new/updated files, `make verify`
output, `make test-gateway` output, sample curl results, open risks,
cross-agent interface needs (auth header name, JSON shapes, ports).

### B — GUI & Operator Surface (P1, owner: Agent B)

**Goal.** Minimal but usable operator dashboard talking to Gateway/control-plane
APIs: health, nodes, active jobs, plugin status, FL Beta round status
(read-only or limited controls), basic metrics. Auth integration matching
Gateway. Build/dev docs. No hard dependency on the AGPL plugin.

**Inputs.** Gateway API contract from Agent A (`docs/API.md`), repo README,
`docs/PHASE3_FL_BETA.md`.

**Constraints.** No AGPL code; no plugin requirement; no secrets in repo; local
API-key handling only; vanilla/dependency-light web UI preferred (static assets
served by Gateway/control-plane or a tiny static server); must work without
harness scripts.

**Owned paths.** `gui/**`, `docs/GUI.md`, additive `Makefile` targets
(`gui-build`, `gui-dev`, `test-gui`). Do not edit Gateway/control-plane Go
code (A), packaging (C), security (D), SDK/docs core (E).

**Deliverable / DoD.** A new user can start the stack and observe cluster
state via GUI without reading harness scripts. `make verify` green. Include a
headless smoke test or scripted browser check (screenshot optional but
useful) proving the dashboard loads and renders mocked/live status.

**Evidence required.** file list, build/run commands, smoke output, screenshot
path if produced, open risks, cross-agent needs (auth header, endpoints).

### C — Packaging, Install & Distribution (P0, owner: Agent C)

**Goal.** One-command Linux bootstrap; Dockerfile(s) + compose example for core
+ workers (workers documented as external images); Kubernetes/Helm for a
multi-node demo; versioned binaries; release artifact layout; Phase 5
clean-room procedure; release notes template; external llama.cpp/GGUF
dependency docs.

**Inputs.** `PRODUCT_SCOPE.md`, README quickstart, `scripts/`, `control-plane/`,
`crates/`, `docs/FREEZE.md`, `docs/LICENSING.md`.

**Constraints.** Core by default; `--with-afxd` optional separate plugin after
checksum/SBOM/license notice. Install must not require author-local paths.
No model weights bundled. Document macOS/Windows status honestly. Docker
availability on this host must be checked; if unavailable, state the blocker
and the smallest unblocking experiment (e.g. `docker build` in CI or a
podman/rootless path).

**Owned paths.** `deploy/**`, `Dockerfile*`, `docker-compose*.yml`, `k8s/**`
(or `deploy/k8s`), `install.sh`, `docs/PHASE5_INSTALL.md`,
`docs/RELEASE_NOTES_TEMPLATE.md`, packaging CI workflow (`package.yml`).
Do not edit security workflow (D), Gateway Go code (A), GUI (B), SDK/docs (E).

**Deliverable / DoD.** Clean-room doc executed successfully in this environment
where feasible; fresh install path works without author-local paths;
`make verify` green. Release artifact layout and signing handoff documented for
D (signing is D; C produces artifacts/checksums).

**Evidence required.** build/install commands and outputs, container run result
(if available), clean-room log, artifact list, open risks, exact commands for
Phase 5 verification.

### D — Security, Supply Chain & Hardening (P1, owner: Agent D)

**Goal.** mTLS plan + implementation hooks Gateway ↔ control plane ↔ workers;
SBOM generation in CI; signed release process (cosign/sigstore or equivalent);
fuzzing of bridge contract / critical parsers; key/rotation docs; license/SBOM
gates; CI gates that fail on AGPL leakage into core.

**Inputs.** `docs/LICENSING.md`, `SECURITY_ROTATION.md`, `bridge/`,
`control-plane/`, `crates/`, existing `check_core_licenses.py`.

**Constraints.** Apache-2.0 core; plugin AGPL separate; no production WAN
claims; remote plugin remains post-v1.0/mTLS-only. Signing requires secrets:
implement a runnable dry-run/pinned-tool path and document secret setup; do not
committed keys. Fuzz targets must compile and run with a bounded corpus/seed.

**Owned paths.** `security/**`, `scripts/sbom*`, `fuzz/**`,
`.github/workflows/security.yml`, `docs/PHASE4_SECURITY.md`, updates to
`SECURITY_ROTATION.md`. Do not edit Gateway Go implementation (A), packaging
workflow (C), GUI (B), SDK/docs (E). Additive `Makefile` targets
(`sbom`, `fuzz`, `sign-release` dry-run).

**Deliverable / DoD.** Phase 4 security items have concrete make/CI targets
and docs; signed release path is runnable in dry-run; `make verify` green;
fuzz targets compile and execute bounded runs; SBOM generated for core and
(controlled) plugin path; AGPL gate intact.

**Evidence required.** make/CI target outputs, fuzz run summary, SBOM file
paths + validation, signing dry-run output, open risks, cross-agent needs
(artifact names/paths from C, gateway ports from A).

### E — SDKs, Contracts, Docs & FL Polish (P1, owner: Agent E)

**Goal.** Go/Rust/Python/TypeScript SDK packages or thin clients speaking the
contract + Gateway API; conformance tests against schema/examples/hash
manifest; operator quickstart; architecture summary for outsiders; clean-room
companion docs; benchmark docs that refuse false claims; optional small
controlled bench suite. FL Beta packaging within declared scope only.

**Inputs.** `bridge/` contract v1.0.0, `docs/PHASE3_FL_*`, README, Gateway API
from A (may be in flight; agree a stable subset and document a mock client).

**Constraints.** Contract v1.0.0 is stable; do not change schema/manifests
without parent approval. No production throughput/latency claims; no WAN or
full-model FL. SDKs must be buildable/testable in this environment; if a tool
is unavailable, use stdlib-only clients and document the limitation.

**Owned paths.** `sdk/{go,rust,python,ts}` (or `clients/`), `docs/SDK.md`,
`docs/OPERATOR_QUICKSTART.md`, `docs/ARCHITECTURE_OUTSIDER.md`,
`docs/BENCHMARKS.md`, `docs/CLEAN_ROOM_COMPANION.md`, additive `Makefile`
targets (`sdk-conformance`, `bench-smoke`). Do not edit Gateway Go (A), GUI
(B), packaging (C), security (D), or `bridge/` schema without approval.

**Deliverable / DoD.** An external developer can integrate via SDK + docs
without reading internal harnesses. `make verify` green; conformance tests
pass; README/phase status updated honestly (or Parent applies docs changes).
FL Beta remains tiny/LoRA, 2–3 LAN clients, no scope creep.

**Evidence required.** file list, build/test commands and results, conformance
output, sample usage snippets, open risks, cross-agent needs.

## Coordination protocol

- Parent publishes numbered task cards (above). Sub-agent returns: summary,
  file list, new/updated make targets, test results, open risks, cross-agent
  interface needs.
- Parent resolves conflicts (API shapes, auth model, license boundary).
- No sub-agent adds AGPL code to core, merges the plugin into the core binary,
  or claims production WAN/full-model FL.
- Prefer small reversible PRs aligned to phases; update phase status tables
  when gates move.
- Integration gate: Parent runs `make verify`, reviews diffs, resolves
  interface conflicts, and updates README/PRODUCT_SCOPE/phase docs only with
  evidence.

## Release checklist (v1.0.2–v1.0.5 released; v1.0.3 includes the post-v1.0.2 Helm fix and the `7051614` Helm check fix; this post-v1.0.5 PR is open)

- [x] P0: Gateway/control plane API documented and integration-tested (A)
      (`make verify`, `make test-gateway`, `gateway_e2e.sh`)
- [x] P0: clean install + Docker/compose + K8s/Helm demo; clean-room 16 PASS /
      0 FAIL / 0 SKIP with 1.0.2 artifacts and Gateway included; Helm default
      2/2 and enabled 3/3 + Secret/Job; package-check/gateway-smoke/
      docker-smoke green (C)
- [x] P1: GUI operator surface usable with Gateway auth (B; `make test-gui`
      10/10, screenshots, live proxy); `/api/jobs`/FL-round endpoint additions
      remain documented, non-blocking gaps
- [x] P1: mTLS wired into both listeners + e2e, SBOM, signed release
      dry-run, fuzz targets, AGPL gate (D; `make security` exit 0)
- [x] P1: SDKs + conformance + operator/architecture/benchmark docs; clean-room
      companion (E; `make sdk-conformance` 9/9 mock; live 24/24)
- [x] P1: Helm Gateway coverage (post-v1.0.2 `d38e21d`): `make helm-gateway-check`
      exit 0; default 2/2 no Gateway, enabled 3/3 + Secret/Job
- [x] v1.0.2 clean commit, package, clean-room, security, sign/verify/tag/publish
      (`release/1.0.2-signed`, manifest `dirty_tree: false`)
- [x] Post-v1.0.2 fixes on `main` (`6e57194`): Gateway SSE `Flush`/incremental
      streaming regression, SDK live harness port preflight/`require_alive`/
      version assertion, license content-aware exemption + self-test, GUI live
      33/33 + fallback 9/9, CI Helm v3.16.3/setup-go/permissions, docs alignment
- [x] FL Beta full real gate rerun 2026-12-29: `make fl-beta-full` 6/6, 445 PASS
      lines, 0 failed/notes/unverified (provisioned `/tmp/flvenv312` + CPU llama.cpp)
- [x] v1.0.3: clean package/sign/tag/publish from `6f42241` (docs-only on `7051614`) including `d38e21d` and the `7051614` Helm check fix; manifest `dirty_tree: false`, signed/published
- [ ] Phase 2 (`make phase2`) rerun or explicitly re-documented as a separate
      RPC/GGUF harness (not invoked in this integration)
- [x] README/PRODUCT_SCOPE status tables reflect actual state; no marketing
      overclaims (updated this pass)
- [x] `make verify` green; release 1.0.2 artifacts/checksums/SBOM/signature present
- [x] Clean-room fresh-machine install PASS; verified inference through the
      Gateway via `make gateway-e2e-real` (real GGUF, non-production loopback)
- [x] v1.0.2 release notes/checklist recorded (signed/published, `816f71f`);
      v1.0.3 released from `6f42241` (`7051614` code/clean commit, manifest
      `dirty_tree: false`) with `docs/RELEASE_NOTES_v1.0.3.md` and this
      checklist updated
- [x] v1.0.4: clean package/sign/tag/publish from `816c572` (hardening, toolchain
      pin, binary/image SBOM wiring); manifest `dirty_tree: false`;
      `docs/RELEASE_NOTES_v1.0.4.md`
- [x] v1.0.5: clean package/sign/tag/publish from `d866540` (hardening CI fixes
      + packaging/toolchain wiring); manifest `dirty_tree: false`, 9 signed
      artifacts, no private key; `docs/RELEASE_NOTES_v1.0.5.md`
- [x] Post-v1.0.5 docs/tooling PR (this branch): `make preflight`/`verify-full`,
      fail-loud Helm check (exit 2, no 77/SKIP; explicit opt-out),
      `scripts/bench_edge.py`/`make bench-edge` and
      `scripts/bench_real.py`/`make bench-real`, `docs/BENCHMARKS.md` §7,
      PRODUCT_SCOPE/WBS v1.0.4/1.0.5 status, and the ARCHITECTURE no-rate-limit
      note. Desk-mini: preflight/verify exit 0; edge COMPLETED 100/100 and
      64/64 at c1/8/32 + backlog 1024 peak 224/0 rejects; real two runs:
      INCONCLUSIVE then final COMPARED (Gateway +7.49% p50, no faster signals;
      exit 0, no product claim). PR opened; no core Go/Rust/contract/tag
      changes.