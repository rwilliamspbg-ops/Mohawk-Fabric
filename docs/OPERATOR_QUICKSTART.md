# Operator quickstart: SDKs, contract, and Gateway (v1.0)

This quickstart lets an operator or external developer go from a clean checkout
to a verified contract + SDK integration in a few minutes. It uses the shared
mock Gateway (a deterministic test double) so it needs no llama.cpp, no model
weights, and no Hugging Face environment. The production Gateway and FL full
real gate are separate; see §7.

**Time:** ~5 minutes for the mock path, ~15 minutes including all SDK suites.
**Prerequisites:** Python 3.10+ (3.14 here), Go 1.22+ (1.26.8 here), Rust 1.82+
(1.96 here), Node 20+ (22 here). Docker is optional. `make verify` baseline is
green; this guide adds SDK/docs targets.

> The Gateway `:8000` is built by `make gateway` and is present in this tree.
> This quickstart still uses the shared mock Gateway so it needs no llama.cpp,
> no model weights, and no Hugging Face environment. If a Gateway is running,
> point `MAHWAWK_GATEWAY_URL` at it (`http://127.0.0.1:8000` by default) and
> keep the same commands; the stable subset is compatible. The mock is a test
> double, and every mock result is labeled mock/offline.

---

## 1. One-time setup

```bash
cd /path/to/Mohawk-Fabric
git status --short          # expect only intended, uncommitted changes
python3 --version
go version
cargo --version
node --version
```

Optional isolated Python environment for the SDK (no dependencies to install):

```bash
python3 -m venv .venv-sdk
.venv-sdk/bin/python -m pip install --no-deps -e sdk/python
# or, without installing:
export PYTHONPATH=$PWD/sdk/python
```

No model weights, llama-server binaries, or `/tmp/flvenv312` are required for
this quickstart. Those are prerequisites for Phase 2 / FL full real gates, not
for the SDK/contract path.

## 2. Start the mock Gateway and make one chat

The mock is a test double, not a production Gateway. It prints its URL as JSON:

```bash
python3 sdk/mockgateway/mock_gateway.py --port 0
# {"url": "http://127.0.0.1:54321", "mock": true, "contract_version": "1.0.0"}
```

Leave it running in another terminal, or use the one-liner below which starts
and stops it around the request. Copy the URL.

With `curl` (no auth by default):

```bash
BASE=http://127.0.0.1:54321

curl -s "$BASE/health"
# {"contract_version":"1.0.0","status":"ok","version":"0.4.0-mock"}

curl -s "$BASE/version"
# {"contract_version":"1.0.0","default_transport":"ggml-rpc","name":"Mohawk Fabric","plugin":"disabled","version":"0.4.0-mock"}

curl -s "$BASE/v1/models" | head -c 300; echo
# {"data":[{"created":1767225600,"id":"mock-model","object":"model","owned_by":"mohawk"}],"object":"list"}

curl -s -X POST "$BASE/v1/chat/completions" \
  -H 'Content-Type: application/json' \
  -d '{"model":"mock-model","messages":[{"role":"user","content":"hello"}],"max_tokens":32,"stream":false}' \
  | python3 -m json.tool | head -30
```

Streaming with `curl` (SSE):

```bash
curl -s -N -X POST "$BASE/v1/chat/completions" \
  -H 'Content-Type: application/json' \
  -d '{"model":"mock-model","messages":[{"role":"user","content":"hello"}],"max_tokens":32,"stream":true}' \
  | head -20
```

With the Python SDK (stdlib only):

```bash
PYTHONPATH=sdk/python python3 -m mohawk_fabric \
  --base-url "$BASE" --prompt "hello" --max-tokens 32
```

With an API key enabled (separate terminal):

```bash
python3 sdk/mockgateway/mock_gateway.py --port 0 --api-key test-key
export MAHWAWK_API_KEY=test-key
curl -s -H "Authorization: Bearer $MAHWAWK_API_KEY" "$BASE/v1/models"
# wrong/missing key -> 401 {"error":{"code":"invalid_api_key",...}}
```

