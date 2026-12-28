# Phase 2.2: worker failover with a loopback supervisor/gateway

Status: implemented and verified on this machine. The default failover test
(`python3 scripts/two_node_failover_test.py`, and therefore `make failover`)
passes 3/3 with exit 0. `--mode raw` exits 1 by design and shows the llama.cpp
coordinator abort that the supervisor avoids. This is a loopback harness
boundary, not a production control plane.

## 1. Raw failure (preserved, not hidden)

Without a gateway, the llama.cpp RPC coordinator aborts when an RPC worker dies
mid-request: the process exits with SIGABRT (-6), and the client gets
`RemoteDisconnected` instead of an HTTP JSON error.

Reproduce:

```sh
python3 scripts/two_node_failover_test.py --mode raw
echo $?
```

Observed (exit 1 by design):

```text
killing RPC worker 127.0.0.1:43719 (pid 178076)
RAW MODE (expected red): llama.cpp coordinator died from a signal after the worker kill
  coordinator exit: 6 (signal 6)
  worker killed: 127.0.0.1:43719 (pid 178076)
  client result: {'error': "RemoteDisconnected('Remote end closed connection without response')"}
raw attempt 1 result: exit=1 aborted=True opaque=False
RAW MODE (expected red): coordinator SIGABRT in 1/1 attempts; raw exits 1 by design
```

The coordinator log contains the RPC failure and the abort:

```text
.../ggml/src/ggml-rpc/ggml-rpc.cpp:862: Remote RPC server crashed or returned malformed response
send failed (bytes_sent=0, size_to_send=1)
```

The test uses `--kill-delay 0.25` and `--max-tokens 1024` so the kill lands
mid-generation. If a request finishes before the kill, that attempt retries
with a smaller delay (up to 3 times) before reporting a setup failure.

Raw mode is a demonstration of the known bug, not the default gate. It exits
1 when the coordinator aborts or the client only sees an opaque disconnect, and
0 only if every requested attempt stayed clean. `--raw-attempts N` runs N
attempts and aggregates: one run of 3 produced 1 SIGABRT and 2 opaque
disconnects with the coordinator alive, while all three coordinator logs still
contained the `Remote RPC server crashed` line; single-attempt raw was 3/3
SIGABRT. The abort is the common/expected manifestation, but the opaque
disconnect is the same RPC failure in a build/thread state that kept the
process alive. Neither is an HTTP error.

## 2. Supervisor/gateway design

`scripts/failover_supervisor.py` (new) owns the whole loopback stack:

- two `ggml-rpc-server` workers and one `llama-server` coordinator, started by
  the supervisor with `--rpc 127.0.0.1:port1,127.0.0.1:port2` and
  `--tensor-split 1,1,1`;
- an HTTP gateway on a separate port that proxies
  `POST /v1/chat/completions` (and `/v1/completions`), `GET /health`, and
  `GET /v1/models` to the coordinator;
- a monitor thread that polls worker/coordinator pids every 150 ms.

On a worker or coordinator death (unexpected exit, including SIGKILL/SIGABRT):

1. state becomes `recovering` and `failure_reason` is recorded;
2. the in-flight request fails at the gateway with HTTP 503 JSON
   `error.code = rpc_failover` and `Retry-After: 2`; new requests get
   `error.code = rpc_failover_in_progress`; the gateway does not proxy to a
   dead coordinator;
3. the dead worker is restarted on the same port (a fresh port only if the bind
   fails), and the coordinator is stopped (SIGTERM up to 1 s, then SIGKILL) and
   restarted with the full worker list;
4. the supervisor waits for `/v1/models` on the new coordinator, then returns to
   `healthy` and increments `recoveries`.

Why restart the coordinator: this llama.cpp build has no RPC hot-reload for
`--rpc`, and the coordinator aborts when an RPC backend dies mid-request.
Replacement therefore means a new coordinator process with the same model and
worker list. The in-flight request is never silently retried: the client gets
a 503 and should retry. A later request succeeds once the replacement is ready.

The supervisor writes an atomic JSON status file (path passed with
`--status-file`) containing the gateway URL, coordinator pid/port, each
worker's index/port/pid, `recoveries`, `failure_reason`, and `state`. The test
reads it before the kill and after recovery to verify that both the worker and
the coordinator were actually replaced.

The process stays alive across failures: recovery is retried, and if the stack
cannot become healthy the state stays `failed`, `/health` returns 503, and the
monitor keeps retrying. It exits only on SIGTERM/SIGINT (clean shutdown of
children) or an initial startup failure.

**Harness boundary, not production.** This is a Python process that owns a
loopback two-worker stack for the test. It is not a production control plane,
does not implement multi-node scheduling, draining, or retry policies, and
makes no LAN/GPU/throughput/latency claim. It also contains no AGPL code and
does not link the AGPL plugin.

## 3. Test modes and commands

Default is supervisor mode. `--mode raw` preserves the direct-coordinator
scenario.

```sh
python3 scripts/two_node_failover_test.py                 # default: supervisor, exit 0 on pass
python3 scripts/two_node_failover_test.py --mode raw      # direct coordinator, exit 1 expected (red)
python3 scripts/two_node_failover_test.py --kill-worker 2 # kill the second RPC worker
python3 scripts/two_node_failover_test.py --kill-delay 0.2 --max-tokens 512
python3 scripts/two_node_failover_test.py --raw-attempts 3 --mode raw
python3 -m py_compile scripts/failover_supervisor.py scripts/two_node_failover_test.py
make failover
```

