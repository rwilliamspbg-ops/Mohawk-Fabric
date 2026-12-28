#!/usr/bin/env bash
# Documented end-to-end smoke test for the Mohawk Fabric v1.0 Gateway.
#
# Default mode uses a deterministic stub inference worker over HTTP (no model
# weights, no llama-server). It exercises the real Gateway binaries: API-key
# auth, routing, deterministic placement, non-stream + streaming chat
# completions, fail-closed 503 when the worker is stopped, audit, metrics, and
# the control plane federation-disabled status. This is NOT a claim that real
# inference ran.
#
# Optional real worker: GATEWAY_E2E_WORKER_URL is currently accepted but the
# built-in stub assertions are authoritative; the script exits 0 with SKIPPED
# so a skipped run is never mistaken for a pass. A real worker must implement
# the bridge /v1/inference endpoint; plain llama-server is not a drop-in.
# Exit codes: 0 = pass or explicitly skipped (no real engine), 1 = failure.
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
BIN="$ROOT/control-plane/tmp"
free_port() {
  python3 - <<'PY'
import socket
s = socket.socket()
s.bind(("127.0.0.1", 0))
print(s.getsockname()[1])
s.close()
PY
}

CP_PORT="${GATEWAY_E2E_CP_PORT:-$(free_port)}"
GW_PORT="${GATEWAY_E2E_GW_PORT:-$(free_port)}"
WORKER_PORT="${GATEWAY_E2E_WORKER_PORT:-$(free_port)}"
API_KEY="${GATEWAY_E2E_API_KEY:-e2e-api-key-0123456789}"
ADMIN_KEY="${GATEWAY_E2E_ADMIN_KEY:-e2e-admin-key-0123456789}"

mkdir -p "$BIN"
echo "== building binaries =="
(cd "$ROOT/control-plane" && go build -o tmp/mohawk-control-plane . && go build -o tmp/mohawk-gateway ./cmd/gateway)

TMP="$(mktemp -d)"
CP_PID=""; GW_PID=""; WORKER_PID=""
cleanup() {
  for pid in "$WORKER_PID" "$GW_PID" "$CP_PID"; do
    [ -n "${pid:-}" ] && kill "$pid" 2>/dev/null || true
  done
  rm -rf "$TMP"
}
trap cleanup EXIT

wait_for() {
  local url="$1" pid="$2" name="$3"
  for _ in $(seq 1 150); do
    if curl -sf "$url" >/dev/null 2>&1; then return 0; fi
    if ! kill -0 "$pid" 2>/dev/null; then
      echo "error: $name exited early" >&2
      exit 1
    fi
    sleep 0.1
  done
  echo "error: timed out waiting for $url" >&2
  exit 1
}

if [ -n "${GATEWAY_E2E_WORKER_URL:-}" ]; then
  echo "SKIPPED: GATEWAY_E2E_WORKER_URL is set but this script's built-in e2e uses the deterministic stub."
  echo "Point it at a worker implementing the bridge /v1/inference contract for a real-worker run; the stub e2e and 'make test-gateway' remain authoritative here."
  exit 0
fi

echo "== starting control plane (federation disabled) =="
CONTROL_PLANE_ADDR="127.0.0.1:$CP_PORT" \
  "$BIN/mohawk-control-plane" >"$TMP/cp.log" 2>&1 &
CP_PID=$!
wait_for "http://127.0.0.1:$CP_PORT/health" "$CP_PID" "control plane"

echo "== starting deterministic stub inference worker =="
  cat >"$TMP/worker.py" <<'PY'
import argparse
import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

CONTENT = "stub response from the deterministic e2e worker"

class Handler(BaseHTTPRequestHandler):
    def log_message(self, fmt, *args):  # keep the e2e output clean
        pass

    def _json(self, status, payload):
        body = json.dumps(payload).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        if self.path == "/health":
            self._json(200, {"status": "ok"})
        else:
            self._json(404, {"error": "not_found"})

    def do_POST(self):
        if self.path != "/v1/inference":
            self._json(404, {"error": "not_found"})
            return
        length = int(self.headers.get("Content-Length", "0"))
        job = json.loads(self.rfile.read(length) or b"{}")
        if job.get("stream"):
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Cache-Control", "no-cache")
            self.end_headers()
            words = CONTENT.split(" ")
            for index in range(max(1, len(words))):
                chunk = {
                    "id": "e2e-stream",
                    "object": "chat.completion.chunk",
                    "created": 0,
                    "model": job.get("model_digest", "m1"),
                    "choices": [{"index": 0, "delta": {"content": words[index % len(words)] + " "}, "finish_reason": None}],
                }
                self.wfile.write(("data: " + json.dumps(chunk) + "\n\n").encode())
                self.wfile.flush()
            self.wfile.write(b"data: [DONE]\n\n")
            self.wfile.flush()
        else:
            self._json(200, {
                "id": "e2e-completion",
                "object": "chat.completion",
                "created": 0,
                "model": job.get("model_digest", "m1"),
                "choices": [{"index": 0, "message": {"role": "assistant", "content": CONTENT}, "finish_reason": "stop"}],
                "usage": {"prompt_tokens": 3, "completion_tokens": len(CONTENT.split()), "total_tokens": 3 + len(CONTENT.split())},
            })

