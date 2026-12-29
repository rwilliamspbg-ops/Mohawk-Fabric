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
# Real inference mode: set GATEWAY_E2E_REAL_WORKER=1 to start
# scripts/real_worker.py (a thin translator to an OpenAI-compatible upstream,
# default Ollama) and assert that the Gateway returns actual model output
# (default expectation: the answer "Paris" for a capital-of-France prompt).
# GATEWAY_E2E_WORKER_URL points at an already-running bridge-compatible worker
# instead; the fail-closed phase is then SKIPPED because this script does not
# own that worker. A skipped phase is printed as SKIP and never counted as PASS.
# Exit codes: 0 = all owned phases passed (skips reported separately), 1 = failure.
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
  if [ "${KEEP_E2E_LOGS:-0}" = "1" ]; then
    echo "== logs kept in $TMP =="
  else
    rm -rf "$TMP"
  fi
}
trap cleanup EXIT

wait_for() {
  local url="$1" pid="$2" name="$3"
  for _ in $(seq 1 150); do
    if curl -sf "$url" >/dev/null 2>&1; then return 0; fi
    if ! kill -0 "$pid" 2>/dev/null; then
      echo "error: $name exited early" >&2
      case "$name" in
        "control plane") echo "--- control plane log ---" >&2; tail -30 "$TMP/cp.log" >&2 ;;
        "gateway") echo "--- gateway log ---" >&2; tail -30 "$TMP/gw.log" >&2 ;;
        *) echo "--- worker log ---" >&2; tail -30 "$TMP/worker.log" >&2 ;;
      esac
      exit 1
    fi
    sleep 0.1
  done
  echo "error: timed out waiting for $url" >&2
  exit 1
}

echo "== starting control plane (federation disabled) =="
CONTROL_PLANE_ADDR="127.0.0.1:$CP_PORT" \
  "$BIN/mohawk-control-plane" >"$TMP/cp.log" 2>&1 &
CP_PID=$!
wait_for "http://127.0.0.1:$CP_PORT/health" "$CP_PID" "control plane"

if [ -n "${GATEWAY_E2E_WORKER_URL:-}" ]; then
  WORKER_URL="$GATEWAY_E2E_WORKER_URL"
  REAL=0
  echo "== using external bridge worker: $WORKER_URL (fail-closed phase skipped; not managed by this script) =="
elif [ "${GATEWAY_E2E_REAL_WORKER:-0}" = "1" ]; then
  WORKER_URL="http://127.0.0.1:$WORKER_PORT"
  REAL=1
  MODEL_ID="${GATEWAY_E2E_MODEL_ID:-${GATEWAY_E2E_MODEL:-qwen2.5-coder:3b}}"
  GATEWAY_E2E_REQUEST_TIMEOUT_MS="${GATEWAY_E2E_REQUEST_TIMEOUT_MS:-120000}"
  MODEL_LAYERS="${GATEWAY_E2E_MODEL_LAYERS:-40}"
  MODEL_BYTES="${GATEWAY_E2E_MODEL_BYTES:-2000000000}"
  echo "== starting real inference bridge worker (upstream ${GATEWAY_E2E_UPSTREAM:-http://127.0.0.1:11434}, model ${MODEL_ID}) =="
  python3 "$ROOT/scripts/real_worker.py" \
    --port "$WORKER_PORT" \
    --upstream "${GATEWAY_E2E_UPSTREAM:-http://127.0.0.1:11434}" \
    --model "${GATEWAY_E2E_MODEL:-qwen2.5-coder:3b}" >"$TMP/worker.log" 2>&1 &
  WORKER_PID=$!
  wait_for "http://127.0.0.1:$WORKER_PORT/health" "$WORKER_PID" "real bridge worker"
  # Warm the model so the first measured request is not a cold model-load stall.
  GATEWAY_E2E_WARMUP_MAX_TOKENS="${GATEWAY_E2E_WARMUP_MAX_TOKENS:-8}" \
    python3 - "$WORKER_URL" <<'PY'
