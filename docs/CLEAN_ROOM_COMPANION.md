# Clean-room companion: Mohawk Fabric SDKs, docs, and conformance

**Purpose:** show that the SDK/docs/conformance gate works from a fresh copy of
the tree, without author-local build artifacts or internal harness state, and
record exactly what was and was not verified. This is a companion to
`docs/SDK.md`, `docs/OPERATOR_QUICKSTART.md`, and `docs/BENCHMARKS.md`.

**Claim level:** functional source-level verification. It is not a hermetic
toolchain build (the shared Cargo registry cache is reused) and it does not
rerun the FL full real gate, real Gateway inference, or WAN work.

---

## 1. What was run (2026-12-28, host: Linux, Python 3.14.9, Go 1.26.8, Cargo 1.96.0, Node 22.22.1)

Clean-room copy: `/home/ryan/.hermes/profiles/desk-mini/cache/scratch/mf-cleanroom`
(a temporary path outside the repo), created with:

```bash
rm -rf /tmp/mf-clean && mkdir -p /tmp/mf-clean
tar --exclude=.git --exclude=target --exclude='sdk/rust/target' \
    --exclude='.venv*' --exclude=__pycache__ -cf - . | (cd /tmp/mf-clean && tar -xf -)
cd /tmp/mf-clean
make sdk-conformance
```

Exclusions: `.git` (history), `target` and `sdk/rust/target` (build artifacts),
virtualenvs, and `__pycache__` (bytecode). No source edits between the repo and
the copy. The copy was rebuilt from source; no repo-local build outputs were
used.

Result (fresh target rebuild, registry cache reused):

```text
[PASS] contract-validator     contract ok: 6 examples, 8 artifacts
[PASS] python                 6/6 examples, 8/8 negatives, 9/9 integration
[PASS] go                     6/6 examples, 8/8 negatives, 15/15 integration
[PASS] rust                   6/6 examples, 8/8 negatives, 40/40 integration
[PASS] ts                     6/6 examples, 8/8 negatives, 26/26 integration
[PASS] go-tests               cmd/conformance [no test files]
[PASS] rust-tests             Doc-tests mohawk_fabric_sdk
[PASS] ts-tests               duration ~0.9 s
[PASS] python-compile
{"checks": 9, "failures": [], "sdk_conformance": "pass"}
EXIT=0
```

`make verify` in the repository also passed (exit 0): core Go/Rust tests,
contract validation (6 examples/8 artifacts), and the license gate (no AGPL/
Affero in 164 source/manifest/lockfile files).

## 2. What the clean-room proves

- The four SDKs (Go, Rust, Python, TypeScript) build/test and conform from a
  fresh source copy.
- The official contract validator and the eight hash-manifest artifacts resolve
  without repo-local caches or generated outputs.
- The shared mock Gateway (`sdk/mockgateway/mock_gateway.py`) is stdlib-only and
  self-contained; no model weights, llama-server binaries, `/tmp/flvenv312`,
  or Hugging Face downloads are needed for the SDK/contract path.
- The documented commands in `docs/SDK.md`, `docs/OPERATOR_QUICKSTART.md`, and
  this file work from a clean checkout with the Makefile block appended.

## 3. What was not verified (do not infer)

- **Not hermetic:** the Rust build reused the shared Cargo registry cache
  (`~/.cargo`), only removing `target/` build artifacts. A fully hermetic tool
  and dependency-cached build would require a vendored registry/Cargo home or
  network, which the environment did not provide (`crates.io` direct returned
  HTTP 403). `cargo build/run/test --offline` was used.
- **No network isolation:** the clean-room gate uses loopback only, but the
  process was not run under a network namespace; external egress was not
  blocked. No SDK/test performs an external request.
- **Not the production Gateway:** the mock is a test double, not the real
  :8000 Gateway. The clean-room gate stays on the mock; the live Gateway path
  is covered separately by `make sdk-conformance-live` (24/24 core integration
  checks).
- **Not the FL full real gate:** this clean-room stays hermetic and excludes
  `/tmp/flvenv312`, llama-server binaries, and HF/PEFT models. The full real FL
  Beta gate was rerun separately on 2026-12-29 after provisioning those
  prerequisites (`make fl-beta-full`: 6/6 scenarios, 445 PASS lines, 0
  failed/notes/unverified); this clean-room does not claim a fresh FL result
  and does not need them.
- **Not a product benchmark:** `make bench-smoke` is a mock loopback
  microbenchmark, not inference throughput or latency.

## 4. How to reproduce (clean room)

```bash
# 1. Fresh copy (temporary path; avoid author-local caches)
rm -rf /tmp/mf-clean && mkdir -p /tmp/mf-clean
tar --exclude=.git --exclude=target --exclude='sdk/rust/target' \
    --exclude='.venv*' --exclude=__pycache__ -cf - . | (cd /tmp/mf-clean && tar -xf -)
cd /tmp/mf-clean

# 2. Contract + SDK conformance + tests
make sdk-conformance

# 3. Repo baseline (in the original checkout, not the copy)
cd /path/to/Mohawk-Fabric && make verify

# 4. Optional micro-benchmark (mock loopback; not a product benchmark)
python3 sdk/bench/smoke.py --requests 20
```

Expected: `sdk_conformance: pass`, `make verify` exit 0, and a bench line with
the mock/microbenchmark disclaimer.

For a hermetic toolchain check (if dependencies/vendor are available later):

```bash
cargo build --offline --locked   # only with a populated registry/vendor
```

Do not claim hermeticity unless `--locked`/vendored deps and a clean `CARGO_HOME`
(or equivalent) were used.

## 5. Evidence checklist for a release/status update

- [ ] clean-room copy path and timestamp; command and exit code
- [ ] `make sdk-conformance` output: 4/4 CLIs, 9/9 checks, failures `[]`
- [ ] per-SDK example/negative/integration counts (6/6, 8/8, 9/9, 15/15, 40/40, 26/26)
- [ ] `make verify` exit 0 and log excerpt (tests, contract, licenses)
- [ ] manifest SHA-256 verification (8 artifacts) and contract version 1.0.0
- [ ] file list of new/changed paths (docs, SDKs, Makefile append-only block)
- [ ] explicit "not verified" list from §3 (hermetic toolchain, network
      isolation, production Gateway, FL full real gate, product benchmarks)
- [ ] no secrets, credentials, or local key material committed; no git commit
      made by this effort

## 6. Phase mapping

- **Task E (SDKs/docs/conformance):** satisfied by `sdk/{go,rust,python,ts}`,
  `sdk/conformance/run.py`, `sdk/bench/smoke.py`, `sdk/mockgateway/`, docs,
  and the Makefile append-only targets.
- **Phase 2 / FL real gates:** out of scope for this companion; they need
  external binaries/models and their own evidence. Documented historical PASS
  remains historical.
- **Release gating:** `make sdk-conformance` should be in CI alongside
  `make verify` once the shared Makefile is settled; this delivery only adds
  the target, it does not modify existing targets.

## 7. Cleanup

```bash
rm -rf /tmp/mf-clean
```

Do not commit the clean-room copy, build artifacts, logs with local paths, or
any credential material. Keep logs under `deploy/evidence/` only if the
packaging owner asks and they contain no secrets.