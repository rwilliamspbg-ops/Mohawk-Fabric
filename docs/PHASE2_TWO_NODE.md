# Phase 2.1: two-node split-inference harness

Status: local loopback spike. This is not part of `make verify` and is not yet
in CI, because it requires a llama.cpp build with RPC support and a GGUF.

## What it proves

The harness starts two `ggml-rpc-server` workers and one `llama-server`
coordinator on loopback, loads a small GGUF, and splits layers across the
coordinator plus both workers. It then sends one OpenAI-compatible chat
request and checks:

- the coordinator returned HTTP 200 and non-empty content;
- the verbose coordinator log assigned layers to both `RPC0` and `RPC1`;
- both RPC devices have non-zero model and KV buffer sizes.

The current example uses the 15M-parameter `stories15M-q4_0.gguf` model (7
layers), which splits 4/3 across the two workers.

## Run

Prerequisites:

- a llama.cpp build with `-DGGML_RPC=ON`;
- `llama-server` and `ggml-rpc-server` from that same build (RPC protocol
  versions must match);
- a small GGUF. The default example is
  `~/Ghostlink/models/stories15M-q4_0.gguf`.

Build the RPC binaries if needed:

```sh
cmake -S . -B build -DGGML_RPC=ON
cmake --build build --target llama-server ggml-rpc-server -j
```

Run:

```sh
make two-node
```

Or with explicit paths:

```sh
python3 scripts/two_node_split_harness.py \
  --model ~/Ghostlink/models/stories15M-q4_0.gguf \
  --llama-server ~/.local/llama/src/build/bin/llama-server \
  --rpc-server ~/.local/llama/src/build/bin/ggml-rpc-server
```

Use `--keep-logs` to retain coordinator/worker logs on success; on failure the
log directory is printed automatically. `--dry-run` prints the commands without
starting processes.

Example result on this machine:

```text
PASS two-node split inference
  model: /home/ryan/Ghostlink/models/stories15M-q4_0.gguf
  coordinator: http://127.0.0.1:38405
  rpc workers: 127.0.0.1:59301, 127.0.0.1:50197
  layers: {'RPC0': 4, 'RPC1': 3}
  buffers MiB: RPC0-model=2.14, RPC0-kv=1.12, RPC1-model=10.41, RPC1-kv=0.56
  content: Suddenled, a big, scary monster appeared in front of
```

Rerun 2026-12-29 on this host: `make two-node` exit 0 with the same
`stories15M-q4_0` model and a 4/3 layer split (log `/tmp/two-node-run.log`).

## Phase 2 status

| Subphase | Command | Result | Scope / caveat |
| --- | --- | --- | --- |
| 2.1 split harness | `make two-node` | PASS | two RPC workers + coordinator; real layer/buffer evidence |
| 2.2 failover | `make failover` | PASS default (supervisor) | in-flight 503, replacement, follow-up 200; `--mode raw` exits 1 by design (llama.cpp SIGABRT) |
| 2.3 authz | `make authz` | PASS | missing/wrong keys 401, correct key 200; `/health` is public in this build |
| 2.4 parity | `make parity` | PASS 3/3 | same model/content/usage split vs single-node; tiny CPU loopback |

`make phase2` runs 2.2–2.4. None are part of `make verify` or CI: they need a
llama.cpp build with RPC support and a GGUF, like the Phase 2.1 harness. The
failover supervisor is a harness boundary, not the production control plane.

## What the 2.1 harness does not prove

This harness itself is not a LAN, GPU, latency, failover, authz, or
single-node-parity test. It does not exercise the AGPL plugin and does not
make it a requirement. Phase 2.2–2.4 have their own scoped tests and docs;
no throughput claim should be inferred from the tiny model or loopback run.

## Phase 2.2 worker failover

Default `make failover` runs the supervisor/gateway path: it kills one RPC
worker mid-generation, returns a clear JSON 503 (`rpc_failover`) for the
in-flight request, replaces the worker and coordinator, and serves a follow-up
HTTP 200. It passes 3/3 here. `--mode raw` keeps the direct-coordinator
scenario and exits 1 by design because llama.cpp aborts with `SIGABRT` and the
client gets `RemoteDisconnected`; that raw failure is preserved, not hidden.

The supervisor is a loopback harness boundary, not Ghostlink's production
control plane; production still needs health checks, draining, retry/fallback
policy, and real replacement semantics. See
[docs/PHASE2_FAILOVER.md](PHASE2_FAILOVER.md).

## Phase 2.3 authz and 2.4 parity

`make authz` asserts missing/wrong API keys return 401 for
`/v1/chat/completions` and the correct key returns 200; `/health` is public
in this llama.cpp build and is documented as a liveness probe, not an auth
oracle. `make parity` runs three independent trials and requires the same
model id, exact content, and exact usage for single-node vs two-worker RPC,
with genuine split evidence. See
[docs/PHASE2_AUTHZ.md](PHASE2_AUTHZ.md) and
[docs/PHASE2_PARITY.md](PHASE2_PARITY.md).

## Troubleshooting

- `RPC handshake failed` or `version mismatch`: the coordinator and RPC server
  are from different llama.cpp builds. Use one build for both.
- The model's training context is smaller than `--ctx-size`; keep the default
  128 or lower for this tiny model.
- If no layer assignments appear, the coordinator may not have used the RPC
  backends; check the coordinator log and the `--rpc`/`--tensor-split` arguments.

## License

The harness is Apache-2.0 with the core. llama.cpp is MIT; the GGUF has its own
license. This repo does not vendor the binaries or the model.