Optional status endpoints (mock has them by default):

```bash
curl -s "$BASE/api/nodes"
curl -s "$BASE/api/federation/status"
curl -s "$BASE/api/plugin/status"
```

With `--omit-status`, those return 404 and SDKs return `None`/`null`/nil.

## 3. Verify the contract and the hash manifest

```bash
make contract
# contract ok: 6 examples, 8 artifacts

python3 - <<'PY'
import hashlib, json, pathlib
root = pathlib.Path(".")
manifest = json.loads((root/"bridge/bridge_contract.manifest.json").read_text())
for rel, meta in sorted(manifest["artifacts"].items()):
    got = hashlib.sha256((root/rel).read_bytes()).hexdigest()
    assert got == meta["sha256"], rel
print(f"manifest ok: {len(manifest['artifacts'])} artifacts")
PY
```

Expected: `contract ok: 6 examples, 8 artifacts` and `manifest ok: 8 artifacts`.

## 4. Run the SDK conformance gate

```bash
make sdk-conformance
```

Expected (2026-12-28, this host):

```text
[PASS] contract-validator     contract ok: 6 examples, 8 artifacts
[PASS] python                 6/6 examples, 8/8 negatives, 9/9 integration
[PASS] go                     6/6 examples, 8/8 negatives, 15/15 integration
[PASS] rust                   6/6 examples, 8/8 negatives, 40/40 integration
[PASS] ts                     6/6 examples, 8/8 negatives, 26/26 integration
[PASS] go-tests / rust-tests / ts-tests / python-compile
{"checks": 9, "failures": [], "sdk_conformance": "pass"}
```

What it proves: the four SDKs parse every example and canonical round-trip it;
8 negative cases per SDK are rejected (missing field, unknown field, bad enum,
digest mismatch, placement overlap, unsigned+key_id, bad shape, empty
messages); the mock Gateway passes chat/stream/auth/503-no-retry/status checks
in each SDK; and each language's test suite passes.

Individual SDKs:

```bash
cd sdk/go && go run ./cmd/conformance --root ../.. && go test ./...
cd sdk/rust && cargo run --offline --bin conformance -- ../.. && cargo test --offline
cd sdk/ts && node test/conformance_cli.js && node --test --test-force-exit test/client.test.js
PYTHONPATH=sdk/python python3 -m mohawk_fabric.conformance_cli --root ../..
```

## 5. Controlled smoke benchmark (not a product benchmark)

```bash
make bench-smoke
# or: python3 sdk/bench/smoke.py --requests 20
#     python3 sdk/bench/smoke.py --requests 10 --stream
```

Example output on this host (mock loopback, 20 requests, 5 warmup):

```text
chat: 173.7 ops/s, p50 5.046 ms, p95 9.732 ms, min 1.679 ms, max 17.303 ms
example JSON parse: 26415.1 ops/s over 400 iterations
```

Treat these as machine-specific microbenchmarks of a mock Gateway and JSON
parsing. They are not inference throughput, not latency SLOs, and not comparable
across hardware, models, or Gateway versions. See `docs/BENCHMARKS.md` for the
claim policy and how to run a fair comparison.

## 6. Clean-room sanity (optional but recommended)

```bash
# copy the working tree without .git/target/author-local caches
rm -rf /tmp/mf-clean && mkdir -p /tmp/mf-clean
tar --exclude=.git --exclude=target --exclude='sdk/rust/target' -cf - . | (cd /tmp/mf-clean && tar -xf -)
cd /tmp/mf-clean && make sdk-conformance
```

This proves the gate does not depend on author-local paths or build caches. The
full procedure and evidence checklist are in
`docs/CLEAN_ROOM_COMPANION.md`.

## 7. Real Gateway and FL Beta boundaries

