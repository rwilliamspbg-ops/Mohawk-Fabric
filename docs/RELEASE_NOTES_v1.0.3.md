# Mohawk Fabric v1.0.3 — candidate release notes (not released)

Date: 2026-12-29 (PST)

**Status: CANDIDATE — not signed, not tagged, not published.** The published
release remains **v1.0.2** (commit `816f71f`, bundle `release/1.0.2-signed`,
GitHub release). This draft covers the post-v1.0.2 commits on `main`, including
`6e57194` (code/hardening/chart/docs) and this commit (the clean
v1.0.3 commit, including the Helm check script version fix) and the Helm Gateway coverage fix
`d38e21d` (PR #6), which merged after v1.0.2. Do not treat this file or
`VERSION=1.0.3` as a release.

## Scope

Apache-2.0 core; optional separate AGPL-3.0 AF_XDP plugin; FL Beta only
(tiny/LoRA, 2–3 LAN clients). Sharded plans are planning-only: tensor-split
**execution** through the Gateway is post-v1.0. No production WAN, full-model
FL, pre-training, remote-plugin, KMS/HSM, or native arm64 claim is made.

## Fixes since v1.0.2

- **Gateway SSE buffering** — `statusRecorder.Flush()` delegates to the
  underlying `http.Flusher`; `TestGatewayStreamsIncrementally` fails if the
  first upstream chunk arrives only after the stream completes. Fixes buffered
  SSE and locks in incremental streaming. `make test-gateway` passes.
- **SDK live harness preflight** — `scripts/sdk_conformance_live.sh` refuses to
  run if `SDK_LIVE_CP_PORT`/`SDK_LIVE_GW_PORT`/`SDK_LIVE_WORKER_PORT` is bound,
  requires each spawned process to stay alive, and asserts the Gateway
  `/version` equals `VERSION`. The mock suite stays strict. Live run: 24/24
  integration checks on isolated ports; mock 9/9.
- **License gate content-aware exemption** — `scripts/check_core_licenses.py`
  exempts `release/*/packaging-manifest.json` only when it explicitly documents
  the AGPL plugin as "not bundled"/"separate repository"; a manifest that merely
  names AGPL is still scanned. The self-test covers both; 176
  source/manifest/lockfile files pass with 0 hits.
- **GUI live gates** — `gui/test_live_proxy.py` runs trusted and strict live
  proxy matrices plus fixture scenarios (33/33, including the documented
  `/api/jobs` and `/api/federation/rounds/latest` 404 fallbacks);
  `gui/test_client_fallback.js` passes 9/9 against the same live proxy.
- **CI** — `permissions: contents: read`; Helm pinned to `v3.16.3` in `ci.yml`
  and `package.yml`; `actions/setup-go` added to the package cleanroom job.
- **Docs alignment** — README/readiness/WBS/PHASE3/PHASE4/PHASE5/
  quickstart/clean-room/benchmarks aligned with v1.0.2 (`816f71f`), the
  post-v1.0.2 Helm fix `d38e21d`, and the v1.0.3 candidate state.

## Verification evidence (parent rerun, 2026-12-29)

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
| `make cleanroom` | PASS 16/0/0 with Gateway | rerun 2026-12-29; `deploy/evidence/clean-room.log` |
| `make fl-beta-full` | **PASS 6/6, 445 PASS lines, 0 failed/notes/unverified** | per-scenario summary 46/39/43/10/23/44 (205 checks); fast 2D 14/14 with 2 notes; rerun 2026-12-29 after provisioning `/tmp/flvenv312` (Python 3.14, torch 2.16.0+cpu, transformers 5.27.1, peft 0.22.0) and `/home/ryan/.local/llama/src/build/bin/llama-server` + `convert_lora_to_gguf.py`; logs `/tmp/fl-full-run.log` (this run) and `/tmp/flbfull_default.log` (parent rerun) |

The FL run and the parent rerun both exit 0 and produce the same 445
`[PASS]` lines. The 445 count includes every `[PASS]` line in the run (fast 2D
harness, preflight/engine assertions, and per-scenario lines); the per-scenario
summary counts sum to 205 scenario checks.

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
- **Release state:** v1.0.2 is signed/published; the Helm fix `d38e21d` is
  merged post-v1.0.2 but has no v1.0.3 package/signature/tag, so v1.0.3 is a
  candidate only. `make fl-beta-full` is outside default CI/verify by design.

## Before v1.0.3 can be released

1. Clean package/sign/tag/publish of `d38e21d` + the post-v1.0.2 fixes on a clean
   commit (`dirty_tree: false`), with `make package`, `make package-check`, full
   `make cleanroom` with Gateway, `make security`, and sign/verify.
2. Update this note and the README/readiness state to the released version, and
   record the release commit in the manifest (as v1.0.0–v1.0.2 did).