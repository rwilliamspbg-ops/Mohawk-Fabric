# Mohawk Fabric SDKs and Gateway client guide

**Version:** contract v1.0.0 · Gateway stable subset v1 · SDK 1.0.0
**Status:** working offline against the shared mock Gateway; production Gateway
integration is validated when Agent A's Gateway is available. This document is
written for an external developer: you should not need to read the internal
harnesses to integrate.

---

## 1. What the SDKs are

Four thin clients and contract models:

| Language | Import / path | Package name | Deps |
| --- | --- | --- | --- |
| Python | `mohawk_fabric` | `mohawk-fabric-sdk` | stdlib only |
| Go | `mohawk` | module `mohawk-fabric/sdk/go` | stdlib only |
| Rust | `mohawk_fabric_sdk` | crate `mohawk-fabric-sdk` | serde/serde_json |
| TypeScript | `mohawk-fabric-sdk` | package `mohawk-fabric-sdk` | none (Node 20+ global fetch) |

They provide:

1. Strict models and parsers for every contract v1.0.0 document
   (`mohawk.node_manifest`, `mohawk.placement_plan`, `mohawk.inference_job`,
   `mohawk.federated_round`, `mohawk.federated_adapter.beta`,
   `mohawk.datapath_capability`).
2. Canonical JSON and the adapter digest rule (SHA-256 over little-endian
   float64 values).
3. A Gateway client for the stable subset in §3, including streaming chat
   completions and optional status endpoints.
4. A shared deterministic mock Gateway (`sdk/mockgateway/mock_gateway.py`) for
   offline development and CI.

They do **not** run inference, load models, train adapters, or implement FL.
The Gateway and the inference engine do that work.

## 2. Contract v1.0.0 in one page

The contract is the orchestration vocabulary between the control plane, the
engine, and the optional AF_XDP plugin. It does not carry tensor bytes;
`ggml-rpc` owns those.

| Schema | Use | Key semantics |
| --- | --- | --- |
| `mohawk.node_manifest` | advertise a node | `capabilities` with os/arch/cores/ram/max model/layers, accelerators, transports |
| `mohawk.placement_plan` | deterministic layer assignment | every layer 0..total_layers-1 covered exactly once; no overlap/gap |
| `mohawk.inference_job` | one inference request | non-empty messages, max_tokens/timeout_ms >= 1 |
| `mohawk.federated_round` | FL Beta round | strategy enum, status enum, >= 1 participant |
| `mohawk.federated_adapter.beta` | tiny/LoRA adapter artifact | 64-float vector, fixed 4x16 by 16x4 shape, digest = SHA-256(LE float64 vector) |
| `mohawk.datapath_capability` | optional AF_XDP plugin | transport `afxd`, version, max frame, zero-copy |

Adapter digest rule (from the real contract, implemented by every SDK):

```text
digest = "sha256:" + hex(SHA-256( little_endian_float64(vector) ))
```

Signature binding (optional, for trusted rounds): when `key_id` is present
(16 hex chars), `signature` must be 64 hex chars and `signature_payload` must
be base64url-encoded canonical compact JSON equal to the artifact minus
`signature`, `key_id`, and `signature_payload`. An unsigned artifact must leave
all three empty. SDK parsers enforce this; the conformance suite includes
negative cases for a digest mismatch, an unsigned artifact with a key id, a bad
shape, and placement overlap.

### Canonical JSON

Canonical form: UTF-8, object keys recursively sorted, no insignificant
whitespace. Parsed models re-serialize to this form; conformance asserts
`canonical(parse(doc)) == canonical(doc)` for all six examples. Use
`canonical_json`/`stableStringify`/`CanonicalJSON` when you need to sign or
compare artifacts.

## 3. Gateway stable v1 subset

The subset is deliberately small and mock-compatible. Status endpoints are
optional: a Gateway that has not implemented them answers 404/405, and clients
return `None`/`null`/nil rather than failing.

| Method | Path | Auth | Response / notes |
| --- | --- | --- | --- |
| GET | `/health` | no | liveness; `{"status":"ok",...}` |
| GET | `/version` | no (mock) | name, version, `contract_version`, default transport, plugin state |
| GET | `/v1/models` | yes | OpenAI-style `{"object":"list","data":[{id,object,created,owned_by}]}` |
| POST | `/v1/chat/completions` | yes | OpenAI-compatible completion or SSE stream |
| GET | `/api/nodes` | yes (beta) | optional; 404/405 = not exposed |
| GET | `/api/federation/status` | yes (beta) | optional; 404/405 = not exposed |
| GET | `/api/plugin/status` | yes (beta) | optional; 404/405 = not exposed |

