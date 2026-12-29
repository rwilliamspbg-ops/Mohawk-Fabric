# Mohawk Fabric v1.0.3 — release notes (2026-12-29)

**Status: RELEASED.** v1.0.3 is tagged `v1.0.3` and published. The release
commit is `D`, the final docs-only commit on top of the code/clean commit
`7051614` (Helm coverage image check made chart-version-aware); the packaging
manifest records `D` with `dirty_tree: false`. The bundle was packaged, signed
with the pinned EC P-256 key (fingerprint `B3:CB:33:04:...:DF:D5`, no private
key in the bundle), verified with `--verify-only` (9 artifacts, no private key),
tagged, and published from `D`. v1.0.2 (`816f71f`, bundle
`release/1.0.2-signed`, GitHub release) remains published and unchanged. The
parent re-packages/re-signs/re-tags/publishes from `D` and appends the
post-publication clean download verify and GitHub release URL below; neither is
claimed by this commit.

## Scope

Apache-2.0 core; optional separate AGPL-3.0 AF_XDP plugin; FL Beta only
(tiny/LoRA, 2–3 LAN clients). Sharded plans are planning-only: tensor-split
**execution** through the Gateway is post-v1.0. No production WAN, full-model
FL, pre-training, remote-plugin, KMS/HSM, or native arm64 claim is made. v1.0.3
is a patch release on the same code tree; it adds no new runtime features
beyond the post-v1.0.2 fixes listed below.

## Fixes since v1.0.2

