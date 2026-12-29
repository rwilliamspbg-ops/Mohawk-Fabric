# Product scope

**Mohawk Fabric** is a verified local inference fabric. The inference engine is
**Ghostlink**. Federated learning is a **Beta** feature. The optional AF_XDP
datapath is a separate **AGPL-3.0** plugin.

**Release state.** v1.0.0, v1.0.1, and v1.0.2 are tagged and published; v1.0.2
is signed/published from commit `816f71f` and recorded in its release manifest.
The Helm Gateway coverage fix merged post-v1.0.2 in `d38e21d` (PR #6) is **not**
in v1.0.2; it is the v1.0.3 candidate, which is not released.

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
- Phase 5: clean-room install and v1.0.2 (Helm Gateway fix post-v1.0.2; v1.0.3 candidate docs updated, not released).

If FL Beta does not meet its acceptance criteria by the Phase 3 gate, it stays
research/off and v1.0 ships inference-only.