Chat request (OpenAI-style, trimmed to the supported fields):

```json
{
  "model": "mock-model",
  "messages": [{"role": "user", "content": "hello"}],
  "max_tokens": 128,
  "stream": false
}
```

Non-stream response:

```json
{
  "id": "chatcmpl-mock-1",
  "object": "chat.completion",
  "created": 1767225600,
  "model": "mock-model",
  "choices": [{"index": 0, "message": {"role": "assistant", "content": "..."}, "finish_reason": "stop"}],
  "usage": {"prompt_tokens": 5, "completion_tokens": 12, "total_tokens": 17}
}
```

Stream response: SSE `data:` chunks, ending with `data: [DONE]`; the final
chunk may include `usage`. The mock uses chunked transfer encoding; real Gateways
may close-delimit or chunk. Clients handle both.

Errors use `{"error":{"message","type","param","code"}}`; HTTP 401 is
`invalid_api_key`, 404/405 optional status, 503 is a clear fail-closed
condition. See `docs/API.md` when Agent A publishes the full Gateway reference;
the subset here is the compatibility contract for the SDKs.

## 4. Quick start by language

Start the shared mock (prints a JSON URL on stdout; use `--port 0` for an
ephemeral port):

```bash
python3 sdk/mockgateway/mock_gateway.py --port 0
# {"url": "http://127.0.0.1:41234", "mock": true, "contract_version": "1.0.0"}
```

### Python (stdlib only)

```python
from mohawk_fabric import ChatMessage, Client

client = Client("http://127.0.0.1:41234")   # add api_key="..." when required
print(client.health())
print(client.version())
print(client.model_ids())

reply = client.chat_completion([ChatMessage("user", "hello")], max_tokens=64)
print(reply.text)
print(reply.usage)

for chunk in client.chat_stream([ChatMessage("user", "hello")], max_tokens=64):
    for choice in chunk.choices:
        if choice.delta and choice.delta.content:
            print(choice.delta.content, end="")
```

Optional status:

```python
nodes = client.nodes()                 # list or None
federation = client.federation_status()  # dict or None
plugin = client.plugin_status()         # dict or None
```

Contract models:

```python
from mohawk_fabric import parse_contract_file, adapter_digest, canonical_json
plan = parse_contract_file("bridge/examples/placement_plan.example.json")
print(canonical_json(plan.to_dict()))
adapter = parse_contract_file("bridge/examples/federated_adapter.example.json")
print(adapter.digest == adapter_digest(adapter.vector))
```

CLI smoke: `python3 -m mohawk_fabric --base-url URL --prompt "hello" --stream`.

Install (optional, not required): `pip install -e sdk/python` (no runtime
dependencies).

### Go

```go
package main

import (
    "context"
    "fmt"
    "log"

    mohawk "mohawk-fabric/sdk/go"
)

func main() {
    client := mohawk.NewClient("http://127.0.0.1:41234")
    health, err := client.Health(context.Background())
    if err != nil {
        log.Fatal(err)
    }
    fmt.Println(health["status"])

    reply, err := client.ChatCompletion(context.Background(),
        []mohawk.ChatMessage{{Role: "user", Content: "hello"}},
        mohawk.ChatOptions{Model: "mock-model", MaxTokens: 64})
    if err != nil {
        log.Fatal(err) // *mohawk.APIError carries status/code; no retry happened
    }
    fmt.Println(reply.Text())

    stream, err := client.ChatStream(context.Background(),
        []mohawk.ChatMessage{{Role: "user", Content: "hello"}},
        mohawk.ChatOptions{Model: "mock-model", MaxTokens: 64})
    if err != nil {
        log.Fatal(err)
    }
    defer stream.Close()
    for {
        chunk, ok, err := stream.Next()
        if err != nil || !ok {
            break
        }
        for _, choice := range chunk.Choices {
            if choice.Delta.Content != nil {
                fmt.Print(*choice.Delta.Content)
            }
        }
    }
    fmt.Println()
}
```

Contract models and canonical JSON:

```go
planAny, err := mohawk.ParseContractFile("bridge/examples/placement_plan.example.json")
plan := planAny.(*mohawk.PlacementPlan)
raw, _ := os.ReadFile("bridge/examples/federated_adapter.example.json")
adapterAny, err := mohawk.ParseContract(raw)
adapter := adapterAny.(*mohawk.FederatedAdapter)
canonical, err := mohawk.CanonicalJSON(raw) // sorted keys, compact
digest := mohawk.AdapterDigest(adapter.Vector)
```

