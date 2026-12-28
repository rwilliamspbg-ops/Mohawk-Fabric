#!/usr/bin/env python3
"""Loopback failover supervisor and gateway for the two-worker split test.

Harness boundary, not a production control plane.

This process owns two ggml-rpc-server workers and one llama-server coordinator
on loopback. It proxies OpenAI-compatible chat completions, /v1/models and
/health to the coordinator and watches the worker/coordinator processes. If an
RPC worker dies mid-request, or the coordinator aborts the way this llama.cpp
build does (SIGABRT after "Remote RPC server crashed"), the supervisor returns
a clear JSON 503 for the in-flight request, replaces the failed worker,
restarts the coordinator with the full worker list, and serves new requests once
the replacement is ready.

llama.cpp in this build has no hot-reload for --rpc and aborts the coordinator
when an RPC backend dies mid-request, so replacement means a new coordinator
process with the same model and the same (or replacement) worker ports. The
in-flight request is never silently retried: the client gets a 503 and should
retry. A later request succeeds once the stack is healthy.

Loopback only. No LAN, GPU, latency, throughput, or production failover claim.
"""

from __future__ import annotations

import argparse
import json
import os
import signal
import socket
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib import request
from urllib.parse import urlsplit


def free_port() -> int:
    sock = socket.socket()
    try:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])
    finally:
        sock.close()


def wait_port(port: int, timeout: float) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            with socket.create_connection(("127.0.0.1", port), timeout=0.2):
                return True
        except OSError:
            time.sleep(0.05)
    return False


def http_get_json(url: str, timeout: float):
    req = request.Request(url, method="GET")
    with request.urlopen(req, timeout=timeout) as resp:
        return resp.status, json.loads(resp.read() or b"{}")


