#!/usr/bin/env bash
# Execute the released linux/arm64 control plane and Gateway under qemu-user.
#
# Prereq: a static qemu-aarch64 (Debian qemu-user / qemu-user-static). The
# binaries are static Go binaries, so qemu-user runs them without an arm64
# rootfs. The mock worker is native amd64; the Gateway/CP under test are arm64.
#
# Env:
#   QEMU_AARCH64   path to qemu-aarch64-static (default: auto-detect)
#   ARM64_TARBALL  arm64 release tarball (default: release/1.0.0-signed/...arm64.tar.gz)
#
# Exit 0 on a full chat completion through the arm64 Gateway, non-zero otherwise.
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
QEMU="${QEMU_AARCH64:-}"
if [ -z "$QEMU" ]; then
  for c in qemu-aarch64-static qemu-aarch64; do
    if command -v "$c" >/dev/null 2>&1; then QEMU="$(command -v "$c")"; break; fi
  done
fi
if [ -z "$QEMU" ] || [ ! -x "$QEMU" ]; then
  echo "FAIL: qemu-aarch64-static not found (install qemu-user-static)" >&2
  exit 2
fi

TARBALL="${ARM64_TARBALL:-$ROOT/release/1.0.0-signed/mohawk-control-plane_1.0.0_linux_arm64.tar.gz}"
if [ ! -f "$TARBALL" ]; then
  echo "FAIL: $TARBALL not found (run 'make package' first)" >&2
  exit 2
fi

TMP="$(mktemp -d)"
CP_PORT=18080
GW_PORT=18000
WORKER_PORT=19000
API_KEY="test-key-arm64-0001"
ADMIN_KEY="admin-key-arm64-0001"
CP_PID=""; GW_PID=""; WORKER_PID=""

cleanup() {
  [ -n "${GW_PID:-}" ] && kill "$GW_PID" 2>/dev/null || true
  [ -n "${CP_PID:-}" ] && kill "$CP_PID" 2>/dev/null || true
  [ -n "${WORKER_PID:-}" ] && kill "$WORKER_PID" 2>/dev/null || true
  rm -rf "$TMP"
}
trap cleanup EXIT

wait_for() {
  local url="$1" name="$2" i
  for i in $(seq 1 50); do
    if curl -fsS -m 1 -o /dev/null "$url" 2>/dev/null; then return 0; fi
    sleep 0.1
  done
  echo "FAIL: timed out waiting for $name ($url)" >&2
  tail -n 20 "$TMP/cp.log" "$TMP/gw.log" "$TMP/worker.log" 2>/dev/null || true
  return 1
}

echo "== extracting arm64 release =="
tar -xzf "$TARBALL" -C "$TMP"
test -x "$TMP/bin/mohawk-control-plane"
test -x "$TMP/bin/mohawk-gateway"

echo "== starting amd64 mock worker =="
python3 "$ROOT/deploy/mock-worker/main.py" --host 127.0.0.1 --port "$WORKER_PORT" --model mock-local \
  >"$TMP/worker.log" 2>&1 &
WORKER_PID=$!
wait_for "http://127.0.0.1:$WORKER_PORT/health" "mock worker"

DIGEST="$(printf '%s' mock-local | sha256sum | cut -d' ' -f1)"
cat >"$TMP/nodes.json" <<JSON
[{"schema":"mohawk.node_manifest","node_id":"w1","created_at":"2026-12-28T00:00:00Z","url":"http://127.0.0.1:$WORKER_PORT","capabilities":{"os":"linux","arch":"amd64","cpu_cores":4,"ram_bytes":8000000000,"transports":["ggml-rpc"],"max_model_bytes":1000001,"max_layers":100}}]
JSON
cat >"$TMP/models.json" <<JSON
[{"model_id":"mock-local","model_digest":"sha256:$DIGEST","total_layers":1,"weight_bytes":100}]
JSON

echo "== starting arm64 control plane under qemu =="
CONTROL_PLANE_ADDR="127.0.0.1:$CP_PORT" "$QEMU" "$TMP/bin/mohawk-control-plane" >"$TMP/cp.log" 2>&1 &
CP_PID=$!
wait_for "http://127.0.0.1:$CP_PORT/health" "arm64 control plane"

echo "== starting arm64 Gateway under qemu =="
GATEWAY_ADDR="127.0.0.1:$GW_PORT" \
GATEWAY_API_KEYS="$API_KEY" \
GATEWAY_ADMIN_KEY="$ADMIN_KEY" \
GATEWAY_NODES_FILE="$TMP/nodes.json" \
GATEWAY_MODELS_FILE="$TMP/models.json" \
GATEWAY_AUDIT_LOG="$TMP/audit.jsonl" \
GATEWAY_CONTROL_PLANE_URL="http://127.0.0.1:$CP_PORT" \
GATEWAY_HEALTH_INTERVAL_MS=500 \
  "$QEMU" "$TMP/bin/mohawk-gateway" >"$TMP/gw.log" 2>&1 &
GW_PID=$!
wait_for "http://127.0.0.1:$GW_PORT/ready" "arm64 Gateway"

echo "== chat completion through arm64 Gateway =="
BODY="$(curl -fsS -m 10 -X POST "http://127.0.0.1:$GW_PORT/v1/chat/completions" \
  -H "Authorization: Bearer $API_KEY" \
  -H 'Content-Type: application/json' \
  -d '{"model":"mock-local","messages":[{"role":"user","content":"arm64 smoke"}],"max_tokens":16}')"
echo "$BODY" | python3 -c '
import json, sys
d = json.load(sys.stdin)
content = d["choices"][0]["message"]["content"]
assert "mock-worker echo: arm64 smoke" in content, content
assert d["usage"]["total_tokens"] > 0, d["usage"]
print("content:", content)
print("usage:  ", d["usage"])
'

echo "PASS: arm64 control plane + Gateway executed under qemu; full chat completion OK"