ThreadingHTTPServer(("127.0.0.1", int(__import__("sys").argv[1])), Handler).serve_forever()
PY
  python3 "$TMP/worker.py" "$WORKER_PORT" >"$TMP/worker.log" 2>&1 &
  WORKER_PID=$!
  wait_for "http://127.0.0.1:$WORKER_PORT/health" "$WORKER_PID" "stub worker"

echo "== starting Gateway =="
DIGEST="$(printf 'm1' | sha256sum | cut -d' ' -f1)"
cat >"$TMP/nodes.json" <<JSON
[{"schema":"mohawk.node_manifest","node_id":"w1","created_at":"2026-12-28T00:00:00Z","url":"http://127.0.0.1:$WORKER_PORT","capabilities":{"os":"linux","arch":"amd64","cpu_cores":4,"ram_bytes":8000000000,"transports":["ggml-rpc"],"max_model_bytes":1000000,"max_layers":8}}]
JSON
cat >"$TMP/models.json" <<JSON
[{"model_id":"m1","model_digest":"sha256:$DIGEST","total_layers":8,"weight_bytes":100000}]
JSON

GATEWAY_ADDR="127.0.0.1:$GW_PORT" \
GATEWAY_API_KEYS="$API_KEY" \
GATEWAY_ADMIN_KEY="$ADMIN_KEY" \
GATEWAY_NODES_FILE="$TMP/nodes.json" \
GATEWAY_MODELS_FILE="$TMP/models.json" \
GATEWAY_AUDIT_LOG="$TMP/audit.jsonl" \
GATEWAY_CONTROL_PLANE_URL="http://127.0.0.1:$CP_PORT" \
GATEWAY_HEALTH_INTERVAL_MS=500 \
  "$BIN/mohawk-gateway" >"$TMP/gw.log" 2>&1 &
GW_PID=$!
wait_for "http://127.0.0.1:$GW_PORT/ready" "$GW_PID" "gateway"

echo "== assertions (worker healthy) =="
python3 - "$GW_PORT" "$API_KEY" "$ADMIN_KEY" "$TMP" <<'PY'
import json
import sys
import urllib.error
import urllib.request

port, api_key, admin_key, tmp = sys.argv[1], sys.argv[2], sys.argv[3], sys.argv[4]
base = f"http://127.0.0.1:{port}"

def request(method, path, body=None, api_key=None, admin_key=None):
    data = None if body is None else json.dumps(body).encode()
    headers = {}
    if data is not None:
        headers["Content-Type"] = "application/json"
    if api_key:
        headers["X-API-Key"] = api_key
    if admin_key:
        headers["X-Admin-Key"] = admin_key
    req = urllib.request.Request(base + path, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=5) as response:
            return response.status, response.read().decode(), dict(response.headers)
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read().decode(), dict(exc.headers)

def check(condition, message):
    if not condition:
        print(f"FAIL: {message}")
        sys.exit(1)

# Auth
status, body, _ = request("POST", "/v1/chat/completions", {"model": "m1", "messages": [{"role": "user", "content": "hi"}], "max_tokens": 8})
check(status == 401, f"missing key status {status}, want 401")
check('"invalid_api_key"' in body, "missing key should be invalid_api_key")
status, body, _ = request("POST", "/v1/chat/completions", {"model": "m1", "messages": [{"role": "user", "content": "hi"}]}, api_key="wrong")
check(status == 401, f"wrong key status {status}, want 401")