def http_post_bytes(url: str, payload: bytes, timeout: float):
    req = request.Request(
        url,
        data=payload,
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    with request.urlopen(req, timeout=timeout) as resp:
        return resp.status, resp.read()


class Supervisor:
    def __init__(self, args: argparse.Namespace) -> None:
        self.args = args
        self.log_dir = Path(args.log_dir)
        self.log_dir.mkdir(parents=True, exist_ok=True)
        self.log_path = self.log_dir / "supervisor.log"
        self.log_file = open(self.log_path, "ab", buffering=0)
        self.status_path = Path(args.status_file)

        self.gateway_port = args.gateway_port or free_port()
        self.coord_port = args.coordinator_port or free_port()
        self.worker_ports = [free_port() for _ in range(args.workers)]

        self.workers: list[dict] = []
        self.coord: dict | None = None
        self.state = "starting"
        self.failure_reason = ""
        self.recoveries = 0
        self.started_at = time.time()
        self.retry_at = 0.0
        self.recover_lock = threading.Lock()
        self._lock = threading.RLock()
        self.stopping = False
        self.serving = False
        self.shutdown_lock = threading.Lock()
        self.monitor: threading.Thread | None = None
        self.server: ThreadingHTTPServer | None = None

    # ---------------------------------------------------------------- logging

    def log(self, message: str) -> None:
        line = f"{time.strftime('%H:%M:%S')} [{self.state}] {message}"
        print(line, flush=True)
        self.log_file.write((line + "\n").encode())

    # ---------------------------------------------------------------- processes

    def _spawn_worker(self, index: int, port: int) -> dict:
        log_path = self.log_dir / f"rpc-{index}.log"
        log_file = open(log_path, "ab", buffering=0)
        proc = subprocess.Popen(
            [str(self.args.rpc_server), "-H", "127.0.0.1", "-p", str(port)],
            stdout=log_file,
            stderr=subprocess.STDOUT,
        )
        deadline = time.monotonic() + 3.0
        while time.monotonic() < deadline:
            if proc.poll() is not None:
                log_file.close()
                raise RuntimeError(
                    f"RPC worker {index} exited during startup on port {port} "
                    f"(code {proc.returncode})"
                )
            if wait_port(port, 0.2):
                return {"index": index, "port": port, "proc": proc, "log": log_file, "path": log_path}
            time.sleep(0.05)
        proc.terminate()
        try:
            proc.wait(timeout=2.0)
        except subprocess.TimeoutExpired:
            proc.kill()
        log_file.close()
        raise RuntimeError(f"RPC worker {index} did not listen on port {port} within 3s")

    def _spawn_coordinator(self, port: int) -> dict:
        rpc_list = ",".join(f"127.0.0.1:{w['port']}" for w in self.workers)
        log_path = self.log_dir / f"coord-{int(time.time() * 1000)}.log"
        log_file = open(log_path, "ab", buffering=0)
        cmd = [
            str(self.args.llama_server),
            "-m",
            str(self.args.model),
            "--rpc",
            rpc_list,
            "--tensor-split",
            self.args.tensor_split,
            "--host",
            "127.0.0.1",
            "--port",
            str(port),
            "--ctx-size",
            str(self.args.ctx_size),
        ]
        proc = subprocess.Popen(cmd, stdout=log_file, stderr=subprocess.STDOUT)
        return {"proc": proc, "port": port, "log": log_file, "path": log_path, "cmd": cmd}

    def _wait_ready(self, timeout: float) -> bool:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if self.coord is None or self.coord["proc"].poll() is not None:
                return False
            try:
                status, body = http_get_json(
                    f"http://127.0.0.1:{self.coord['port']}/v1/models", timeout=1.0
                )
                if status == 200 and (body.get("data") or []):
                    return True
            except Exception:  # noqa: BLE001 - retry until the coordinator is ready
                pass
            time.sleep(0.1)
        return False

    def _start_coordinator(self, port: int, timeout: float) -> bool:
        self.coord = self._spawn_coordinator(port)
        worker_list = ", ".join(str(w["port"]) for w in self.workers)
        self.log(f"started coordinator on 127.0.0.1:{port} pid {self.coord['proc'].pid} with workers: {worker_list}")
        if self._wait_ready(timeout):
            return True
        self.log("coordinator did not become ready; stopping it")
        self._stop_coordinator()
        return False

    def _stop_coordinator(self, timeout: float = 3.0) -> None:
        if self.coord is None:
            return
        proc = self.coord["proc"]
        if proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=timeout)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait(timeout=3.0)
        self.coord["log"].close()

    def _replace_dead_workers(self) -> None:
        kept: list[dict] = []
        for worker in self.workers:
            proc = worker["proc"]
            if proc is not None and proc.poll() is None:
                kept.append(worker)
                continue
            code = proc.returncode if proc is not None else None
            self.log(
                f"RPC worker {worker['index']} is not running (exit {code}); "
                f"restarting on port {worker['port']}"
            )
            try:
                replacement = self._spawn_worker(worker["index"], worker["port"])
            except RuntimeError as exc:
                new_port = free_port()
                self.log(f"{exc}; moving worker {worker['index']} to port {new_port}")
                replacement = self._spawn_worker(worker["index"], new_port)
                worker["port"] = new_port
            kept.append(replacement)
        self.workers = kept

    # ---------------------------------------------------------------- state

    def _snapshot(self) -> dict:
        with self._lock:
            return {
                "state": self.state,
                "gateway": f"http://127.0.0.1:{self.gateway_port}",
                "coordinator": {
                    "pid": self.coord["proc"].pid if self.coord else None,
                    "port": self.coord["port"] if self.coord else None,
                },
                "workers": [
                    {"index": w["index"], "port": w["port"], "pid": w["proc"].pid if w["proc"] else None}
                    for w in self.workers
                ],
                "recoveries": self.recoveries,
                "failure_reason": self.failure_reason,
                "updated_at": time.time(),
            }

    def _write_status(self) -> None:
        payload = self._snapshot()
        tmp = self.status_path.with_suffix(".tmp")
        tmp.write_text(json.dumps(payload, indent=2) + "\n")
        os.replace(tmp, self.status_path)

    def request_failure(self, reason: str) -> None:
        """Mark unhealthy and start recovery; safe to call from handler and monitor."""
        with self._lock:
            if self.state == "healthy":
                self.state = "recovering"
                self.failure_reason = reason
                self.recover_started = time.monotonic()
                self.log(f"FAILURE DETECTED: {reason}")
            elif self.state == "recovering":
                return
            else:
                return
        self._recover(reason)

    def _recover(self, reason: str) -> None:
        with self.recover_lock:
            if self.state != "recovering":
                return
            started = time.monotonic()
            self.log(f"RECOVERY START: {reason}")
            self._stop_coordinator(timeout=1.0)
            self._replace_dead_workers()
            port = self.coord["port"] if self.coord else self.coord_port
            ok = self._start_coordinator(port, self.args.restart_timeout)
            if not ok and port == self.coord_port:
                self.coord_port = free_port()
                self.log(f"retrying coordinator on a fresh port {self.coord_port}")
                ok = self._start_coordinator(self.coord_port, self.args.restart_timeout)
            if ok:
                with self._lock:
                    self.state = "healthy"
                    self.failure_reason = ""
                    self.recoveries += 1
                self.log(
                    f"RECOVERED in {time.monotonic() - started:.2f}s "
                    f"(coordinator pid {self.coord['proc'].pid})"
                )
                self._write_status()
            else:
                with self._lock:
                    self.state = "failed"
                    self.failure_reason = f"recovery failed: coordinator did not become ready ({reason})"
                self.log("RECOVERY FAILED")
                self._write_status()

    # ---------------------------------------------------------------- monitor

    def _dead_components(self) -> list[str]:
        dead: list[str] = []
        for worker in self.workers:
            proc = worker["proc"]
            if proc is not None and proc.poll() is not None:
                dead.append(f"RPC worker {worker['index']} (pid {proc.pid}) exited with {proc.returncode}")
        if self.coord is not None and self.coord["proc"].poll() is not None:
            dead.append(
                f"coordinator (pid {self.coord['proc'].pid}) exited with {self.coord['proc'].returncode}"
            )
        return dead

    def _monitor(self) -> None:
        while not self.stopping:
            time.sleep(0.15)
            dead = self._dead_components()
            if dead:
                with self._lock:
                    if self.state == "healthy":
                        self.state = "recovering"
                        self.failure_reason = "; ".join(dead)
                        self.recover_started = time.monotonic()
                        self.log(f"FAILURE DETECTED: {'; '.join(dead)}")
                    elif self.state == "failed" and time.monotonic() >= self.retry_at:
                        self.state = "recovering"
                        self.failure_reason = "; ".join(dead) + " (recovery retry)"
                        self.recover_started = time.monotonic()
                if self.state == "recovering":
                    self._recover("; ".join(dead))
            else:
                with self._lock:
                    if self.state == "failed" and time.monotonic() >= self.retry_at:
                        self.state = "recovering"
                        self.failure_reason = "periodic recovery retry"
                        self.recover_started = time.monotonic()
                if self.state == "recovering":
                    self._recover("periodic recovery retry")

    # ---------------------------------------------------------------- proxy

    def _unhealthy(self, code: str, message: str) -> tuple[int, bytes, dict]:
        body = json.dumps(
            {
                "error": {
                    "message": message,
                    "type": "server_error",
                    "code": code,
                },
                "retry_after": 2,
            }
        ).encode()
        return 503, body, {"Retry-After": "2"}

    def handle_health(self) -> tuple[int, bytes, dict]:
        if self.state != "healthy":
            return self._unhealthy(
                "rpc_failover_in_progress",
                "The supervisor is recovering an RPC worker/coordinator failure. Retry after recovery.",
            )
        try:
            status, body = http_get_json(
                f"http://127.0.0.1:{self.coord['port']}/health", timeout=3.0
            )
            if status == 200:
                return 200, json.dumps(body).encode(), {}
            self.request_failure(f"coordinator /health returned HTTP {status}")
            return self._unhealthy(
                "rpc_upstream_error",
                f"The coordinator returned HTTP {status} on /health. The supervisor is recovering.",
            )
        except Exception as exc:  # noqa: BLE001 - report the transport outcome
            self.request_failure(f"coordinator /health unreachable: {exc!r}")
            return self._unhealthy(
                "rpc_failover",
                "The coordinator became unreachable. The supervisor is recovering the stack; retry after recovery.",
            )

    def handle_models(self) -> tuple[int, bytes, dict]:
        if self.state != "healthy":
            return self._unhealthy(
                "rpc_failover_in_progress",
                "The supervisor is recovering an RPC worker/coordinator failure. Retry after recovery.",
            )
        try:
            status, body = http_get_json(
                f"http://127.0.0.1:{self.coord['port']}/v1/models", timeout=5.0
            )
            if status == 200:
                return 200, json.dumps(body).encode(), {}
            self.request_failure(f"coordinator /v1/models returned HTTP {status}")
            return self._unhealthy(
                "rpc_upstream_error",
                f"The coordinator returned HTTP {status} on /v1/models. The supervisor is recovering.",
            )
        except Exception as exc:  # noqa: BLE001 - report the transport outcome
            self.request_failure(f"coordinator /v1/models unreachable: {exc!r}")
            return self._unhealthy(
                "rpc_failover",
                "The coordinator became unreachable. The supervisor is recovering the stack; retry after recovery.",
            )

    def handle_completion(self, payload: bytes) -> tuple[int, bytes, dict]:
        try:
            payload_json = json.loads(payload or b"{}")
        except Exception:  # noqa: BLE001 - let the coordinator report malformed JSON
            payload_json = {}
        if payload_json.get("stream"):
            return 501, json.dumps(
                {
                    "error": {
                        "message": "streaming responses are not proxied by the harness gateway",
                        "type": "invalid_request_error",
                        "code": "streaming_not_supported",
                    }
                }
            ).encode(), {}
        if self.state != "healthy":
            return self._unhealthy(
                "rpc_failover_in_progress",
                "The supervisor is recovering an RPC worker/coordinator failure. Retry after recovery.",
            )
        try:
            status, body = http_post_bytes(
                f"http://127.0.0.1:{self.coord['port']}/v1/chat/completions",
                payload,
                self.args.proxy_timeout,
            )
        except Exception as exc:  # noqa: BLE001 - the coordinator died mid-request
            self.request_failure(f"upstream error while proxying chat completion: {exc!r}")
            return self._unhealthy(
                "rpc_failover",
                "RPC worker/coordinator loss: the in-flight request was not completed. "
                "The supervisor is replacing the failed component; retry after recovery.",
            )
        if status >= 500:
            self.request_failure(f"coordinator returned HTTP {status} during a chat completion")
            return self._unhealthy(
                "rpc_upstream_error",
                f"The coordinator returned HTTP {status} during a chat completion. "
                "The supervisor is recovering; retry after recovery.",
            )
        return status, body, {}

    # ---------------------------------------------------------------- lifecycle

    def start(self) -> None:
        for index, port in enumerate(self.worker_ports, 1):
            worker = self._spawn_worker(index, port)
            self.workers.append(worker)
            self.log(f"started RPC worker {index} on 127.0.0.1:{port} pid {worker['proc'].pid}")
        if not self._start_coordinator(self.coord_port, self.args.startup_timeout):
            self.state = "failed"
            self.failure_reason = "initial coordinator startup failed"
            self._write_status()
            raise RuntimeError("initial coordinator startup failed")
        self.state = "healthy"
        self.log(f"coordinator ready on 127.0.0.1:{self.coord['port']} pid {self.coord['proc'].pid}")
        self._write_status()

    def serve_forever(self) -> None:
        self.serving = True
        self.monitor = threading.Thread(target=self._monitor, name="supervisor-monitor", daemon=True)
        self.monitor.start()
        self.server.serve_forever(poll_interval=0.2)
        self.serving = False

    def shutdown(self) -> None:
        with self.shutdown_lock:
            if self.stopping and self.state == "stopped":
                return
            self.stopping = True
            self.log("shutting down; stopping children")
            if self.serving and self.server is not None:
                self.server.shutdown()
            self._stop_coordinator()
            for worker in self.workers:
                proc = worker["proc"]
                if proc is not None and proc.poll() is None:
                    proc.terminate()
                    try:
                        proc.wait(timeout=3.0)
                    except subprocess.TimeoutExpired:
                        proc.kill()
                        proc.wait(timeout=3.0)
                worker["log"].close()
            with self._lock:
                self.state = "stopped"
            self._write_status()
            self.log_file.close()


class GatewayHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    supervisor: Supervisor

    def log_message(self, fmt: str, *args: object) -> None:
        self.supervisor.log(f"http {self.command} {self.path}")

    def _send(self, status: int, body: bytes, headers: dict[str, str] | None = None) -> None:
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Connection", "close")
        for key, value in (headers or {}).items():
            self.send_header(key, value)
        self.end_headers()
        self.wfile.write(body)
        self.close_connection = True

    def do_GET(self) -> None:
        path = urlsplit(self.path).path
        if path == "/health":
            status, body, headers = self.supervisor.handle_health()
            self._send(status, body, headers)
        elif path == "/v1/models":
            status, body, headers = self.supervisor.handle_models()
            self._send(status, body, headers)
        else:
            self._send(404, json.dumps({"error": {"message": "not found", "type": "invalid_request_error", "code": "not_found"}}).encode())

    def do_POST(self) -> None:
        path = urlsplit(self.path).path
        if path not in ("/v1/chat/completions", "/v1/completions"):
            self._send(404, json.dumps({"error": {"message": "not found", "type": "invalid_request_error", "code": "not_found"}}).encode())
            return
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            length = 0
        payload = self.rfile.read(length) if length else b"{}"
        status, body, headers = self.supervisor.handle_completion(payload)
        self._send(status, body, headers)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--model", required=True, help="path to the GGUF")
    parser.add_argument("--llama-server", required=True, help="path to llama-server (coordinator)")
    parser.add_argument("--rpc-server", required=True, help="path to ggml-rpc-server")
    parser.add_argument("--gateway-port", type=int, default=0, help="gateway listen port (0: choose free)")
    parser.add_argument("--coordinator-port", type=int, default=0, help="coordinator port (0: choose free)")
    parser.add_argument("--workers", type=int, default=2, help="RPC worker count (must be 2 for this harness)")
    parser.add_argument("--tensor-split", default="1,1,1", help="tensor split for local + workers")
    parser.add_argument("--ctx-size", type=int, default=128)
    parser.add_argument("--startup-timeout", type=float, default=60.0)
    parser.add_argument("--restart-timeout", type=float, default=30.0)
    parser.add_argument("--proxy-timeout", type=float, default=120.0)
    parser.add_argument("--status-file", default="", help="where to write JSON status (required by the test)")
    parser.add_argument("--log-dir", default="", help="directory for supervisor/child logs")
    return parser