Useful options: `--kill-delay` (default 0.25), `--max-tokens` (default 1024,
so the generation outlives the kill), `--request-timeout` (30),
`--recovery-timeout` (30), `--startup-timeout` (60), `--gateway-port`,
`--raw-attempts` (1), `--keep-logs`.

Exit codes: 0 pass, 1 test failure or raw red, 2 missing model/binary. The
test prints the log directory on every run.

## 4. Verified results

Default supervisor mode (three consecutive runs, all exit 0):

```text
PASS supervisor failover (default)
  gateway: http://127.0.0.1:42321
  killed worker: 127.0.0.1:54251 (pid 178153, SIGKILL)
  in-flight response: HTTP 503 code=rpc_failover
  supervisor: alive (pid 178152), recoveries=1
  replaced: coordinator 178155 -> 178265, worker 1 178153 -> 178263
  recovery time: 1.32s
  follow-up: HTTP 200, 289 chars
```

Each of the three runs returned exit 0 with the same shape: in-flight HTTP 503
`rpc_failover`, supervisor alive with `recoveries=1`, a new coordinator pid and
a new worker-1 pid, follow-up HTTP 200 with non-empty content, and an observed
recovery time of 1.32-1.33 s. The supervisor log for that run shows the
sequence:

```text
[recovering] FAILURE DETECTED: RPC worker 1 (pid 178153) exited with -9
[recovering] RECOVERY START: RPC worker 1 (pid 178153) exited with -9
[recovering] RPC worker 1 is not running (exit -9); restarting on port 54251
[recovering] started coordinator on 127.0.0.1:56847 pid 178265 with workers: 54251, 45843
[healthy] RECOVERED in 1.26s (coordinator pid 178265)
```

Other checks:

```text
$ python3 scripts/two_node_failover_test.py --kill-worker 2
PASS supervisor failover (default)
  replaced: coordinator 178789 -> 178900, worker 2 178788 -> 178898
(exit 0)

$ python3 scripts/two_node_failover_test.py --kill-delay 0.2 --max-tokens 512
PASS supervisor failover (default)
  in-flight response: HTTP 503 code=rpc_failover
  recovery time: 1.12s
  follow-up: HTTP 200, 289 chars
(exit 0)

$ make failover
PASS supervisor failover (default)
  in-flight response: HTTP 503 code=rpc_failover
  follow-up: HTTP 200, 289 chars
(exit 0)

$ python3 -m py_compile scripts/failover_supervisor.py scripts/two_node_failover_test.py
(exit 0, no output)

$ python3 scripts/two_node_failover_test.py --mode raw
... SIGABRT (-6) ... client RemoteDisconnected ...
(exit 1 by design)
```

Supplementary manual probe (not part of the default test): with no request in
flight, SIGKILLing worker 2 produced `GET /health` -> 503
`rpc_failover_in_progress` within 1 s, then recovery in 1.26 s with worker 2
and the coordinator replaced, and a follow-up chat completion returned HTTP
200. This exercises the monitor path when the gateway has no in-flight request.

## 5. Client-visible behavior

| Situation | Response |
| --- | --- |
| Worker dies mid-request, in-flight request | HTTP 503 JSON, `error.code = rpc_failover`, `Retry-After: 2`, message says the request was not completed and the stack is recovering |
| New request during recovery | HTTP 503 JSON, `error.code = rpc_failover_in_progress`, `Retry-After: 2` |
| Stack healthy | Normal coordinator response (HTTP 200 or the coordinator's 4xx) |
| Coordinator returns 5xx during a completion | Rewritten to HTTP 503 `rpc_upstream_error`; recovery started |
| Gateway unhealthy at startup / recovery failed | `/health` 503 with the current reason; process stays alive and retries |

The gateway does not retry the in-flight generation and does not hide the 503.
Clients should retry the request after the `Retry-After` window once `/health`
returns 200. The test verifies exactly that: the killed request gets the 503,
the supervisor recovers, and a follow-up request through the same gateway
returns 200.

## 6. What this does not prove / limits

- Loopback only. Not a LAN, GPU, multi-host, authz, or production failover
  test, and not part of `make verify`.
- The supervisor is a harness boundary, not Ghostlink's production control
  plane. A production deployment needs health checks, draining, retry/fallback
  policy, and real worker replacement semantics.
- This llama.cpp build has no RPC hot-reload, so recovery restarts the
  coordinator. Observed new-request downtime is about 1.3 s in these loopback
  runs (an observed test value, not a benchmark or a throughput claim), and the
  in-flight request is lost with a 503.
- Streaming (`stream: true`) is not proxied by this gateway; it returns HTTP
  501 `streaming_not_supported` rather than mis-relaying an SSE stream. The
  harness uses non-streaming JSON only.
- The test uses a 15M-parameter model and 1024 max tokens to widen the
  mid-request window; it is a functional failover test, not a load or soak
  test.
- It does not exercise the AGPL plugin and adds no AGPL code.

## 7. Files and licensing

- `scripts/failover_supervisor.py` (new): loopback supervisor/gateway.
- `scripts/two_node_failover_test.py` (modified): default supervisor mode,
  `--mode raw` preserved for the red demonstration, `--kill-worker` and
  `--raw-attempts` added.
- `docs/PHASE2_FAILOVER.md` (new): this document.

All harness code is Apache-2.0 with the core. llama.cpp is MIT; the GGUF has
its own license. This repo does not vendor the binaries or the model.