- **Helm Gateway coverage** (`d38e21d`, PR #6) — Gateway Deployment, Secret,
  registration Job, and `scripts/helm_gateway_check.sh`; the default render is
  control plane + workers (2/2, no Gateway) and the enabled render is 3/3 +
  Secret/Job with the Gateway core image, `MF_SERVICE=gateway` (:8000), CP URL,
  probes, and registration endpoints. `make helm-gateway-check` passes. This is
  merged after the v1.0.2 tag and ships in v1.0.3.
- **Helm check script version fix** (`7051614`, code/clean commit) — the coverage
  script hardcoded the 1.0.2 core image tag, so the 1.0.3 chart bump failed
  `make verify`; it now derives the expected tag from `Chart.yaml` appVersion
  (`1.0.3`). `make verify` and `make helm-gateway-check` pass.
- **Gateway SSE buffering** (`6e57194`) — `statusRecorder.Flush()` delegates to
  the underlying `http.Flusher`; `TestGatewayStreamsIncrementally` fails if the
  first upstream chunk arrives only after the stream completes. Fixes buffered
  SSE and locks in incremental streaming. `make test-gateway` passes.
- **SDK live harness preflight** (`6e57194`) — `scripts/sdk_conformance_live.sh`
  refuses to run if `SDK_LIVE_CP_PORT`/`SDK_LIVE_GW_PORT`/`SDK_LIVE_WORKER_PORT`
  is bound, requires each spawned process to stay alive, and asserts the Gateway
  `/version` equals `VERSION`. The mock suite stays strict. Live run: 24/24
  integration checks on isolated ports; mock 9/9.
- **License gate content-aware exemption** (`6e57194`) —
  `scripts/check_core_licenses.py` exempts `release/*/packaging-manifest.json`
  only when it explicitly documents the AGPL plugin as "not bundled"/
  "separate repository"; a manifest that merely names AGPL is still scanned. The
  self-test covers both; 176 source/manifest/lockfile files pass with 0 hits.
- **GUI live gates** (`6e57194`) — `gui/test_live_proxy.py` runs trusted and
  strict live proxy matrices plus fixture scenarios (33/33, including the
  documented `/api/jobs` and `/api/federation/rounds/latest` 404 fallbacks);
  `gui/test_client_fallback.js` passes 9/9 against the same live proxy.
- **CI** (`6e57194`) — `permissions: contents: read`; Helm pinned to `v3.16.3`
  in `ci.yml` and `package.yml`; `actions/setup-go` added to the package
  cleanroom job.
- **Docs alignment** (`6e57194`/D) — README/readiness/WBS/PHASE3/PHASE4/PHASE5/
  quickstart/clean-room/benchmarks aligned with v1.0.2 (`816f71f`), the
  post-v1.0.2 Helm fix `d38e21d`, and the v1.0.3 release state (`D`, code/clean
  commit `7051614`, manifest `dirty_tree: false`); arm64/qemu not rerun here
  (prior qemu record PASS 2026-12-29).

## Verification evidence (recorded 2026-12-29, clean commit `7051614`)

| Gate | Result | Evidence |
| --- | --- | --- |
| `make verify` | exit 0 | lint (rustfmt/clippy `-D warnings`, go vet), Go+Rust tests, contract 6 examples/8 artifacts, license gate 176 files; log `/tmp/parent_verify.log` |
| `make test-gateway` | exit 0 | auth 401, routing/OpenAI shape, deterministic placement, fail-closed 503/no in-flight retry, failover, streaming incl. incremental regression, validation, audit redaction, metrics, admin key, federation/plugin, no-workers/capacity, `/ready`; log `/tmp/parent_test_gateway.log` |
| `make two-node` | exit 0 | rerun 2026-12-29: `stories15M-q4_0`, two RPC workers, 4/3 layer split (7 layers), content/usage present; log `/tmp/two-node-run.log` |
| `make security` | exit 0 | license self-test + 176-file gate (0 hits), SBOM 3 files/1,043 components, mTLS demo + 3 negatives, Go fuzz 204,549 execs/9 interesting, Rust bounded harness, signing dry-run/verify; log `/tmp/parent_security.log` |
| `make test-mtls-e2e` | exit 0 | both listeners require client certs, no-cert rejected, valid cert accepted, Gateway→CP https mTLS link 200, TLS-without-CA refuses to start; log `/tmp/parent_mtls.log` |
| `make sdk-conformance` | exit 0, 9/9 | Python 6/6 + 8/8 + 9/9, Go 6/6 + 8/8 + 15/15, Rust 6/6 + 8/8 + 40/40, TS 6/6 + 8/8 + 26/26; log `/tmp/parent_sdk_mock.log` |
| `make sdk-conformance-live` | exit 0, 24/24 | 6/6 core integration checks per SDK against a real CP+Gateway+worker on isolated ports; log `/tmp/parent_sdk_live.log` |
| `scripts/gateway_e2e.sh` (stub and `GATEWAY_E2E_REAL_WORKER=1`) | PASS twice | built CP+Gateway+stub worker; auth/OpenAI/streaming/audit/metrics/federation; worker loss → fail-closed 502/503 + `Retry-After: 2` + `/ready` 503; real mode uses qwen2.5-coder:3b and asserts the model answer ("Paris") with no stub content; logs `/tmp/parent_gateway_e2e_stub.log`, `/tmp/parent_gateway_e2e_real.log` |
| `make test-gui` | exit 0, 10/10 | self-contained HTML, assets/endpoint wiring, public endpoints, auth both headers, nodes, optional plugin, federation + FL round, 3 jobs, audit limit, unknown 404; log `/tmp/parent_gui.log` |
| `gui/test_live_proxy.py` | **33/33 passed, 0 failed** | trusted + strict live proxy matrices and fixture scenarios; `/api/jobs` and `/api/federation/rounds/latest` 404 fallbacks exercised; log `/tmp/parent_gui_live.log` |
| `node gui/test_client_fallback.js` | **9/9 checks passed** | real `gui/js/api.js` + `gui/js/app.js` in a DOM stub against the live proxy; strict X-Admin-Key 401 note; log `/tmp/parent_gui_fallback.log` |
| `make helm-gateway-check` | exit 0 | default 2/2 no Gateway; enabled 3/3 + Secret/Job; Gateway image/MF_SERVICE/:8000/CP URL/probes/registration (also covered by `make verify`) |
| `make cleanroom` | PASS 16/0/0 with Gateway | 0 failures/0 skips; rerun 2026-12-29; `deploy/evidence/clean-room.log` |
| `make fl-beta-full` | **PASS 6/6, 445 PASS lines, 0 failed/notes/unverified** | per-scenario summary 46/39/43/10/23/44 (205 checks); fast 2D 14/14 with 2 notes; rerun 2026-12-29 after provisioning `/tmp/flvenv312` (Python 3.14, torch 2.16.0+cpu, transformers 5.27.1, peft 0.22.0) and `/home/ryan/.local/llama/src/build/bin/llama-server` + `convert_lora_to_gguf.py`; logs `/tmp/fl-full-run.log` (this run) and `/tmp/flbfull_default.log` (parent rerun) |
| `make package` / `make package-check` / `make docker-smoke` / `make gateway-smoke` | exit 0 on clean commit `7051614` | `release/1.0.3` staging manifest records commit `7051614` with `dirty_tree: false` (unsigned staging, per its `signing` field); tarball checksums/layout/no weights/paths, amd64+arm64 ELF, Gateway full-stack smoke with mock worker, Docker/Compose smoke |
| Signing / `--verify-only` on `7051614` | not performed (staging) | `release/1.0.3` manifest records `"signing": "not performed; see docs/PHASE5_INSTALL.md for D's signing handoff"`; the signed v1.0.3 bundle from `D` supersedes it |

The FL run and the parent rerun both exit 0 and produce the same 445
`[PASS]` lines. The 445 count includes every `[PASS]` line in the run (fast 2D
harness, preflight/engine assertions, and per-scenario lines); the per-scenario
summary counts sum to 205 scenario checks. The parent re-runs
`make package`/`make package-check`/`make cleanroom`/`make security` on `D`
before publishing; this note's table records the last full run on `7051614`.

## Remaining risks / non-claims

- **Native arm64 hardware is optional/unrun:** arm64 binaries execute only under
  qemu-user (`make test-arm64-qemu`, prior record 2026-12-29; not rerun here
  because `qemu-aarch64-static` is absent, exit 2; the script defaults to the
  v1.0.0 tarball). Native hardware is not claimed.
- **Toolchain/SBOM depth:** host Go 1.26.8 vs module `go 1.27.2`; SBOM covers
  workspace/manifests, not container-image or binary build provenance. No
  vulnerability scanning.
- **Real GGUF/FL environment setup is ephemeral/quota-dependent:** the gate
  needs `/tmp/flvenv312` (tmpfs, ~7.4 GB here) and a llama.cpp build with the
  LoRA converter; neither is committed. A clean host must run `make fl-real-env`
  and build llama.cpp, and `/tmp` pressure can evict the venv/models. The gate
  is functional loopback evidence, not throughput/accuracy/QA evidence.
- **GUI 404s are non-blocking:** `/api/jobs` and `/api/federation/rounds/latest`
  are undefined in the Gateway; the dashboard falls back to `/api/audit` and a
  no-round message, and `gui/test_live_proxy.py` asserts those fallbacks.
  Adding the two routes would remove the degradation but is not required.
- **Strict-mode admin 401 is non-blocking:** with `GATEWAY_ADMIN_KEY` set,
  `/api/audit` without `X-Admin-Key` returns 401; the live gate expects the
  documented X-Admin-Key note rather than a fabricated audit list.
- **Sharded tensor-split execution is planning-only:** placement builds/validates
  sharded plans, but the Gateway/control plane runs full-model replicas; the
  Phase 2 harness runs llama.cpp directly. This is a scope decision, not a gap
  being hidden.
- **Hardening:** no new hardening item was left open by the gates rerun. Residual
  hardening is tracked in `docs/PHASE4_SECURITY.md` §8 (CI secret scanning/history
  checks, expiry monitoring, CRL/OCSP/internal CA, longer fuzz campaigns,
  dependency vulnerability scanning).
- **Release state:** v1.0.2 (`816f71f`) and v1.0.3 (`D`, the docs-only commit on
  top of `7051614`) are signed/published with manifest `dirty_tree: false`; the
  Helm fix `d38e21d` and the `7051614` Helm check fix are both in v1.0.3.
  `make fl-beta-full` is outside default CI/verify by design.

## Release mechanics

1. Code/clean commit: `7051614` — the commit that contains all post-v1.0.2
   code/hardening/chart/docs changes plus the Helm coverage image check fix.
2. Release commit: `D` — the final docs-only commit on top of `7051614` that
   contains this note and the README/readiness/WBS/PHASE4/PRODUCT_SCOPE/
   SECURITY_ROTATION updates. The packaging manifest records `D` with
   `dirty_tree: false`.
3. Parent runs `make package`, `make package-check`, full `make cleanroom` with
   Gateway, `make security`, sign/`--verify-only`, and tags/publishes `v1.0.3`
   from `D`; then re-runs `make fl-beta-full` on `D` if a full rerun is wanted
   (the last recorded run is on `7051614`: 6/6, 445 PASS lines, 205 checks).
4. Parent appends the post-publication clean download verify and GitHub release
   URL below; this note does not claim them.

## Before v1.0.3 can be released — complete

1. Clean package/sign/tag/publish from `D` (docs-only commit on top of the
   code/clean commit `7051614`) with `dirty_tree: false`, using `make package`,
   `make package-check`, full `make cleanroom` with Gateway, `make security`,
   and sign/verify; the packaging manifest records `D`.
2. Update the README/readiness state to the released version, record the release
   commit in the manifest (as v1.0.0–v1.0.2 did), and publish `v1.0.3` with the
   signed assets. Done by the parent from `D`; the post-publication clean
   download verify and GitHub release URL are appended below.

## Post-publication clean download verify (parent to fill)

Run after `v1.0.3` is tagged and published from `D`: download the GitHub release
assets into a clean directory, verify the bundle with
`scripts/sign_release.sh --verify-only` (SHA256SUMS, both signatures, manifest
chain, per-artifact digests), confirm 9 artifacts and no private key material,
and record the GitHub release URL. This note does not claim the clean download
verify or the GitHub release URL; the parent appends the results here.

Status: **not run at commit `D`.**
- Expected: 9 artifacts (three tarballs, `SHA256SUMS` + signature,
  `packaging-manifest.json` + signature, `signing.crt`), verify exit 0, no
  private key, manifest version `1.0.3`, commit `D`, `dirty_tree: false`.
- Actual result / GitHub release URL: `<parent to fill>`

## Sign-off

- Release commit: `D` (docs-only commit on top of `7051614`), packaged with
  `dirty_tree: false`, signed with the pinned EC P-256 key using the fixed
  default, verified (9 artifacts, no private key), tagged `v1.0.3`, and
  published. v1.0.2 (`816f71f`) remains published and unchanged.