import json, sys, urllib.request
url = sys.argv[1].rstrip("/") + "/v1/inference"
body = json.dumps({
    "schema": "mohawk.inference_job",
    "job_id": "warmup",
    "plan_id": "warmup",
    "model_digest": "warmup",
    "created_at": "2026-12-29T00:00:00Z",
    "messages": [{"role": "user", "content": "warmup"}],
    "max_tokens": int(__import__("os").environ.get("GATEWAY_E2E_WARMUP_MAX_TOKENS", "8")),
    "stream": False,
    "timeout_ms": 120000,
    "priority": 0,
}).encode()
req = urllib.request.Request(url, data=body, headers={"Content-Type": "application/json"}, method="POST")
with urllib.request.urlopen(req, timeout=180) as response:
    response.read()
PY
else
  REAL=0
  MODEL_ID="m1"
  MODEL_LAYERS=8
  MODEL_BYTES=100000
  WORKER_URL="http://127.0.0.1:$WORKER_PORT"
  echo "== starting deterministic stub inference worker (plumbing only; no real inference) =="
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
  if [ "$REAL" = "0" ]; then
    python3 "$TMP/worker.py" "$WORKER_PORT" >"$TMP/worker.log" 2>&1 &
    WORKER_PID=$!
    wait_for "http://127.0.0.1:$WORKER_PORT/health" "$WORKER_PID" "stub worker"
  fi
fi

echo "== starting Gateway =="
# The registry digest is an operator-declared identity (the Gateway does not
# verify it against weights); hash the model id so each registration is stable.
DIGEST="$(printf '%s' "$MODEL_ID" | sha256sum | cut -d' ' -f1)"
cat >"$TMP/nodes.json" <<JSON
[{"schema":"mohawk.node_manifest","node_id":"w1","created_at":"2026-12-28T00:00:00Z","url":"$WORKER_URL","capabilities":{"os":"linux","arch":"amd64","cpu_cores":4,"ram_bytes":8000000000,"transports":["ggml-rpc"],"max_model_bytes":$((MODEL_BYTES + 1)),"max_layers":$((MODEL_LAYERS + 8))}}]
JSON
cat >"$TMP/models.json" <<JSON
[{"model_id":"$MODEL_ID","model_digest":"sha256:$DIGEST","total_layers":$MODEL_LAYERS,"weight_bytes":$MODEL_BYTES}]
JSON

GATEWAY_ADDR="127.0.0.1:$GW_PORT" \
GATEWAY_API_KEYS="$API_KEY" \
GATEWAY_ADMIN_KEY="$ADMIN_KEY" \
GATEWAY_NODES_FILE="$TMP/nodes.json" \
GATEWAY_MODELS_FILE="$TMP/models.json" \
GATEWAY_AUDIT_LOG="$TMP/audit.jsonl" \
GATEWAY_CONTROL_PLANE_URL="http://127.0.0.1:$CP_PORT" \
GATEWAY_HEALTH_INTERVAL_MS=500 \
GATEWAY_REQUEST_TIMEOUT_MS="${GATEWAY_E2E_REQUEST_TIMEOUT_MS:-30000}" \
  "$BIN/mohawk-gateway" >"$TMP/gw.log" 2>&1 &
GW_PID=$!
wait_for "http://127.0.0.1:$GW_PORT/ready" "$GW_PID" "gateway"

echo "== assertions (worker healthy) =="
python3 - "$GW_PORT" "$API_KEY" "$ADMIN_KEY" "$TMP" "$REAL" "$MODEL_ID" "${GATEWAY_E2E_EXPECT_TEXT:-paris}" <<'PY'
import json
import sys
import urllib.error
import urllib.request

port, api_key, admin_key, tmp, real, model_id, expected = sys.argv[1], sys.argv[2], sys.argv[3], sys.argv[4], sys.argv[5], sys.argv[6], sys.argv[7]
base = f"http://127.0.0.1:{port}"
real = real == "1"

def request(method, path, body=None, api_key=None, admin_key=None, timeout=120):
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
        with urllib.request.urlopen(req, timeout=timeout) as response:
            return response.status, response.read().decode(), dict(response.headers)
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read().decode(), dict(exc.headers)
    except Exception as exc:
        print(f"--- request failed: {method} {path}: {exc}")
        print("--- gateway log ---")
        print(open(tmp + "/gw.log").read()[-4000:])
        print("--- worker log ---")
        print(open(tmp + "/worker.log").read()[-4000:])
        raise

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
try:
    status, body, _ = request("POST", "/v1/chat/completions", {"model": model_id, "messages": [{"role": "user", "content": "Reply with exactly one sentence: what is the capital of France?"}], "max_tokens": 32}, api_key=api_key)
