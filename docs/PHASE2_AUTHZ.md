# Phase 2.3: two-node API-key authorization test

Status: local loopback spike. This is not part of `make verify` and is not in CI
yet, because it requires a llama.cpp build with RPC support and a GGUF, same as
the Phase 2.1 harness. It is a separate script (`scripts/two_node_authz_test.py`)
and does not modify the shared harness.

## What it proves

The test starts two `ggml-rpc-server` workers plus one `llama-server`
coordinator on loopback, loads a small GGUF, splits layers across all three
devices (`--tensor-split 1,1,1`), and starts the coordinator with
`--api-key-file` pointing at a key generated at run time. It then sends the
*same* chat request (same valid model id, same prompt) with three credential
states and asserts:

| Request | Expected | Observed |
| --- | --- | --- |
| `/v1/chat/completions`, no `Authorization` header | 401 | 401 `{"error":{"message":"Invalid API Key","type":"authentication_error","code":401}}` |
| `/v1/chat/completions`, `Authorization: Bearer <wrong>` | 401 | 401, same error body |
| `/v1/chat/completions`, `Authorization: Bearer <correct>` | 200 + non-empty `choices[0].message.content` | 200, non-empty content, `usage.total_tokens` present |
| `/health`, no key | 200 `{"status":"ok"}` | 200 |
| `/health`, wrong key | 200 `{"status":"ok"}` | 200 |
| `/health`, correct key | 200 `{"status":"ok"}` | 200 |

The 200 case is the control: it proves the request payload is valid, so the 401s
cannot be explained by a bad model id or malformed body. The only variable
between the three chat cases is the credential.

The model id comes from `/v1/models` using the correct key, so an unknown model
name can never masquerade as an auth failure.

## /health: the actual auth behavior

llama.cpp 1.1.1-dev (commit `7f6ead1`, the build under test) does **not**
authenticate `/health`. It answers `200 {"status":"ok"}` with no key at all,
with a wrong key, and with the right key. Consequences:

- `/health` is a public liveness probe. It leaks no key material and no model
  state, only that the process is up.
- `/health` must not be used as an auth oracle: a 200 there says nothing about
  whether credentials are enforced, and a 401 there would not mean the cluster
  is down (an unauthenticated monitor would see a false failure).
- Other endpoints do require the key. `/v1/models` returns 401 without one
  (observed; the test uses it as its readiness probe with the key, but does not
  assert it, to keep the contract surface focused on chat completions).

The test asserts this observed behavior rather than assuming it. The expected
statuses are constants at the top of the script (`HEALTH_EXPECTED = 200`); if a
build starts enforcing auth on `/health`, the test fails on purpose and
`docs/PHASE2_AUTHZ.md` must be updated with the new matrix. The failure mode is
loud, not silent.

## Run

Prerequisites: a llama.cpp build with `-DGGML_RPC=ON`, with `llama-server` and
`ggml-rpc-server` from that same build (RPC protocol versions must match), and
a small GGUF. Defaults:

- model: `~/Ghostlink/models/stories15M-q4_0.gguf`
- binaries: `~/.local/llama/src/build/bin/llama-server`, `.../ggml-rpc-server`

```sh
python3 scripts/two_node_authz_test.py
```

Options: `--model`, `--llama-server`, `--rpc-server`, `--tensor-split` (default
`1,1,1`), `--ctx-size`, `--prompt`, `--max-tokens`, `--timeout` (startup,
default 120s), `--keep-logs`, `--dry-run`. `--workers` other than 2 exits 2,
because this is the two-node case.

Example output (exit 0):

```
PASS two-node API-key authz
  model: /home/ryan/Ghostlink/models/stories15M-q4_0.gguf
  coordinator: http://127.0.0.1:35557
  rpc workers: 127.0.0.1:33365, 127.0.0.1:51439
  tensor-split: 1,1,1
  api key: ephemeral 0600 file (not printed, not stored in repo)
  [PASS] chat, no key: HTTP 401 error.code=401 (auth rejected)
  [PASS] chat, wrong key: HTTP 401 error.code=401 (auth rejected)
  [PASS] chat, correct key: HTTP 200, content='Suddenled, a big, scary monster appeared in front of'
  [PASS] chat, correct key usage: usage={'completion_tokens': 16, ...}
  [PASS] /health, no key: HTTP 200, body={'status': 'ok'}
  [PASS] /health, wrong key: HTTP 200, body={'status': 'ok'}
  [PASS] /health, correct key: HTTP 200, body={'status': 'ok'}
```

Exit codes: `0` pass, `2` missing tool/model/unsupported flag (for example a
nonexistent `--model`), `3` assertion failure or startup failure (coordinator
never came up; logs are printed to stderr and, with `--keep-logs`, the temp dir
is kept). On success the temp dir is removed; on failure it is kept and its
path printed.

## Key handling

The test never uses a committed credential. Each run generates a 48-hex-char key
with `secrets.token_hex(24)` and a separate wrong key, writes the real key to a
`0600` file in a `mkdtemp` directory, and passes it via `--api-key-file`
(multiple keys are comma-separated for `--api-key`; the file form is used here
so the value does not appear in the process argument list). The key is never
printed, logged, or written into the repo; the temp dir and its key file are
removed on success. Requests go to `127.0.0.1` only.

## Negative control (verified)

Removing `--api-key-file` from a scratch copy of the script (coordinator with no
auth configured) makes the test exit `3` and fail exactly the two assertions
that matter:

```
[FAIL] chat, no key: HTTP 200, expected 401
[FAIL] chat, wrong key: HTTP 200, expected 401
[PASS] chat, correct key: HTTP 200, ...
```

This confirms the 401 assertions are load-bearing rather than vacuous, and that
a misconfigured key file is caught instead of silently passing.

## What is not covered

- Network exposure: loopback only. No LAN bind, TLS, firewall, or reverse-proxy
  auth policy is tested.
- Key management: one key, no rotation, no multiple-key list, no expiry, no
  constant-time comparison analysis, no per-key rate limits.
- Other endpoints and shapes: `/v1/completions`, `/v1/embeddings`,
  `/v1/models` (observed 401, not asserted), streaming SSE, and error bodies
  for malformed requests with a valid key.
- RPC workers themselves: `ggml-rpc-server` speaks a binary protocol, not HTTP,
  so there is no credential surface there; only the coordinator is tested.
- Failover, GPU affinity, and split correctness: covered by the Phase 2.1/2.2
  harnesses, not here.

If any of those become required, they are separate tests; this file stays
focused on the credential contract of the coordinator.