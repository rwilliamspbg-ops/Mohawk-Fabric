#!/usr/bin/env python3
"""Standalone static + mock Gateway for the Mohawk Fabric operator dashboard.

Serves gui/ (index.html, css/, js/) and implements the Gateway endpoints the
dashboard reads, with API-key auth. Python standard library only; no build
step, no network dependencies.

Modes:
  python3 gui/mock_server.py                 # mock API on :8011 (demo-key)
  python3 gui/mock_server.py --upstream URL  # serve gui/ and proxy /health,
                                             # /ready, /version, /metrics,
                                             # /api/* to a live Gateway

Auth: the mock accepts X-API-Key or Authorization: Bearer <key>. The demo key
is "demo-key"; override with --api-key. This is a mock, not a security boundary.

Do not expose this server to a network. It holds real state in memory only.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import Request, urlopen

GUI_DIR = Path(__file__).resolve().parent
DEFAULT_API_KEY = "demo-key"
CONTENT_TYPES = {
    ".html": "text/html; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".js": "text/javascript; charset=utf-8",
    ".svg": "image/svg+xml",
    ".png": "image/png",
    ".ico": "image/x-icon",
}


def iso_age(seconds: float) -> str:
    """RFC3339 timestamp `seconds` in the past."""
    return datetime.fromtimestamp(time.time() - seconds, tz=timezone.utc).strftime(
        "%Y-%m-%dT%H:%M:%SZ"
    )


def now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def mock_nodes() -> dict:
    return {
        "nodes": [
            {
                "node_id": "gpu-node-01",
                "url": "http://10.24.0.11:8081",
                "transport": "ggml-rpc",
                "max_layers": 24,
                "max_model_bytes": 24_000_000_000,
                "cpu_cores": 32,
                "ram_bytes": 128_000_000_000,
                "healthy": True,
                "last_checked": iso_age(4),
            },
            {
                "node_id": "cpu-node-01",
                "url": "http://10.24.0.12:8081",
                "transport": "ggml-rpc",
                "max_layers": 6,
                "max_model_bytes": 2_000_000_000,
                "cpu_cores": 16,
                "ram_bytes": 64_000_000_000,
                "healthy": True,
                "last_checked": iso_age(11),
            },
            {
                "node_id": "gpu-node-02",
                "url": "http://10.24.0.13:8081",
                "transport": "ggml-rpc",
                "max_layers": 24,
                "max_model_bytes": 24_000_000_000,
                "cpu_cores": 32,
                "ram_bytes": 128_000_000_000,
                "healthy": False,
                "last_checked": iso_age(96),
            },
        ],
        "count": 3,
    }


def mock_jobs() -> dict:
    """Recent completed attempts derived from mock_audit(), matching the real
    Gateway GET /api/jobs contract (audit-derived, completed-only, no queue).
    Non-chat audit entries (e.g. GET /api/nodes) are excluded like the real
    Gateway excludes requests that never reached a worker."""
    jobs = []
    for entry in mock_audit()["entries"]:
        if entry["method"] != "POST" or entry["path"] != "/v1/chat/completions":
            continue
        failed = entry["status"] >= 400 or entry.get("worker_outcome") not in ("", "success")
        jobs.append({
            "job_id": entry["request_id"],
            "model_id": entry.get("model") or "—",
            "node_id": entry.get("node_id") or "—",
            "status": "failed" if failed else "completed",
            "created_at": entry["timestamp"],
            "started_at": None,
            "duration_ms": entry["duration_ms"],
            "tokens_per_second": None,
            "error": entry.get("error_code") or "",
            "http_status": entry["status"],
            "worker_outcome": entry.get("worker_outcome") or "",
        })
    return {
        "jobs": jobs,
        "count": len(jobs),
        "source": "audit",
        "completed_only": True,
        "limit": 50,
        "note": "mock data derived from the mock audit ring; v1.0 has no job queue.",
    }


def mock_audit() -> dict:
    return {
        "entries": [
            {
                "timestamp": iso_age(12),
                "request_id": "req_8c1a2f",
                "method": "POST",
                "path": "/v1/chat/completions",
                "status": 200,
                "duration_ms": 812,
                "model": "llama-3.2-1b",
                "node_id": "gpu-node-01",
                "error_code": "",
                "worker_outcome": "success",
            },
            {
                "timestamp": iso_age(34),
                "request_id": "req_02b7d1",
                "method": "POST",
                "path": "/v1/chat/completions",
                "status": 502,
                "duration_ms": 3021,
                "model": "llama-3.2-1b",
                "node_id": "gpu-node-02",
                "error_code": "worker_unhealthy",
                "worker_outcome": "upstream_error",
            },
            {
                "timestamp": iso_age(61),
                "request_id": "req_55e90c",
                "method": "GET",
                "path": "/api/nodes",
                "status": 200,
                "duration_ms": 3,
                "model": "",
                "node_id": "",
                "error_code": "",
                "worker_outcome": "success",
            },
        ],
        "count": 3,
    }


def mock_round() -> dict:
    return {
        "round_id": "fl-beta-0007",
        "status": "running",
        "strategy": "fedavg",
        "base_model": "tests/fixtures/fl-tiny-llama/hf",
        "dimension": 64,
        "f": 1,
        "m": 3,
        "participants": [
            {"client_id": "client-a"},
            {"client_id": "client-b"},
            {"client_id": "client-c"},
        ],
        "accepted": 2,
        "expected": 3,
        "created_at": iso_age(600),
        "updated_at": iso_age(4),
        "error": None,
    }


def mock_federation_status() -> dict:
    return {
        "enabled": True,
        "state": "running",
        "coordinator": "mock://federationd",
        "healthy": True,
        "coordinator_status": {"status": "ok"},
    }


def mock_metrics() -> str:
    return """# HELP mohawk_gateway_http_requests_total Total HTTP requests by status
