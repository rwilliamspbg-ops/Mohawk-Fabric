#!/usr/bin/env python3
"""Edge microbenchmark: real control plane + Gateway + deterministic stub worker.

This measures the Gateway HTTP/routing path end to end against a stub inference
worker that returns a fixed string. It is a machine-specific microbenchmark. It
is NOT inference throughput, NOT tokens/sec, and NOT a product benchmark: no
model generates tokens, and the stub has no knowledge of any model.

Workload (defaults):
  * 100 sequential requests (5 warm-up, discarded)
  * 64 requests at concurrency 1, 8, and 32
  * a 1024-request backlog probe against a separate stub configured with a
    1024-deep listen backlog / 1024-job queue, 32 worker threads, a 200 ms
    per-job delay, and 256 pooled persistent connections, to prove the stub can
    absorb >= 128 pending jobs without rejecting. The probe sends direct
    bridge-contract jobs over pooled persistent connections because the Gateway
    deliberately has no job queue; see "backlog_probe_path" in the JSON.

Output: JSON with claim_level/microbenchmark/non-claims metadata plus raw
per-request samples and the stub's observed queue depth/rejections.

Exit codes: 0 completed, 1 measurement/assertion failure, 2 setup/preflight
failure (bad args, build failure, stack failed to become ready).

Examples:
  python3 scripts/bench_edge.py
  python3 scripts/bench_edge.py --requests 100 --burst 64 \
      --concurrency-levels 1 8 32 --out build/bench/edge.json
"""

from __future__ import annotations

import argparse
import http.client
import json
import os
import platform
import queue
import secrets
import socket
import statistics
import subprocess
import sys
import threading
import time
import traceback
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib import error as urlerror
from urllib import request as urlrequest

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_OUT = ROOT / "build" / "bench" / "edge.json"
CONTENT = "stub response from the deterministic edge benchmark"
MODEL_ID = "m1"
BACKLOG_MIN = 128


def free_port() -> int:
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    sock.close()
    return port