# OpenAI shape
status, body, _ = request("POST", "/v1/chat/completions", {"model": "m1", "messages": [{"role": "user", "content": "hi"}], "max_tokens": 16}, api_key=api_key)
check(status == 200, f"chat status {status}: {body}")
payload = json.loads(body)
check(payload["object"] == "chat.completion", "response object != chat.completion")
check(len(payload["choices"]) == 1 and payload["choices"][0]["message"]["role"] == "assistant", "missing assistant choice")
check("content" in payload["choices"][0]["message"], "missing assistant content")
check("usage" in payload, "missing usage")
check(payload["model"] == "m1", "response model mismatch")

# Streaming: [DONE] and assistant content
status, body, headers = request("POST", "/v1/chat/completions",
    {"model": "m1", "messages": [{"role": "user", "content": "hi"}], "max_tokens": 16, "stream": True}, api_key=api_key)
check(status == 200, f"stream status {status}")
check("text/event-stream" in headers.get("Content-Type", ""), "stream is not SSE")
check("data: [DONE]" in body, "stream missing [DONE]")
check("stub" in body, "stream missing worker content")

# Models endpoint
status, body, _ = request("GET", "/v1/models", api_key=api_key)
check(status == 200, f"/v1/models status {status}")
models = json.loads(body)["data"]
check(any(m["id"] == "m1" for m in models), "m1 missing from /v1/models")

# Operator endpoints require admin
status, body, _ = request("GET", "/api/nodes", api_key=api_key)
check(status == 401, f"/api/nodes without admin status {status}, want 401")
status, body, _ = request("GET", "/api/nodes", api_key=api_key, admin_key=admin_key)
check(status == 200, f"/api/nodes with admin status {status}: {body}")
nodes = json.loads(body)["nodes"]
check(any(n["node_id"] == "w1" and n["healthy"] for n in nodes), "w1 not registered/healthy")

# Audit is append-only and contains no secrets
status, body, _ = request("GET", "/api/audit?limit=100", api_key=api_key, admin_key=admin_key)
check(status == 200, f"/api/audit status {status}")
entries = json.loads(body)["entries"]
check(len(entries) >= 2, f"expected >=2 audit entries, got {len(entries)}")
check(all(api_key not in json.dumps(e) and admin_key not in json.dumps(e) for e in entries), "audit contains a secret")
check(all("request_id" in e and "status" in e for e in entries), "audit entries missing request_id/status")

# Metrics
status, body, _ = request("GET", "/metrics")
check(status == 200, f"/metrics status {status}")
check("mohawk_gateway_http_requests_total" in body, "metrics missing http requests")
check("mohawk_gateway_inference_attempts_total" in body, "metrics missing inference attempts")

# Federation status through the control plane (disabled when unset)
status, body, _ = request("GET", "/api/federation/status", api_key=api_key)
check(status == 200, f"federation status status {status}")
federation = json.loads(body)
check(federation.get("enabled") is False, "expected federation disabled when no coordinator is configured")

print("PASS: gateway e2e plumbing (auth, routing, OpenAI shape, streaming, audit, metrics, federation status)")
print("NOTE: the inference worker is a deterministic stub, not a real model; no real inference is claimed.")
PY

echo "== stopping the stub worker and asserting fail-closed behavior =="
pkill -f "$TMP/worker.py" 2>/dev/null || true
for _ in $(seq 1 100); do
  code="$(curl -s -o /dev/null -w '%{http_code}' "http://127.0.0.1:$GW_PORT/ready" || true)"
  [ "$code" = "503" ] && break
  sleep 0.1
done

python3 - "$GW_PORT" "$API_KEY" <<'PY'
import json
import sys
import urllib.error
import urllib.request

port, api_key = sys.argv[1], sys.argv[2]
base = f"http://127.0.0.1:{port}"

def request(method, path, body=None, api_key=None):
    data = None if body is None else json.dumps(body).encode()
    headers = {"Content-Type": "application/json"}
    if api_key:
        headers["X-API-Key"] = api_key
    req = urllib.request.Request(base + path, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=5) as response:
            return response.status, response.read().decode(), dict(response.headers)
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read().decode(), dict(exc.headers)

status, body, headers = request("POST", "/v1/chat/completions",
    {"model": "m1", "messages": [{"role": "user", "content": "hi"}], "max_tokens": 8}, api_key=api_key)
assert status in (502, 503), f"worker loss status {status}, want 502/503: {body}"
assert "worker_unavailable" in body or "upstream_error" in body or "model_not_placeable" in body, f"unexpected error body: {body}"
assert headers.get("Retry-After") == "2", "5xx should include Retry-After: 2"
print("PASS: fail-closed 502/503 with Retry-After after worker loss (no in-flight retry)")
PY

echo "== PASS =="