def main() -> int:
    args = build_parser().parse_args()
    if args.workers != 2:
        print("FAIL: this harness supervisor is for the two-worker case", file=sys.stderr)
        return 2
    if not args.status_file:
        print("FAIL: --status-file is required", file=sys.stderr)
        return 2
    if not args.log_dir:
        args.log_dir = tempfile.mkdtemp(prefix="mf-supervisor-")
    args.status_file = str(Path(args.status_file))

    supervisor = Supervisor(args)
    supervisor.server = ThreadingHTTPServer(("127.0.0.1", supervisor.gateway_port), GatewayHandler)
    GatewayHandler.supervisor = supervisor

    def handle_signal(signum, frame):  # noqa: ANN001 - signal callback
        supervisor.log(f"received signal {signum}; shutting down")
        threading.Thread(target=supervisor.shutdown, daemon=True).start()

    signal.signal(signal.SIGTERM, handle_signal)
    signal.signal(signal.SIGINT, handle_signal)

    try:
        supervisor.start()
    except Exception as exc:  # noqa: BLE001 - startup failure is fatal for the harness
        supervisor.log(f"startup failed: {exc!r}")
        supervisor._write_status()
        supervisor.shutdown()
        return 1

    print(
        json.dumps(
            {
                "gateway": f"http://127.0.0.1:{supervisor.gateway_port}",
                "coordinator": f"127.0.0.1:{supervisor.coord['port']}",
                "workers": [f"127.0.0.1:{w['port']}" for w in supervisor.workers],
                "status_file": args.status_file,
                "log": str(supervisor.log_path),
            }
        ),
        flush=True,
    )
    try:
        supervisor.serve_forever()
    finally:
        supervisor.shutdown()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())