Run the Go conformance CLI: `cd sdk/go && go run ./cmd/conformance --root ../..`.

### Rust

```rust
use mohawk_fabric_sdk::client::{ChatMessage, ChatOptions, Client};

fn main() -> Result<(), Box<dyn std::error::Error>> {
    let client = Client::new("http://127.0.0.1:41234");
    let health = client.health()?;
    println!("{}", health.get("status").and_then(|value| value.as_str()).unwrap_or("unknown"));
    let reply = client.chat_completion(
        &[ChatMessage { role: "user".into(), content: "hello".into() }],
        ChatOptions { model: Some("mock-model".into()), max_tokens: 64, temperature: None },
    )?;
    println!("{}", reply.text());
    let chunks = client.chat_stream(
        &[ChatMessage { role: "user".into(), content: "hello".into() }],
        ChatOptions { model: Some("mock-model".into()), max_tokens: 64, temperature: None },
    )?;
    let text: String = chunks.iter()
        .flat_map(|chunk| chunk.choices.iter())
        .filter_map(|choice| choice.delta.content.clone())
        .collect();
    println!("{text}");
    Ok(())
}
```

The Rust client is synchronous and uses plain HTTP only (no TLS stack). For
HTTPS, terminate TLS at a trusted proxy or use the Go/Python/TypeScript clients.
`chat_stream` materializes the SSE body (bounded by `max_tokens`); incremental
streaming is a planned v1.1 enhancement.

Contract parsing and the digest:

```rust
use mohawk_fabric_sdk::contract::{parse_text, adapter_digest, canonical_json};
let document = parse_text(std::fs::read_to_string("bridge/examples/federated_adapter.example.json")?)?;
let adapter = match document { mohawk_fabric_sdk::Document::FederatedAdapter(a) => a, _ => unreachable!() };
assert_eq!(adapter.digest, adapter_digest(&adapter.vector));
```

Conformance: `cd sdk/rust && cargo run --offline --bin conformance -- ../..`;
tests: `cargo test --offline`.

### TypeScript

```js
import { Client } from "mohawk-fabric-sdk"; // or "../src/index.js" in-repo

const client = new Client("http://127.0.0.1:41234");
console.log(await client.health());

const reply = await client.chatCompletion(
  [{ role: "user", content: "hello" }],
  { model: "mock-model", maxTokens: 64 },
);
console.log(reply.choices[0].message.content);

const text = await client.chatStreamText(
  [{ role: "user", content: "hello" }],
  { model: "mock-model", maxTokens: 64 },
);
console.log(text);
```

Contract parsing:

```js
import { parseContract, adapterDigest, stableStringify } from "mohawk-fabric-sdk";
import { readFileSync } from "node:fs";

const doc = JSON.parse(readFileSync("bridge/examples/federated_adapter.example.json", "utf8"));
parseContract(doc); // throws ContractError on violation
console.log(doc.digest === adapterDigest(doc.vector));
console.log(stableStringify(doc)); // canonical JSON
```

No `npm install` is required for the in-repo package (zero dependencies);
`npm test` runs the node:test smoke suite, `node test/conformance_cli.js` runs
the conformance CLI.

## 5. Error handling and the no-retry rule

- `ContractError` (Python/Go/Rust/TS): local input or document violation; no
  network request is made.
- `TransportError` (Python `TransportError`, Go `*TransportError`, Rust
  `SdkError::Transport`, TS `TransportError`): connection failure/timeout or
  unusable response. No retry.
- `ApiError` (Python `ApiError`, Go `*APIError`, Rust `SdkError::Api`, TS
  `ApiError`): Gateway responded non-2xx. Carries `status`, `code`, `message`,
  and optional `retryAfter`/headers. **The SDK does not retry POST
  /v1/chat/completions.** A 503 may mean the request was processed or not;
  retrying is an explicit policy with your own idempotency/observability.
- Optional status endpoints: 404/405 maps to `None`/`null`/nil
  (`ErrNotExposed` in Go/Rust), not to an API error.
- Timeouts are per request (default 30 s); streaming uses the same budget.

If you need retries: implement them above the SDK, log the attempt, and only
retry idempotent reads or explicitly safe operations; never silently retry an
in-flight completion.

## 6. Mock Gateway and test hooks

`sdk/mockgateway/mock_gateway.py` is a stdlib test double, not a product
Gateway. It implements the stable subset with deterministic canned replies and
adds internal hooks:

- `--api-key KEY`: require `Authorization: Bearer KEY` for model/chat/status
  routes; `/health` and `/version` remain public; `/__mock/stats` is
  unauthenticated (test-only).
- `--fail-first-chats N`: return 503 for the first N chat attempts to test
  fail-closed behavior and the no-retry rule.
- `--omit-status`: 404 the optional status routes to test the `None`/nil path.
- `/__mock/stats`: request/chat/auth counters for assertions.
- Deterministic reply, fixed `created`, fixed model id `mock-model`.

Flags are documented in `sdk/mockgateway/mock_gateway.py` and are not part of
the Gateway API.

## 7. Conformance

Run the full gate from the repository root:

```bash
make sdk-conformance
# equivalent: python3 sdk/conformance/run.py --root .
```

It runs, in order:

1. `scripts/validate_contract.py` — official hashes, schema, examples, semantics.
2. Each SDK's conformance CLI: manifest hashes, parse + canonical round-trip
   for all 6 examples, 8 negative mutations, and Gateway smoke checks
   (health/version/models/chat/stream parity/401/503 no retry/optional 404/
   status present).
3. Each SDK's test suite: `go test ./...`, `cargo test --offline`,
   `node --test --test-force-exit test/client.test.js`, Python compileall.

Current result on 2026-12-28:

```text
[PASS] contract-validator     contract ok: 6 examples, 8 artifacts
[PASS] python                 6/6 examples, 8/8 negatives, 9/9 integration
[PASS] go                     6/6 examples, 8/8 negatives, 15/15 integration
[PASS] rust                   6/6 examples, 8/8 negatives, 40/40 integration
[PASS] ts                     6/6 examples, 8/8 negatives, 26/26 integration
sdk_conformance: pass
```

Negative cases per SDK: missing required field, unknown property, bad enum,
adapter digest mismatch, placement overlap, unsigned artifact with key_id, bad
adapter shape, empty messages. Adding a new example requires updating all four
parsers and the conformance expectations; the official validator is the
source of truth for schema/hash changes.

Conformance JSON shape (per SDK):

```json
{"sdk":"go","contract_version":"1.0.0","manifest_artifacts":8,"manifest_pass":true,
 "examples":6,"examples_pass":6,"negatives":8,"negatives_pass":8,
 "integration_checks":15,"integration_passed":15,"failures":[]}
```

## 8. FL Beta adapter integration (scope guardrail)

FL Beta is tiny/LoRA on 2-3 LAN clients. The SDK can parse, validate, and
round-trip the published adapter artifact and its digest, but it does not train,
aggregate, or distribute models.

- Scope: tiny models/LoRA adapters, 2-3 LAN clients, localhost/token auth.
- Out of scope: full-model FL, pre-training, WAN, remote plugin, production
  throughput claims.
- Artifact rules: 64-float vector, 4x16/16x4 shape, digest over LE float64,
  optional HMAC signature binding; keep keys out of repositories and rotate
  per `docs/SECURITY_ROTATION.md`.
- Integration path: client trainer produces a vector → coordinator verifies
  digest/participants → aggregates → publishes adapter with digest → engine
  loads/re-plans. SDKs are used by tools/tests that inspect the artifact, not
  as a training runtime.
- The FL full real gate is documented in `docs/PHASE3_FL_BETA.md` and was not
  rerun by the SDK effort; do not attribute a new PASS to the SDKs.

## 9. Packaging, pinning, limitations

- Python: `PYTHONPATH=sdk/python` or `pip install -e sdk/python`; stdlib only.
- Go: `replace`/`require` the module or run from the repo; stdlib only.
- Rust: path dependency or `cargo run` in `sdk/rust`; serde/serde_json.
- TypeScript: no install needed in-repo; `package.json` exports
  `.`, `./contract`, `./client`.
- Contract version: 1.0.0. Do not change `bridge/` schema/manifests without
  Parent approval; the SDKs are built against that exact hash manifest.
- Gateway version: the stable subset is independent of Agent A's full Gateway;
  if a response field changes, update the client and this document together.
- Rust: plain HTTP only, buffered stream. Go/Python/TS: HTTPS via the runtime's
  HTTP stack.
- No production throughput/latency claims; see `docs/BENCHMARKS.md`.

## 10. Required schema/API changes

None required for this delivery. The SDKs, mock, and conformance suite are
consistent with contract v1.0.0 and the stable subset as documented. If the
Gateway exposes additional required fields or different error codes, record it
as a versioned subset change and re-run `make sdk-conformance`; do not change
the v1.0.0 schema without Parent approval.