# TYPE mohawk_gateway_http_requests_total counter
mohawk_gateway_http_requests_total{method="POST",path="/v1/chat/completions",status="200"} 184
mohawk_gateway_http_requests_total{method="GET",path="/api/nodes",status="200"} 42
mohawk_gateway_http_requests_total{method="POST",path="/v1/chat/completions",status="502"} 1
# HELP mohawk_gateway_inference_attempts_total Inference attempts by outcome
# TYPE mohawk_gateway_inference_attempts_total counter
mohawk_gateway_inference_attempts_total{outcome="success"} 181
mohawk_gateway_inference_attempts_total{outcome="error"} 3
# HELP mohawk_gateway_upstream_errors_total Upstream errors by code
# TYPE mohawk_gateway_upstream_errors_total counter
mohawk_gateway_upstream_errors_total{code="worker_unhealthy"} 1
# HELP mohawk_gateway_placement_plans_total Placement plans by result
# TYPE mohawk_gateway_placement_plans_total counter
mohawk_gateway_placement_plans_total{result="ok"} 12
mohawk_gateway_placement_plans_total{result="error"} 0
# HELP mohawk_fl_rounds_started FL rounds started
# TYPE mohawk_fl_rounds_started counter
mohawk_fl_rounds_started 7
# HELP mohawk_fl_rounds_published FL rounds published
# TYPE mohawk_fl_rounds_published counter
mohawk_fl_rounds_published 5
# HELP mohawk_fl_updates_accepted FL updates accepted
# TYPE mohawk_fl_updates_accepted counter
mohawk_fl_updates_accepted 42
# HELP mohawk_fl_updates_rejected FL updates rejected
# TYPE mohawk_fl_updates_rejected counter
mohawk_fl_updates_rejected 1
"""


class MockGateway:
    """In-memory mock data plus the static file root."""

    def __init__(self, api_key: str) -> None:
        self.api_key = api_key

    def handle(self, path: str, query: dict, headers, method: str):
        """Return (status, body_bytes, content_type, extra_headers)."""
        if path in ("/health", "/api/health"):
            return 200, json.dumps({
                "status": "ok",
                "service": "mohawk-gateway",
                "version": "1.0.0-mock",
                "contract_version": "1.0.0",
                "time": now_iso(),
                "mock": True,
            }).encode(), "application/json", {}

        if path == "/ready":
            return 200, json.dumps({
                "status": "ok",
                "healthy_nodes": 2,
                "total_nodes": 3,
            }).encode(), "application/json", {}

        if path == "/version":
            return 200, json.dumps({
                "name": "Mohawk Fabric Gateway",
                "version": "1.0.0-mock",
                "contract_version": "1.0.0",
                "default_transport": "ggml-rpc",
                "plugin": "optional",
                "federation": "configured",
            }).encode(), "application/json", {}

        if path == "/metrics":
            return 200, mock_metrics().encode(), "text/plain; version=0.0.4", {}

        if path == "/api/nodes":
            return 200, json.dumps(mock_nodes()).encode(), "application/json", {}

        if path == "/api/plugin/status":
            return 200, json.dumps({
                "configured": False,
                "transport": "ggml-rpc",
                "required": False,
                "note": "the optional AF_XDP plugin is not required; the core runs without it",
            }).encode(), "application/json", {}

        if path == "/api/federation/status":
            return 200, json.dumps(mock_federation_status()).encode(), "application/json", {}

        if path == "/api/federation/rounds/latest":
            # Same envelope the real Gateway documents: enabled/state plus the
            # round when one exists, or {"round": null, "reason": ...} when it
            # does not. The mock always has a running round for the demo.
            return 200, json.dumps({
                "enabled": True,
                "state": "running",
                "coordinator": "mock://federationd",
                "healthy": True,
                "round": mock_round(),
                "reason": "",
                "source": "mock coordinator /v1/federation/status (proxied)",
            }).encode(), "application/json", {}

        if path == "/api/jobs":
            return 200, json.dumps(mock_jobs()).encode(), "application/json", {}

        if path == "/api/audit":
            limit = 50
            raw = query.get("limit", [""])[0]
            if raw:
                try:
                    limit = max(1, min(1000, int(raw)))
                except ValueError:
                    pass
            entries = mock_audit()["entries"][:limit]
            return 200, json.dumps({"entries": entries, "count": len(entries)}).encode(), "application/json", {}

        return None, None, None, None  # not a mocked API path


class Handler(BaseHTTPRequestHandler):
    server_version = "MohawkGUIStub/1.0"
    protocol_version = "HTTP/1.1"

    # injected by make_server()
    gateway: MockGateway
    upstream: str | None
    quiet: bool

    def log_message(self, fmt, *args):  # noqa: A003 - stdlib signature
        if not self.quiet:
            sys.stderr.write("%s - %s\n" % (self.address_string(), fmt % args))

    def _cors(self) -> None:
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Authorization, X-API-Key, X-Admin-Key, Content-Type, Accept")

    def _send(self, status: int, body: bytes, content_type: str, extra: dict | None = None) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self._cors()
        for key, value in (extra or {}).items():
            self.send_header(key, value)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def _json(self, status: int, payload, extra: dict | None = None) -> None:
        body = json.dumps(payload, separators=(",", ":")).encode()
        self._send(status, body, "application/json", extra)

    def _error(self, status: int, code: str, message: str) -> None:
        self._json(status, {"error": {"message": message, "type": "api_error", "code": code}})

    def _authed(self) -> bool:
        key = self.headers.get("X-API-Key", "")
        if not key:
            auth = self.headers.get("Authorization", "")
            parts = auth.split(None, 1)
            if len(parts) == 2 and parts[0].lower() == "bearer":
                key = parts[1].strip()
        return key == self.gateway.api_key

    def _static(self, path: str) -> None:
        if path in ("/", "/index.html"):
            file_path = GUI_DIR / "index.html"
        else:
            relative = path.lstrip("/")
            file_path = (GUI_DIR / relative).resolve()
            try:
                file_path.relative_to(GUI_DIR.resolve())
            except ValueError:
                self._error(404, "not_found", "static path outside gui/")
                return
        if not file_path.is_file():
            self._error(404, "not_found", "static asset not found")
            return
        body = file_path.read_bytes()
        self._send(200, body, CONTENT_TYPES.get(file_path.suffix, "application/octet-stream"))

    def _proxy(self, path: str, query: dict) -> None:
        target = self.upstream.rstrip("/") + path
        if query:
            target += "?" + "&".join(
                f"{k}={v[0]}" for k, v in query.items() if v
            )
        headers = {k: v for k, v in self.headers.items() if k.lower() not in ("host", "connection", "content-length")}
        request = Request(target, headers=headers, method="GET")
        try:
            with urlopen(request, timeout=5) as response:
                body = response.read()
                self._send(response.status, body, response.headers.get("Content-Type", "application/octet-stream"))
        except HTTPError as exc:
            body = exc.read()
            self._send(exc.code, body, exc.headers.get("Content-Type", "application/json") if exc.headers else "application/json")
        except Exception as exc:  # upstream down / timeout
            self._error(502, "upstream_unavailable", f"cannot reach Gateway at {self.upstream}: {exc}")

    def do_OPTIONS(self) -> None:  # noqa: N802 - stdlib naming
        self.send_response(204)
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Authorization, X-API-Key, X-Admin-Key, Content-Type, Accept")
        self.send_header("Content-Length", "0")
        self.end_headers()

    def do_GET(self) -> None:  # noqa: N802 - stdlib naming
        parsed_path, _, query_string = self.path.partition("?")
        query = {}
        if query_string:
            for pair in query_string.split("&"):
                key, _, value = pair.partition("=")
                query.setdefault(key, []).append(value)

        # Static assets are always local, even in proxy mode.
        if parsed_path in ("/", "/index.html", "/css/styles.css", "/js/api.js", "/js/app.js"):
            self._static(parsed_path if parsed_path != "/" else "/index.html")
            return

        if self.upstream:
            if parsed_path in ("/health", "/ready", "/version", "/metrics") or parsed_path.startswith("/api/"):
                self._proxy(parsed_path, query)
                return
            self._static(parsed_path)
            return

        if parsed_path.startswith("/api/"):
            if not self._authed():
                self._error(401, "invalid_api_key", "Missing or invalid API key")
                return
            status, body, content_type, extra = self.gateway.handle(parsed_path, query, self.headers, "GET")
            if status is None:
                self._error(404, "not_found", "mock endpoint not found")
                return
            self._send(status, body, content_type, extra)
            return

        if parsed_path in ("/health", "/ready", "/version", "/metrics"):
            status, body, content_type, extra = self.gateway.handle(parsed_path, query, self.headers, "GET")
            self._send(status, body, content_type, extra)
            return

        self._error(404, "not_found", "not found")


def make_server(host: str, port: int, api_key: str, upstream: str | None, quiet: bool):
    gateway = MockGateway(api_key)
    # Handler reads these through self; set them on the class so every
    # threaded request handler sees the same configuration.
    Handler.gateway = gateway
    Handler.upstream = upstream
    Handler.quiet = quiet

    class Server(ThreadingHTTPServer):
        allow_reuse_address = True

    return Server((host, port), Handler)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8011)
    parser.add_argument("--api-key", default=DEFAULT_API_KEY,
                        help="demo API key (default: demo-key; this is a mock, not a secret)")
    parser.add_argument("--upstream", default=None,
                        help="proxy /health, /ready, /version, /metrics, /api/* to a live Gateway URL")
    parser.add_argument("--quiet", action="store_true", help="suppress per-request logging")
    args = parser.parse_args()

    server = make_server(args.host, args.port, args.api_key, args.upstream, args.quiet)
    mode = f"proxying {args.upstream}" if args.upstream else "mock API (demo key accepted: --api-key)"
    print(f"Mohawk Fabric GUI on http://{args.host}:{args.port} ({mode})", file=sys.stderr)
    print("Static assets: gui/  |  API: mock or upstream proxy", file=sys.stderr)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())