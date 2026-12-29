# Product scope

**Mohawk Fabric** is a verified local inference fabric. The inference engine is
**Ghostlink**. Federated learning is a **Beta** feature. The optional AF_XDP
datapath is a separate **AGPL-3.0** plugin.

**Release state.** v1.0.0, v1.0.1, v1.0.2, v1.0.3, v1.0.4, and v1.0.5 are
tagged and published. v1.0.2 is signed/published from commit `816f71f`; v1.0.3
is signed/published from the docs-only commit `6f42241` on top of the code/clean
commit `7051614` (manifest `dirty_tree: false`); v1.0.4 is from `816c572`
(post-v1.0.3 hardening fixes, toolchain pin, and binary/image SBOM wiring); and
v1.0.5 is from release commit `d866540` (hardening CI fixes plus
packaging/toolchain wiring), with manifests `dirty_tree: false` and 9 signed
artifacts and no private key. `docs/RELEASE_NOTES_v1.0.4.md` and
`docs/RELEASE_NOTES_v1.0.5.md` record the details. The Helm Gateway coverage
fix merged post-v1.0.2 in `d38e21d` (PR #6) is **not** in v1.0.2; it ships in
v1.0.3, as does the `7051614` Helm check script version fix.

## Locked decisions

- Core license: **Apache-2.0**.
- Plugin: AGPL-3.0, separate repository/release, optional install.
- FL: Beta, in core, small models/LoRA adapters only.
- Trainer: thin LoRA/adapter trainer behind an interface, using an existing
  fine-tuning runtime. The product owns orchestration, not the training math.
- Plugin transport: localhost Unix socket by default; TCP/container opt-in;
  remote plugin later only with mTLS.
- Plugin distribution: separate repo/release plus opt-in installer.

## v1.0 scope

Included:

- Multi-node inference with deterministic placement plans. v1.0 executes
  full-model replicas on one worker; sharded plans are generated and validated
  but tensor-split **execution** through the Gateway is post-v1.0 (the Phase 2
  harness runs llama.cpp directly, not through the Gateway).
- OpenAI-compatible API, Go control plane, GUI, auth/audit, metrics.
- Contract v1.0.0 and Go/Rust/Python/TypeScript SDK conformance.
- FL Beta for small models/LoRA adapters on 2–3 LAN clients.
- Core installers, Docker/Kubernetes assets, docs, benchmarks.

Excluded from v1.0:

- AF_XDP plugin as a requirement (optional Beta only).
- Full-model FL, pre-training, or production WAN claims.
- Remote plugin (post-v1.0, mTLS only).
- A merged core/plugin binary.

## Gates

- Phase 0: license sign-off, freeze SHAs, inventory, baseline CI.
- Phase 1: core builds without plugin; zero AGPL in core graph; contract and SDK conformance.
- Phase 2: 2-node split inference, failover, authz, single-node parity.
- Phase 3: FL Beta acceptance; plugin optional and measured.
- Phase 4: mTLS, focused Lean proofs, fuzzing, SBOM, signed releases.
- Phase 5: clean-room install and v1.0.2/v1.0.3/v1.0.4/v1.0.5 (Helm Gateway
  fix `d38e21d` + `7051614` check fix in v1.0.3; v1.0.4 `816c572` hardening/
  toolchain/SBOM; v1.0.5 `d866540` CI fixes/packaging wiring).

If FL Beta does not meet its acceptance criteria by the Phase 3 gate, it stays
research/off and v1.0 ships inference-only.

## v1.0.5 addendum (post-release docs/tooling, 2026-12-29)

v1.0.5 (`d866540`) remains the latest published release. This PR
(`docs/v1.0.5-status-bench-tooling`, post-v1.0.5 on `main`) updates
PRODUCT_SCOPE/WBS to the v1.0.4/v1.0.5 release state and adds tooling/docs,
with no runtime behavior change:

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
  missing instead of SKIP/exit 77 (explicit printed `MF_ALLOW_MISSING_HELM_CHECK=1`
  opt-out). Docker remains optional for `verify` and required for
  `verify-full`.
- `docs/BENCHMARKS.md` §7: commands, environment, exit codes, and the raw
  summaries above; `docs/ARCHITECTURE.md` no longer claims Gateway rate limits
  and states that v1.0 has no per-key rate limiting (see
  `docs/PHASE2_AUTHZ.md`).

`docs/V1_0_RELEASE_READINESS.md` is a v1.0.3/v1.0.4-candidate report; treat it
as historical and use this addendum and `docs/WBS-v1.0.md` for the current
status. This PR changes no release tags and does not modify core Go/Rust
behavior, the bridge/contract, or packaged artifacts.