def http_json(
    method: str,
    url: str,
    payload: dict | None = None,
    headers: dict[str, str] | None = None,
    timeout: float = 30.0,
) -> tuple[int, object, dict[str, str]]:
    data = None if payload is None else json.dumps(payload).encode()
    hdrs = dict(headers or {})
    if data is not None:
        hdrs["Content-Type"] = "application/json"
    req = urlrequest.Request(url, data=data, headers=hdrs, method=method)
    try:
        with urlrequest.urlopen(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8", "replace")
            return resp.status, (json.loads(raw) if raw else None), dict(resp.headers)
    except urlerror.HTTPError as exc:
        raw = exc.read().decode("utf-8", "replace")
        try:
            body = json.loads(raw) if raw else None
        except json.JSONDecodeError:
            body = raw
        return exc.code, body, dict(exc.headers)
    except (urlerror.URLError, TimeoutError, ConnectionError) as exc:
        return 0, {"error": {"message": str(exc), "type": "transport_error"}}, {}


def pct(sorted_values: list[float], p: float) -> float:
    if not sorted_values:
        return 0.0
    if len(sorted_values) == 1:
        return round(sorted_values[0], 3)
    idx = min(len(sorted_values) - 1, max(0, int(round((len(sorted_values) - 1) * p / 100.0))))
    return round(sorted_values[idx], 3)


def summarize(
    results: list[dict], elapsed_s: float, expected: int
) -> dict:
    ok = [r for r in results if r.get("ok")]
    lats = sorted(r["latency_ms"] for r in ok)
    return {
        "requests": len(results),
        "expected": expected,
        "completed": len(ok),
        "errors": len(results) - len(ok),
        "latency_ms": {
            "p50": pct(lats, 50),
            "p95": pct(lats, 95),
            "min": round(min(lats), 3) if lats else None,
            "max": round(max(lats), 3) if lats else None,
            "mean": round(statistics.fmean(lats), 3) if lats else None,
        },
        "throughput_rps": round(len(ok) / elapsed_s, 3) if elapsed_s > 0 else None,
        "error_samples": [r for r in results if not r.get("ok")][:5],
    }


def one_request(
    base_url: str,
    api_key: str,
    model: str,
    max_tokens: int = 16,
    timeout: float = 30.0,
) -> dict:
    payload = {
        "model": model,
        "messages": [{"role": "user", "content": "bench"}],
        "max_tokens": max_tokens,
        "stream": False,
    }
    started = time.perf_counter()
    status, body, _ = http_json(
        "POST",
        base_url + "/v1/chat/completions",
        payload,
        {"X-API-Key": api_key},
        timeout=timeout,
    )
    elapsed_ms = (time.perf_counter() - started) * 1000.0
    ok = status == 200 and isinstance(body, dict) and "choices" in body
    return {
        "status": status,
        "ok": ok,
        "latency_ms": round(elapsed_ms, 3),
        "error": None if ok else str(body)[:300],
    }


def burst(
    base_url: str,
    api_key: str,
    model: str,
    count: int,
    concurrency: int,
    timeout: float = 30.0,
) -> tuple[list[dict], float]:
    results: list[dict] = []
    lock = threading.Lock()
    barrier = threading.Barrier(count) if concurrency > 1 else None

    def run(_index: int) -> None:
        if barrier is not None:
            barrier.wait(timeout=30.0)
        result = one_request(base_url, api_key, model, timeout=timeout)
        with lock:
            results.append(result)

    started = time.perf_counter()
    if concurrency <= 1:
        for index in range(count):
            run(index)
    else:
        threads = [
            threading.Thread(target=run, args=(index,), daemon=True)
            for index in range(count)
        ]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
    elapsed = time.perf_counter() - started
    return results, elapsed


def one_bridge_job(base_url: str, model: str, timeout: float = 30.0) -> dict:
    """Send one bridge-contract job directly to a worker (bypasses the Gateway).

    Used only to exercise the stub's bounded backlog; the Gateway has no job
    queue (documented), so a Gateway-path probe cannot build pending jobs.
    """
    payload = {
        "schema": "mohawk.inference_job",
        "job_id": f"bench-{os.getpid()}-{int(time.time() * 1000)}",
        "plan_id": "bench",
        "model_digest": model,
        "created_at": "2026-12-29T00:00:00Z",
        "messages": [{"role": "user", "content": "bench"}],
        "max_tokens": 16,
        "stream": False,
        "timeout_ms": int(timeout * 1000),
        "priority": 0,
    }
    started = time.perf_counter()
    status, body, _ = http_json(
        "POST", base_url + "/v1/inference", payload, timeout=timeout
    )
    elapsed_ms = (time.perf_counter() - started) * 1000.0
    ok = status == 200 and isinstance(body, dict) and "choices" in body
    return {
        "status": status,
        "ok": ok,
        "latency_ms": round(elapsed_ms, 3),
        "error": None if ok else str(body)[:300],
    }


def backlog_probe_pooled(
    port: int,
    model: str,
    count: int,
    client_threads: int,
    timeout: float = 30.0,
) -> tuple[list[dict], float]:
    """Flood a worker with a simultaneous burst using pooled connections.

    Thread-per-request is dominated by TCP setup, which keeps the stub queue
    empty; a pool of persistent connections firing back-to-back builds a real
    backlog. Each client owns one HTTP/1.1 connection, established before a
    common barrier, then sends its share of ``count`` jobs back-to-back.
    """
    client_threads = max(1, min(client_threads, count))
    base, extra = divmod(count, client_threads)
    shares = [base + (1 if index < extra else 0) for index in range(client_threads)]
    results: list[dict] = []
    lock = threading.Lock()
    barrier = threading.Barrier(client_threads)

    def record(local: list[dict], status: int, ok: bool, latency_ms: float, error: str | None) -> None:
        local.append(
            {
                "status": status,
                "ok": ok,
                "latency_ms": round(latency_ms, 3),
                "error": error[:300] if error else None,
            }
        )

    def run(thread_index: int) -> None:
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=timeout)
        local: list[dict] = []
        connect_error: str | None = None
        try:
            # Establish before the barrier so the burst is simultaneous; a
            # connect failure must not break the barrier for other clients.
            conn.connect()
        except OSError as exc:
            connect_error = str(exc)
        barrier.wait(timeout=30.0)
        if connect_error is not None:
            record(local, 0, False, 0.0, f"connect failed: {connect_error}")
        else:
            for job_index in range(shares[thread_index]):
                payload = {
                    "schema": "mohawk.inference_job",
                    "job_id": f"bench-{thread_index}-{job_index}",
                    "plan_id": "bench-backlog",
                    "model_digest": model,
                    "created_at": "2026-12-29T00:00:00Z",
                    "messages": [{"role": "user", "content": "bench"}],
                    "max_tokens": 16,
                    "stream": False,
                    "timeout_ms": int(timeout * 1000),
                    "priority": 0,
                }
                body = json.dumps(payload).encode()
                started = time.perf_counter()
                status = 0
                ok = False
                error: str | None = None
                try:
                    conn.request(
                        "POST",
                        "/v1/inference",
                        body=body,
                        headers={"Content-Type": "application/json"},
                    )
                    response = conn.getresponse()
                    raw = response.read()
                    status = response.status
                    ok = status == 200
                    if not ok:
                        try:
                            parsed = json.loads(raw or b"null")
                        except json.JSONDecodeError:
                            parsed = raw[:300].decode("utf-8", "replace")
                        error = str(parsed)
                except (OSError, http.client.HTTPException) as exc:
                    error = str(exc)
                    try:
                        conn.close()
                    except OSError:
                        pass
                    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=timeout)
                record(local, status, ok, (time.perf_counter() - started) * 1000.0, error)
        try:
            conn.close()
        except OSError:
            pass
        with lock:
            results.extend(local)

    started = time.perf_counter()
    threads = [
        threading.Thread(target=run, args=(index,), daemon=True)
        for index in range(client_threads)
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    return results, time.perf_counter() - started


class StubWorker:
    """Deterministic bridge worker with an explicit bounded job queue.

    The listen backlog and queue capacity are configurable; the harness rejects
    jobs with HTTP 503 only when the queue is full, so the backlog probe can
    prove that >=128 pending jobs are absorbed rather than dropped.
    """

    def __init__(
        self,
        port: int,
        backlog: int = 256,
        queue_capacity: int = 256,
        worker_threads: int = 32,
        delay_ms: float = 20.0,
    ) -> None:
        self.port = port
        self.backlog = backlog
        self.queue_capacity = queue_capacity
        self.worker_threads = worker_threads
        self.delay_ms = delay_ms
        self.queue: queue.Queue = queue.Queue(maxsize=queue_capacity)
        self.lock = threading.Lock()
        self.peak_queue_depth = 0
        self.rejected = 0
        self.served = 0
        self.peak_handlers = 0
        self.active_handlers = 0
        self.stop_event = threading.Event()
        self.server: ThreadingHTTPServer | None = None
        self.threads: list[threading.Thread] = []

    def _response(self, job: dict) -> dict:
        words = CONTENT.split()
        return {
            "id": "bench-edge-completion",
            "object": "chat.completion",
            "created": int(time.time()),
            "model": job.get("model_digest", MODEL_ID),
            "choices": [
                {
                    "index": 0,
                    "message": {"role": "assistant", "content": CONTENT},
                    "finish_reason": "stop",
                }
            ],
            "usage": {
                "prompt_tokens": 3,
                "completion_tokens": len(words),
                "total_tokens": 3 + len(words),
            },
        }

    def _stream(self, job: dict, wfile) -> None:
        words = CONTENT.split()
        wfile.write(b"retry: 000\n\n")
        wfile.flush()
        for index, word in enumerate(words):
            chunk = {
                "id": "bench-edge-stream",
                "object": "chat.completion.chunk",
                "created": int(time.time()),
                "model": job.get("model_digest", MODEL_ID),
                "choices": [
                    {"index": 0, "delta": {"content": word + " "}, "finish_reason": None}
                ],
            }
            wfile.write(("data: " + json.dumps(chunk) + "\n\n").encode())
            wfile.flush()
            time.sleep(self.delay_ms / 1000.0)
        wfile.write(b"data: [DONE]\n\n")
        wfile.flush()

    def _handle(self, job: dict, wfile, stream: bool) -> None:
        if stream:
            try:
                self._stream(job, wfile)
            except (BrokenPipeError, ConnectionResetError):
                pass
            return
        item: dict = {"job": job, "event": threading.Event(), "box": {}}
        try:
            self.queue.put_nowait(item)
        except queue.Full:
            with self.lock:
                self.rejected += 1
            return False
        with self.lock:
            self.peak_queue_depth = max(self.peak_queue_depth, self.queue.qsize())
        if not item["event"].wait(timeout=30.0):
            with self.lock:
                self.rejected += 1
            return False
        return True

    def make_handler(self):
        worker = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, fmt, *args):  # keep bench output clean
                pass

            def _send(self, status: int, payload: object, extra: dict[str, str] | None = None) -> None:
                body = json.dumps(payload).encode()
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                for key, value in (extra or {}).items():
                    self.send_header(key, value)
                self.end_headers()
                self.wfile.write(body)

            def handle_one_request(self):
                # The Gateway may close an idle keep-alive socket while this
                # handler is blocked reading the next request line; silence that
                # benign reset instead of dumping a traceback per connection.
                try:
                    super().handle_one_request()
                except (ConnectionResetError, BrokenPipeError, TimeoutError):
                    self.close_connection = True

            def do_GET(self):  # noqa: N802
                if self.path == "/health":
                    self._send(200, {"status": "ok"})
                elif self.path == "/__bench/stats":
                    self._send(200, worker.stats())
                else:
                    self._send(404, {"error": "not_found"})

            def do_POST(self):  # noqa: N802
                if self.path != "/v1/inference":
                    self._send(404, {"error": "not_found"})
                    return
                length = int(self.headers.get("Content-Length", "0"))
                raw = self.rfile.read(length) if length else b"{}"
                try:
                    job = json.loads(raw or b"{}")
                except json.JSONDecodeError:
                    self._send(400, {"error": "invalid_json"})
                    return
                with worker.lock:
                    worker.active_handlers += 1
                    worker.peak_handlers = max(worker.peak_handlers, worker.active_handlers)
                try:
                    if job.get("stream"):
                        self.send_response(200)
                        self.send_header("Content-Type", "text/event-stream")
                        self.send_header("Cache-Control", "no-cache")
                        self.send_header("Content-Length", "0")
                        self.end_headers()
                        worker._stream(job, self.wfile)
                    else:
                        if not worker._handle(job, self.wfile, False):
                            self._send(
                                503,
                                {"error": {"message": "stub backlog full", "type": "overload"}},
                                {"Retry-After": "1"},
                            )
                        else:
                            self._send(200, worker._response(job))
                finally:
                    with worker.lock:
                        worker.active_handlers -= 1

        return Handler

    def start(self) -> None:
        class Server(ThreadingHTTPServer):
            daemon_threads = True
            allow_reuse_address = True
            request_queue_size = self.backlog

        self.server = Server(("127.0.0.1", self.port), self.make_handler())
        for _ in range(self.worker_threads):
            thread = threading.Thread(target=self._worker_loop, daemon=True)
            thread.start()
            self.threads.append(thread)
        self.threading_thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.threading_thread.start()

    def _worker_loop(self) -> None:
        while not self.stop_event.is_set():
            try:
                item = self.queue.get(timeout=0.5)
            except queue.Empty:
                continue
            try:
                if self.delay_ms:
                    time.sleep(self.delay_ms / 1000.0)
                item["box"]["response"] = self._response(item["job"])
            except Exception as exc:  # noqa: BLE001 - surface as a worker error
                item["box"]["error"] = str(exc)
            finally:
                item["event"].set()
                self.served += 1
                self.queue.task_done()

    def stats(self) -> dict:
        with self.lock:
            return {
                "backlog": self.backlog,
                "queue_capacity": self.queue_capacity,
                "worker_threads": self.worker_threads,
                "delay_ms": self.delay_ms,
                "served": self.served,
                "rejected": self.rejected,
                "peak_queue_depth": self.peak_queue_depth,
                "peak_handlers": self.peak_handlers,
                "active_handlers": self.active_handlers,
                "queue_depth_now": self.queue.qsize(),
            }

    def stop(self) -> None:
        self.stop_event.set()
        if self.server is not None:
            self.server.shutdown()
            self.server.server_close()


