# Mohawk Fabric SDKs

Thin clients and contract v1.0.0 models for **Go**, **Rust**, **Python**, and
**TypeScript**. The SDKs speak the bridge contract and the stable Gateway v1
subset; they do not implement inference and do not replace the Gateway.

- Contract: `bridge/bridge_contract.schema.json` v1.0.0 (6 examples, 8 artifacts).
- Gateway subset: `GET /health`, `GET /version`, `GET /v1/models`,
  `POST /v1/chat/completions` (SSE streaming), plus optional
  `GET /api/nodes`, `/api/federation/status`, `/api/plugin/status`
  (404/405 is treated as "not exposed").
- Test double: `sdk/mockgateway/mock_gateway.py` (stdlib, deterministic).
- Full guide: [`../docs/SDK.md`](../docs/SDK.md).
- Operator quickstart: [`../docs/OPERATOR_QUICKSTART.md`](../docs/OPERATOR_QUICKSTART.md).

## Quick start

From the repository root, with Python 3.10+, Go 1.22+, Rust 1.82+, and Node 20+:

```bash
# 1. Start the mock Gateway (test double) on a free port
python3 sdk/mockgateway/mock_gateway.py --port 0 &
# prints {"url": "http://127.0.0.1:PORT", ...}

# 2. Python (stdlib only)
PYTHONPATH=sdk/python python3 -m mohawk_fabric \
  --base-url http://127.0.0.1:PORT --prompt "hello"

# 3. Run the full conformance gate (official validator + all four SDKs + tests)
make sdk-conformance

# 4. Controlled micro-benchmark (mock loopback; not a product benchmark)
make bench-smoke
```

Language specifics:

| Language | Package | Run conformance | Run tests |
| --- | --- | --- | --- |
| Python | `sdk/python` (`mohawk_fabric`) | `PYTHONPATH=sdk/python python3 -m mohawk_fabric.conformance_cli --root .` | compileall via `sdk-conformance` |
| Go | `sdk/go` (`mohawk`) | `cd sdk/go && go run ./cmd/conformance --root ../..` | `cd sdk/go && go test ./...` |
| Rust | `sdk/rust` (`mohawk-fabric-sdk`) | `cd sdk/rust && cargo run --offline --bin conformance -- ../..` | `cd sdk/rust && cargo test --offline` |
| TypeScript | `sdk/ts` (`mohawk-fabric-sdk`) | `cd sdk/ts && node test/conformance_cli.js` | `cd sdk/ts && node --test test/client.test.js` |

Each SDK has a conformance CLI that prints one JSON object:

```json
{"sdk":"go","contract_version":"1.0.0","manifest_artifacts":8,"manifest_pass":true,
 "examples":6,"examples_pass":6,"negatives":8,"negatives_pass":8,
 "integration_checks":15,"integration_passed":15,"failures":[]}
```

The Python `make sdk-conformance` gate additionally runs the official
`scripts/validate_contract.py` and every SDK's test suite.

## What the SDKs guarantee

- Strict contract parsing: required fields, `additionalProperties: false`,
  enums, constants, bounds, placement coverage, adapter digest, and optional
  HMAC signature binding. Invalid documents raise a typed contract error
  before any network call.
- Canonical JSON: recursively sorted keys, compact separators. The adapter
  digest is SHA-256 over little-endian float64 values, matching
  `scripts/validate_contract.py`.
- Exactly one chat request per call. A 503 (or any non-2xx) is returned to the
  caller; the SDK does **not** retry. Retries are an explicit caller policy.
- Optional status endpoints return `None`/`null`/nil when the Gateway
  answers 404/405 ("not exposed"), instead of treating that as an error.

## What the SDKs do not do

- No inference, no model loading, no llama.cpp, no FL training. They are clients
  and contract models.
- No WAN/full-model FL claims. FL Beta remains tiny/LoRA on 2-3 LAN clients.
- No throughput/latency/product claims. `sdk/bench/smoke.py` is a mock loopback
  micro-benchmark (see `docs/BENCHMARKS.md`).
- The Rust client speaks plain HTTP only (no TLS stack); use the Go/Python/
  TypeScript clients, or a trusted TLS terminator, for HTTPS.
- The SDKs do not vendor the contract. Point them at the repository's
  `bridge/` for conformance; consumers should pin contract v1.0.0.

## Layout

```
sdk/
  README.md                     this file
  conformance/run.py            full gate (validator + 4 SDKs + tests)
  bench/smoke.py                controlled mock loopback micro-benchmark
  mockgateway/mock_gateway.py   shared deterministic mock Gateway (test double)
  go/                           Go client, contract models, conformance CLI
  rust/                         Rust crate, conformance binary, unit tests
  python/                       Python package (stdlib only), conformance CLI
  ts/                           TypeScript package (no deps), conformance CLI, node:test
```

Licence: Apache-2.0, same as the core. The optional AF_XDP plugin remains a
separate AGPL-3.0 repository/process and is not required by any SDK.