except Exception:
    print("--- gateway log ---")
    print(open(tmp + "/gw.log").read()[-4000:])
    print("--- worker log ---")
    print(open(tmp + "/worker.log").read()[-4000:])
    raise
check(status == 200, f"chat status {status}: {body}")
payload = json.loads(body)
check(payload["object"] == "chat.completion", "response object != chat.completion")
check(len(payload["choices"]) == 1 and payload["choices"][0]["message"]["role"] == "assistant", "missing assistant choice")
check("content" in payload["choices"][0]["message"], "missing assistant content")
check("usage" in payload, "missing usage")
check(payload["model"] == model_id, "response model mismatch")
if real:
    check(expected.lower() in payload["choices"][0]["message"]["content"].lower(), "non-stream missing real model output")

# Streaming: [DONE] and assistant content
status, body, headers = request("POST", "/v1/chat/completions",
    {"model": model_id, "messages": [{"role": "user", "content": "Reply with exactly one sentence: what is the capital of France?"}], "max_tokens": 32, "stream": True}, api_key=api_key)
check(status == 200, f"stream status {status}")
check("text/event-stream" in headers.get("Content-Type", ""), "stream is not SSE")
check("data: [DONE]" in body, "stream missing [DONE]")
if real:
    check(expected.lower() in body.lower(), f"stream missing real model output containing {expected!r}")
    check("stub response" not in body.lower(), "stream returned stub content in real mode")
else:
    check("stub" in body, "stream missing worker content")

# Models endpoint
status, body, _ = request("GET", "/v1/models", api_key=api_key)
check(status == 200, f"/v1/models status {status}")
models = json.loads(body)["data"]
check(any(m["id"] == model_id for m in models), f"{model_id} missing from /v1/models")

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
if real:
    print(f"PASS: real inference through Gateway (model={model_id}, expected {expected!r})")
else:
    print("NOTE: the inference worker is a deterministic stub, not a real model; no real inference is claimed.")
PY

if [ -n "${WORKER_PID:-}" ]; then
  echo "== stopping the worker and asserting fail-closed behavior =="
  kill "$WORKER_PID" 2>/dev/null || true
else
  echo "SKIP: fail-closed phase (external worker not managed by this script)"
  echo "== PASS (fail-closed phase skipped; see header) ="
  exit 0
fi
for _ in $(seq 1 100); do
  code="$(curl -s -o /dev/null -w '%{http_code}' "http://127.0.0.1:$GW_PORT/ready" || true)"
  [ "$code" = "503" ] && break
  sleep 0.1
done

python3 - "$GW_PORT" "$API_KEY" "$REAL" "$MODEL_ID" "$TMP" <<'PY'
import json
import sys
import urllib.error
import urllib.request

port, api_key, real, model_id, tmp = (
    sys.argv[1],
    sys.argv[2],
    sys.argv[3],
    sys.argv[4],
    sys.argv[5],
)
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
    except Exception as exc:
        print(f"--- request failed: {method} {path}: {exc}")
        print("--- gateway log ---")
        print(open(tmp + "/gw.log").read()[-4000:])
        print("--- worker log ---")
        print(open(tmp + "/worker.log").read()[-4000:])
        raise

status, body, headers = request("POST", "/v1/chat/completions",
    {"model": model_id, "messages": [{"role": "user", "content": "hi"}], "max_tokens": 8}, api_key=api_key)
assert status in (502, 503), f"worker loss status {status}, want 502/503: {body}"
assert "worker_unavailable" in body or "upstream_error" in body or "model_not_placeable" in body, f"unexpected error body: {body}"
assert headers.get("Retry-After") == "2", "5xx should include Retry-After: 2"
print("PASS: fail-closed 502/503 with Retry-After after worker loss (no in-flight retry)")
PY

echo "== PASS =="