class Stack:
    def __init__(self, run_dir: Path, stub_delay_ms: float, backlog: int, queue_capacity: int,
                 worker_threads: int, probe_delay_ms: float = 200.0) -> None:
        self.run_dir = run_dir
        self.stub_delay_ms = stub_delay_ms
        self.backlog = backlog
        self.queue_capacity = queue_capacity
        self.worker_threads = worker_threads
        self.probe_delay_ms = probe_delay_ms
        self.cp_port = free_port()
        self.worker_port = free_port()
        self.probe_port = free_port()
        self.gw_port = free_port()
        self.api_key = secrets.token_urlsafe(24)
        self.admin_key = secrets.token_urlsafe(24)
        self.processes: list[subprocess.Popen] = []
        self.stub: StubWorker | None = None
        self.logs: dict[str, Path] = {}

    def _build(self) -> None:
        tmp = ROOT / "control-plane" / "tmp"
        tmp.mkdir(parents=True, exist_ok=True)
        for name, target in (("mohawk-control-plane", "."), ("mohawk-gateway", "./cmd/gateway")):
            binary = tmp / name
            if binary.exists():
                binary.unlink()
            proc = subprocess.run(
                ["go", "build", "-o", str(binary), target],
                cwd=ROOT / "control-plane",
                capture_output=True,
                text=True,
            )
            if proc.returncode != 0:
                raise RuntimeError(f"go build {target} failed:\n{proc.stderr}")

    def prepare(self, build: bool = True) -> None:
        if build:
            self._build()
        else:
            for name in ("mohawk-control-plane", "mohawk-gateway"):
                if not (ROOT / "control-plane" / "tmp" / name).exists():
                    raise RuntimeError(f"{name} missing; re-run with a build or omit --no-build")

    def _popen(self, name: str, argv: list[str], env: dict[str, str]) -> subprocess.Popen:
        log_path = self.run_dir / f"{name}.log"
        self.logs[name] = log_path
        handle = log_path.open("wb")
        proc = subprocess.Popen(argv, env={**os.environ, **env}, stdout=handle, stderr=subprocess.STDOUT)
        # Keep the handle referenced by the process; the parent stays alive while
        # the stack runs, and the file is closed on stop via the log paths.
        proc._mf_log_handle = handle  # type: ignore[attr-defined]
        self.processes.append(proc)
        return proc

    def _wait(self, url: str, name: str, timeout_s: float = 20.0) -> None:
        deadline = time.monotonic() + timeout_s
        last = ""
        while time.monotonic() < deadline:
            status, body, _ = http_json("GET", url, timeout=2.0)
            if status == 200:
                return
            last = f"{status} {body}"
            if any(proc.poll() is not None for proc in self.processes):
                raise RuntimeError(f"{name} exited early; log: {self.logs.get(name)}")
            time.sleep(0.1)
        raise RuntimeError(f"timed out waiting for {url} ({last}); log: {self.logs.get(name)}")

    def start(self, build: bool = True) -> None:
        self.run_dir.mkdir(parents=True, exist_ok=True)
        self.prepare(build=build)

        self._popen(
            "control-plane",
            [str(ROOT / "control-plane" / "tmp" / "mohawk-control-plane")],
            {"CONTROL_PLANE_ADDR": f"127.0.0.1:{self.cp_port}"},
        )
        self._wait(f"http://127.0.0.1:{self.cp_port}/health", "control plane")

        self.stub = StubWorker(
            self.worker_port,
            backlog=self.backlog,
            queue_capacity=self.queue_capacity,
            worker_threads=self.worker_threads,
            delay_ms=self.stub_delay_ms,
        )
        self.stub.start()
        self._wait(f"http://127.0.0.1:{self.worker_port}/health", "stub worker")

        # Separate stub for the backlog probe: a longer per-job delay makes the
        # queue fill deterministically, while the matrix above stays at 20 ms.
        self.probe_stub = StubWorker(
            self.probe_port,
            backlog=self.backlog,
            queue_capacity=self.queue_capacity,
            worker_threads=self.worker_threads,
            delay_ms=self.probe_delay_ms,
        )
        self.probe_stub.start()
        self._wait(f"http://127.0.0.1:{self.probe_port}/health", "probe stub")

        nodes = [
            {
                "schema": "mohawk.node_manifest",
                "node_id": "w1",
                "created_at": "2026-12-29T00:00:00Z",
                "url": f"http://127.0.0.1:{self.worker_port}",
                "capabilities": {
                    "os": "linux",
                    "arch": "amd64",
                    "cpu_cores": 4,
                    "ram_bytes": 8_000_000_000,
                    "transports": ["ggml-rpc"],
                    "max_model_bytes": 100_001,
                    "max_layers": 16,
                },
            }
        ]
        models = [
            {
                "model_id": MODEL_ID,
                "model_digest": "sha256:bench-edge-stub",
                "total_layers": 8,
                "weight_bytes": 100_000,
            }
        ]
        (self.run_dir / "nodes.json").write_text(json.dumps(nodes, indent=2))
        (self.run_dir / "models.json").write_text(json.dumps(models, indent=2))

        self._popen(
            "gateway",
            [str(ROOT / "control-plane" / "tmp" / "mohawk-gateway")],
            {
                "GATEWAY_ADDR": f"127.0.0.1:{self.gw_port}",
                "GATEWAY_API_KEYS": self.api_key,
                "GATEWAY_ADMIN_KEY": self.admin_key,
                "GATEWAY_NODES_FILE": str(self.run_dir / "nodes.json"),
                "GATEWAY_MODELS_FILE": str(self.run_dir / "models.json"),
                "GATEWAY_AUDIT_LOG": str(self.run_dir / "audit.jsonl"),
                "GATEWAY_CONTROL_PLANE_URL": f"http://127.0.0.1:{self.cp_port}",
                "GATEWAY_HEALTH_INTERVAL_MS": "500",
                "GATEWAY_REQUEST_TIMEOUT_MS": "30000",
            },
        )
        self._wait(f"http://127.0.0.1:{self.gw_port}/ready", "gateway")

    @property
    def gateway_url(self) -> str:
        return f"http://127.0.0.1:{self.gw_port}"

    def stop(self) -> None:
        for proc in reversed(self.processes):
            if proc.poll() is None:
                proc.terminate()
        for proc in self.processes:
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                proc.kill()
            handle = getattr(proc, "_mf_log_handle", None)
            if handle is not None:
                try:
                    handle.close()
                except OSError:
                    pass
        if self.stub is not None:
            self.stub.stop()
        if self.probe_stub is not None:
            self.probe_stub.stop()


