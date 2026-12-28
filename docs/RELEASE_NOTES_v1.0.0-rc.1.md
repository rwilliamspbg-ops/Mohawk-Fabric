# Mohawk Fabric v1.0.0-rc.1 — Pre-Release Notes

**Tag:** `v1.0.0-rc.1` (annotated, pre-release)
**Date:** 2026-12-28 (PST)
**Repo:** `rwilliamspbg-ops/Mohawk-Fabric`, branch `main`
**License:** Apache-2.0 core; the optional AF_XDP plugin remains a separate
AGPL-3.0 repository/process and is not included.

## Status

This is a **pre-release source snapshot** for integration review and clean-room
building. It is not a final `v1.0.0` release and is not signed or published as
one. The integration tree passes the default gates listed below; final release
signing, arm64 execution, real Gateway inference, sharded execution, and mTLS
wiring remain open (see "Not included").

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
- Security/supply chain: reusable mTLS package + lab PKI, CycloneDX SBOM,
  bounded Go/Rust fuzzing, signing/verify script (openssl), extended AGPL
  gate, and Phase 4 documentation.
- SDKs: Go/Rust/Python/TypeScript thin clients, contract v1.0.0 parsing,
  canonical digest/signature checks, mock Gateway, conformance suite, and a
  micro-benchmark.
- Docs: API, control plane, operator quickstart, packaging dependencies,
  Phase 4/5, architecture for outsiders, benchmarks, SDK, GUI, WBS, and this
  release note.

## Verified in this integration

- `make verify` — PASS (lint, Go/Rust tests, contract examples/artifacts,
  166-file license gate).
- `make test-gateway` — PASS (auth, placement, fail-closed/no-retry, failover,
  streaming, audit/metrics, `/ready`).
- `make test-gui` — PASS (10/10).
- `make sdk-conformance` — PASS (9/9).
- `make security` — PASS (SBOM 1,041 components, mTLS + 3 negatives, Go fuzz
  204,549 execs/9 interesting, Rust bounded harness, signing dry-run/verify).
- `make package-check`, `make gateway-smoke`, `make docker-smoke` — PASS,
  including control plane + Gateway + mock worker chat.
- `make cleanroom` — **PASS 16 / 0 FAIL / 0 SKIP** with the Gateway in the
  release set.
- Final `1.0.0` signing dry-run — PASS over 9 artifacts; verification OK;
  tampered copy detected. This uses an ephemeral key and is not for publication.

## Not included / not claimed

- Real llama.cpp/GGUF inference through the Gateway in this pass; the Gateway
  integration uses a stub/mock worker.
- Sharded/multi-node tensor-split **execution** through the Gateway; planning
  only. The separate Phase 2 harness has its own split-inference evidence.
- mTLS wired into the Gateway/control-plane data path; the reusable package and
  lab PKI are implemented but not production-wired.
- Final clean-tag signing, arm64 execution, production WAN, full-model FL, or a
  production security audit.
- Artifacts are build outputs and are gitignored; build them from the tag with
  `make package` (the `package` workflow uploads workflow artifacts but does not
  create a GitHub release or sign).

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
- `release/` is build output with `dirty_tree` provenance; build from a clean
  commit/tag before any signed final release.