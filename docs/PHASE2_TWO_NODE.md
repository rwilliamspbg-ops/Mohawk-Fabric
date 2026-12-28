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

## What it does not prove

This is not a LAN, GPU, latency, failover, authz, or single-node-parity test.
It does not exercise the AGPL plugin and does not make it a requirement. Those
are Phase 2.2–2.4 / Phase 3 concerns. No throughput claim should be inferred
from this tiny model or loopback run.

## Phase 2.2 worker failover (currently red)

`make failover` runs the same two-worker split, starts a generation that
outlives the kill, SIGKILLs one worker, and requires either a completed request
or a clean HTTP 5xx JSON error while the coordinator stays alive.

Current result: **FAIL**. The llama.cpp RPC coordinator aborts with `SIGABRT`
(-6) when a worker dies mid-request, and the client gets an opaque
`RemoteDisconnected` instead of an HTTP error. That is not a clean failover.
The test is a regression gate for the required behavior; it is not part of
`make verify`. Fixing it needs a supervisor/gateway (or Ghostlink's RPC
supervisor) that drains/fails the in-flight request with a clear 5xx and keeps
the service recoverable.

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