def parse_args(argv: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--requests", type=int, default=100, help="sequential requests (default 100)")
    parser.add_argument("--burst", type=int, default=64, help="requests per concurrency level (default 64)")
    parser.add_argument(
        "--concurrency-levels",
        type=int,
        nargs="+",
        default=[1, 8, 32],
        help="concurrency levels for the burst matrix (default 1 8 32)",
    )
    parser.add_argument("--warmup", type=int, default=5, help="warm-up requests per phase, discarded")
    parser.add_argument("--max-tokens", type=int, default=16, help="max_tokens per request (stub ignores it)")
    parser.add_argument("--stub-backlog", type=int, default=1024, help="stub listen backlog (must be >= 128)")
    parser.add_argument("--stub-queue", type=int, default=1024, help="stub bounded job queue capacity")
    parser.add_argument("--stub-threads", type=int, default=32, help="stub worker threads")
    parser.add_argument("--stub-delay-ms", type=float, default=20.0, help="stub per-job processing delay")
    parser.add_argument("--backlog-probe", type=int, default=1024, help="jobs in the backlog probe")
    parser.add_argument("--backlog-clients", type=int, default=256, help="persistent client connections in the backlog probe")
    parser.add_argument("--probe-delay-ms", type=float, default=200.0, help="per-job delay on the backlog-probe stub")
    parser.add_argument("--out", type=Path, default=DEFAULT_OUT, help="JSON output path")
    parser.add_argument("--no-build", action="store_true", help="reuse existing control-plane/tmp binaries")
    return parser.parse_args(argv)


def main(argv: list[str]) -> int:
    args = parse_args(argv)
    if args.stub_backlog < BACKLOG_MIN:
        print(
            f"ERROR: --stub-backlog must be >= {BACKLOG_MIN} (got {args.stub_backlog}); "
            "the task requires a stub backlog of at least 128",
            file=sys.stderr,
        )
        return 2
    if args.requests < 1 or args.burst < 1:
        print("ERROR: --requests and --burst must be >= 1", file=sys.stderr)
        return 2

    args.out.parent.mkdir(parents=True, exist_ok=True)
    perf_start = time.perf_counter()
    run_dir = ROOT / "build" / "bench" / "runs" / time.strftime("edge-%Y%m%dT%H%M%SZ")
    stack = Stack(
        run_dir,
        args.stub_delay_ms,
        args.stub_backlog,
        args.stub_queue,
        args.stub_threads,
        args.probe_delay_ms,
    )
    result: dict = {
        "schema": "mohawk.bench.edge.v1",
        "claim_level": "microbenchmark",
        "microbenchmark": True,
        "not_product_benchmark": True,
        "status": "ERROR",
        "started_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "non_claims": [
            "not inference throughput: the stub returns a fixed string and generates no tokens",
            "not a product benchmark or SLO; single host, single stub config, no hardware scaling",
            "stub processing delay and queue depth are part of the measured path; see stub block",
            "numbers are not comparable across models, hardware, loads, stub configs, or versions",
        ],
    }

    try:
        stack.start(build=not args.no_build)
        base = stack.gateway_url
        version_status, version, _ = http_json("GET", base + "/version", timeout=5.0)
        if version_status != 200:
            raise RuntimeError(f"Gateway /version returned {version_status}: {version}")
        model_status, models, _ = http_json(
            "GET", base + "/v1/models", headers={"X-API-Key": stack.api_key}, timeout=5.0
        )
        served = []
        if isinstance(models, dict):
            served = [m.get("id") or m.get("model") for m in models.get("data", [])]
        if MODEL_ID not in served:
            raise RuntimeError(f"model {MODEL_ID!r} not served by Gateway; got {served}")

        # Warm-up, then the sequential phase.
        for _ in range(args.warmup):
            one_request(base, stack.api_key, MODEL_ID, args.max_tokens)
        seq_started = time.perf_counter()
        seq_results = [one_request(base, stack.api_key, MODEL_ID, args.max_tokens) for _ in range(args.requests)]
        seq_elapsed = time.perf_counter() - seq_started
        seq = summarize(seq_results, seq_elapsed, args.requests)
        seq["samples_ms"] = [r["latency_ms"] for r in seq_results]

        concurrency: dict[str, dict] = {}
        for level in args.concurrency_levels:
            for _ in range(args.warmup):
                one_request(base, stack.api_key, MODEL_ID, args.max_tokens)
            results, elapsed = burst(
                base, stack.api_key, MODEL_ID, args.burst, level
            )
            entry = summarize(results, elapsed, args.burst)
            entry["samples_ms"] = [r["latency_ms"] for r in results]
            concurrency[str(level)] = entry

        # Backlog probe: the Gateway has no job queue, so a separate stub with a
        # longer per-job delay absorbs a direct bridge-contract burst; the stub
        # must hold >=128 pending jobs and reject 0.
        for _ in range(args.warmup):
            one_bridge_job(f"http://127.0.0.1:{stack.worker_port}", MODEL_ID)
        probe_started = time.perf_counter()
        probe_results, _ = backlog_probe_pooled(
            stack.probe_port,
            MODEL_ID,
            args.backlog_probe,
            args.backlog_clients,
        )
        probe_elapsed = time.perf_counter() - probe_started
        probe = summarize(probe_results, probe_elapsed, args.backlog_probe)
        stub_stats = stack.stub.stats() if stack.stub else {}
        probe_stats = stack.probe_stub.stats() if stack.probe_stub else {}
        backlog_ok = (
            int(probe_stats.get("backlog", 0)) >= BACKLOG_MIN
            and int(probe_stats.get("queue_capacity", 0)) >= BACKLOG_MIN
            and int(probe_stats.get("rejected", 0)) == 0
            and int(probe_stats.get("peak_queue_depth", 0)) >= BACKLOG_MIN
        )
        result["status"] = "COMPLETED" if probe["errors"] == 0 else "DEGRADED"
        matrix_errors = seq["errors"] + sum(entry["errors"] for entry in concurrency.values())
        if matrix_errors:
            result["status"] = "DEGRADED"
            result["error"] = f"{matrix_errors} matrix request(s) failed; see per-phase samples"
        result["stack"] = {
            "gateway_url": base,
            "control_plane_url": f"http://127.0.0.1:{stack.cp_port}",
            "worker_url": f"http://127.0.0.1:{stack.worker_port}",
            "probe_worker_url": f"http://127.0.0.1:{stack.probe_port}",
            "model": MODEL_ID,
            "worker_type": "deterministic stub (no real inference)",
            "gateway_version": (version or {}).get("version") if isinstance(version, dict) else None,
            "version_file": (ROOT / "VERSION").read_text().strip(),
            "run_dir": str(run_dir),
        }
        result["stub"] = {
            **stub_stats,
            "backlog_requirement": BACKLOG_MIN,
            "backlog_ok": backlog_ok,
            "backlog_probe_path": "stub-direct (/v1/inference, bypasses the Gateway)",
            "backlog_clients": args.backlog_clients,
            "backlog_probe_stub": probe_stats,
            "backlog_probe": probe,
            "backlog_probe_concurrency": args.backlog_probe,
        }
        result["matrix"] = {
            "sequential": seq,
            "concurrency": concurrency,
            "request": {
                "model": MODEL_ID,
                "max_tokens": args.max_tokens,
                "messages": [{"role": "user", "content": "bench"}],
                "stream": False,
            },
        }
        result["environment"] = {
            "host": platform.node(),
            "platform": platform.platform(),
            "python": sys.version.split()[0],
            "cpu_count": os.cpu_count(),
            "gateway_version": (version or {}).get("version") if isinstance(version, dict) else None,
            "version_file": (ROOT / "VERSION").read_text().strip(),
            "repo_head": subprocess.run(
                ["git", "rev-parse", "--short", "HEAD"],
                cwd=ROOT,
                capture_output=True,
                text=True,
            ).stdout.strip(),
        }
        result["notes"] = (
            "Stub returns a fixed string; no model inference and no token generation. "
            "The 20 ms default stub delay is included in every matrix latency. The "
            "backlog probe uses a separate stub with a 200 ms per-job delay: "
            "1024 jobs to a 1024-deep queue with 32 worker threads over 256 "
            "pooled connections; peak_queue_depth/rejected come from that stub "
            "itself. This is a microbenchmark of the CP+Gateway+stub path, not "
            "a product benchmark."
        )
        if not backlog_ok:
            result["status"] = "DEGRADED"
            result["error"] = (
                "stub backlog requirement not satisfied: "
                f"backlog={stub_stats.get('backlog')} queue_capacity={stub_stats.get('queue_capacity')} "
                f"peak_queue_depth={stub_stats.get('peak_queue_depth')} rejected={stub_stats.get('rejected')}"
            )
    except Exception as exc:  # noqa: BLE001 - report setup failures as JSON/exit 2
        result["status"] = "ERROR"
        result["error"] = f"{type(exc).__name__}: {exc}"
        print(f"ERROR: {result['error']}", file=sys.stderr)
        print(traceback.format_exc(), file=sys.stderr)
        code = 2
    else:
        code = 0 if result["status"] == "COMPLETED" else 1

    result["finished_at"] = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    result["duration_s"] = round(time.perf_counter() - perf_start, 3)
    args.out.write_text(json.dumps(result, indent=2) + "\n")
    print(json.dumps({
        "status": result["status"],
        "sequential_p50_ms": result.get("matrix", {}).get("sequential", {}).get("latency_ms", {}).get("p50"),
        "backlog_ok": result.get("stub", {}).get("backlog_ok"),
        "peak_queue_depth": result.get("stub", {}).get("backlog_probe_stub", {}).get("peak_queue_depth"),
        "rejected": result.get("stub", {}).get("backlog_probe_stub", {}).get("rejected"),
        "out": str(args.out),
    }, indent=2))
    if result["status"] != "COMPLETED":
        print(f"ERROR: benchmark {result['status']}: {result.get('error', 'see JSON')}", file=sys.stderr)
    stack.stop()
    # Logs and run artifacts are kept under build/bench/runs for evidence
    # (build/ is gitignored); delete them manually if they are no longer needed.
    return code


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))