- **Gateway :8000:** when a Gateway is available (`http://127.0.0.1:8000` in
  this tree, built by `make gateway`), set
  `MAHWAWK_GATEWAY_URL=http://127.0.0.1:8000` and `MAHWAWK_API_KEY` (if the
  Gateway requires a key) and rerun §2/§4. If a shape differs, record it as a
  subset-version issue; do not change contract v1.0.0 without Parent approval.
- **FL Beta:** tiny/LoRA, 2-3 LAN clients, localhost/token. Inspect the
  published adapter artifact and digest with the SDK:
  ```bash
  PYTHONPATH=sdk/python python3 - <<'PY'
  import json
  from mohawk_fabric import parse_contract_file, adapter_digest
  doc = parse_contract_file("bridge/examples/federated_adapter.example.json")
  print(doc.digest == adapter_digest(doc.vector))  # True
  PY
  ```
  The full real FL Beta gate was rerun on 2027-01-02 after provisioning
  `/tmp/flvenv312` (Python 3.14, torch 2.14.1+cpu, transformers 5.27.1,
  peft 0.22.0) and the CPU llama.cpp build (`/c/Users/rwill/Ghostlink/third_party/llama.cpp`
  plus `convert_lora_to_gguf.py`): PASS 6/6 scenarios, 233 PASS lines /
  205 harness assertions, 0 failed/notes/unverified (`make fl-beta-full`;
  log `experiments/fed_eval/results_fl_beta_real_20270102/fl_beta_real_run4.log`).
  It is not part of this quickstart, which uses the mock/fake workers. The
  current run has 233 `[PASS]` lines; the earlier 2026-12-29 run reported
  445 in this file, so quote the current count, not the stale one.
- **No WAN/full-model/throughput claims.** Phase 2/FL evidence is functional
  loopback/CI evidence unless a gate explicitly says otherwise.

## 8. Troubleshooting

| Symptom | Likely cause | Fix |
| --- | --- | --- |
| `Connection refused` | mock/Gateway not running or wrong port | start mock; copy the printed URL; check `--port` |
| `401 invalid_api_key` | missing/wrong `Authorization: Bearer` | set `MAHWAWK_API_KEY`; `/health` is public by design |
| `503` on first chat, then success | mock `--fail-first-chats` test hook, or Gateway fail-closed | expected in the no-retry test; the SDK does not retry |
| Optional status returns `None`/nil | Gateway 404/405 or mock `--omit-status` | expected; use a mock without `--omit-status` or implement the endpoint |
| `ContractError: digest...` | vector modified without re-digesting | regenerate/adjust the artifact; do not hand-edit the digest |
| `ContractError: coverage gap/overlap` | placement plan not a partition | fix layer ranges; validator coverage rules |
| `cargo: offline registry error` | Cargo cache missing crates | run `cargo fetch` once with network, or drop `--offline` |
| `node --test` hangs | leftover mock child keeps stdio open | use `--test-force-exit` (orchestrator does) and kill mocks |
| Port already in use | another mock/Gateway | pass `--port 0` (ephemeral) or a free port |

## 9. Verification checklist

- [ ] `make verify` green (baseline; unchanged by this effort)
- [ ] `make sdk-conformance` green with 4/4 SDK CLIs and test suites
- [ ] `make bench-smoke` runs and prints the microbenchmark disclaimer
- [ ] `python3 -m mohawk_fabric --base-url $BASE --prompt hello` returns mock text
- [ ] curl `/health`, `/version`, `/v1/models`, chat non-stream + stream
- [ ] 401 without key; 503 observed once without retry (stats `chat_attempts == 1`)
- [ ] optional status endpoints present/404 behavior understood
- [ ] clean-room `make sdk-conformance` passes from a copy without author paths
- [ ] no new claims: no WAN, full-model FL, or production throughput/latency numbers

## 10. Cleanup

```bash
# stop background mocks/Gateways started by hand
pkill -f mock_gateway.py || true
# remove temporary venv/clean copy if desired
rm -rf .venv-sdk /tmp/mf-clean
```

Do not commit API keys, local key material, or mock credentials used outside
the test double. See `docs/SECURITY_ROTATION.md` for real key handling.