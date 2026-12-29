#!/usr/bin/env bash
# End-to-end mTLS gate for the Gateway and control plane.
#
# Proves, on loopback with a throwaway lab PKI:
#   1. The control plane serves HTTPS and requires a verifiable client cert.
#   2. The Gateway serves HTTPS and requires a verifiable client cert.
#   3. The Gateway can reach an mTLS control plane over https (its outbound
#      client certificate is configured and verified).
#   4. A Gateway configured with TLS but no client CA refuses to start
#      (fail-closed, no plaintext fallback).
#
# Requirements: openssl, curl, bash, and built Go binaries (make gateway builds
# them). No secrets are committed; all material is under a temp dir.
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
BIN="$ROOT/control-plane/tmp"
TMP="$(mktemp -d)"
CERTS="$TMP/certs"
CP_PID=""; GW_PID=""; BAD_GW_PID=""; WORKER_PID=""

cleanup() {
  for pid in "$BAD_GW_PID" "$GW_PID" "$CP_PID" "$WORKER_PID"; do
    [ -n "${pid:-}" ] && kill "$pid" 2>/dev/null || true
  done
  rm -rf "$TMP"
}
trap cleanup EXIT

free_port() {
  python3 - <<'PY'
import socket
s = socket.socket()
s.bind(("127.0.0.1", 0))
print(s.getsockname()[1])
s.close()
PY
}

wait_for() {
  local url="$1" cert_flag="$2" pid="$3" name="$4"
  for _ in $(seq 1 150); do
    if curl -sf --cacert "$CERTS/ca.crt" $cert_flag "$url" >/dev/null 2>&1; then return 0; fi
    if ! kill -0 "$pid" 2>/dev/null; then
      echo "error: $name exited early" >&2
      exit 1
    fi
    sleep 0.1
  done
  echo "error: timed out waiting for $url" >&2
  exit 1
}

fail() { echo "FAIL: $*" >&2; exit 1; }
pass() { echo "PASS: $*"; }

mkdir -p "$BIN" "$CERTS"
echo "== building binaries =="
(cd "$ROOT/control-plane" && go build -o tmp/mohawk-control-plane . && go build -o tmp/mohawk-gateway ./cmd/gateway)

echo "== generating throwaway lab PKI =="
bash "$ROOT/scripts/gen_certs.sh" --out "$CERTS" --days 2 >/dev/null
CERT_FLAG="--cert $CERTS/client.crt --key $CERTS/client.key"

WORKER_PORT="$(free_port)"
CP_PORT="$(free_port)"
GW_PORT="$(free_port)"
BAD_GW_PORT="$(free_port)"
API_KEY="mtls-e2e-api-key-0123456789"
ADMIN_KEY="mtls-e2e-admin-key-0123456789"

echo "== starting stub worker (plain HTTP, loopback) =="
python3 "$ROOT/deploy/mock-worker/main.py" --port "$WORKER_PORT" --model m1 >"$TMP/worker.log" 2>&1 &
WORKER_PID=$!
sleep 0.5

DIGEST="$(printf 'm1' | sha256sum | cut -d' ' -f1)"
cat >"$TMP/nodes.json" <<JSON
[{"schema":"mohawk.node_manifest","node_id":"w1","created_at":"2026-12-29T00:00:00Z","url":"http://127.0.0.1:$WORKER_PORT","capabilities":{"os":"linux","arch":"amd64","cpu_cores":4,"ram_bytes":8000000000,"transports":["ggml-rpc"],"max_model_bytes":1000000000,"max_layers":64}}]
JSON
cat >"$TMP/models.json" <<JSON
[{"model_id":"m1","model_digest":"sha256:$DIGEST","total_layers":8,"weight_bytes":100000}]
JSON

echo "== starting control plane with TLS/mTLS =="
CONTROL_PLANE_ADDR="127.0.0.1:$CP_PORT" \
CONTROL_PLANE_TLS_CERT="$CERTS/gateway.crt" \
CONTROL_PLANE_TLS_KEY="$CERTS/gateway.key" \
CONTROL_PLANE_CLIENT_CA="$CERTS/ca.crt" \
CONTROL_PLANE_MTLS=true \
  "$BIN/mohawk-control-plane" >"$TMP/cp.log" 2>&1 &
CP_PID=$!
wait_for "https://127.0.0.1:$CP_PORT/health" "$CERT_FLAG" "$CP_PID" "control plane (mTLS)"

echo "== starting Gateway with TLS/mTLS and an mTLS control-plane link =="
GATEWAY_ADDR="127.0.0.1:$GW_PORT" \
GATEWAY_TLS_CERT="$CERTS/gateway.crt" \
GATEWAY_TLS_KEY="$CERTS/gateway.key" \
GATEWAY_CLIENT_CA="$CERTS/ca.crt" \
GATEWAY_MTLS=true \
GATEWAY_API_KEYS="$API_KEY" \
GATEWAY_ADMIN_KEY="$ADMIN_KEY" \
GATEWAY_NODES_FILE="$TMP/nodes.json" \
GATEWAY_MODELS_FILE="$TMP/models.json" \
GATEWAY_CONTROL_PLANE_URL="https://127.0.0.1:$CP_PORT" \
GATEWAY_CONTROL_PLANE_CLIENT_CA="$CERTS/ca.crt" \
GATEWAY_CONTROL_PLANE_CLIENT_CERT="$CERTS/client.crt" \
GATEWAY_CONTROL_PLANE_CLIENT_KEY="$CERTS/client.key" \
  "$BIN/mohawk-gateway" >"$TMP/gw.log" 2>&1 &
GW_PID=$!
wait_for "https://127.0.0.1:$GW_PORT/ready" "$CERT_FLAG" "$GW_PID" "gateway (mTLS)"

echo "== asserting mTLS enforcement and the control-plane link =="
if curl -sf --cacert "$CERTS/ca.crt" "https://127.0.0.1:$GW_PORT/health" >/dev/null 2>&1; then
  fail "Gateway accepted a connection without a client certificate"
fi
pass "Gateway rejects connections without a client certificate"

if curl -sf --cacert "$CERTS/ca.crt" $CERT_FLAG "https://127.0.0.1:$GW_PORT/health" >/dev/null 2>&1; then
  pass "Gateway accepts a valid client certificate"
else
  fail "Gateway rejected a valid client certificate"
fi

if curl -sf --cacert "$CERTS/ca.crt" "https://127.0.0.1:$CP_PORT/health" >/dev/null 2>&1; then
  fail "control plane accepted a connection without a client certificate"
fi
pass "control plane rejects connections without a client certificate"

status="$(curl -s -o "$TMP/fed.json" -w '%{http_code}' --cacert "$CERTS/ca.crt" $CERT_FLAG \
  -H "X-API-Key: $API_KEY" \
  "https://127.0.0.1:$GW_PORT/api/federation/status")"
[ "$status" = "200" ] || fail "gateway /api/federation/status with mTLS returned $status: $(cat "$TMP/fed.json" 2>/dev/null)"
grep -q '"enabled"[[:space:]]*:[[:space:]]*false' "$TMP/fed.json" || fail "unexpected federation status: $(cat "$TMP/fed.json")"
pass "Gateway reaches the mTLS control plane over https (/api/federation/status 200)"

echo "== asserting fail-closed startup (TLS without client CA) =="
GATEWAY_ADDR="127.0.0.1:$BAD_GW_PORT" \
GATEWAY_TLS_CERT="$CERTS/gateway.crt" \
GATEWAY_TLS_KEY="$CERTS/gateway.key" \
GATEWAY_MTLS=true \
GATEWAY_API_KEYS="$API_KEY" \
  "$BIN/mohawk-gateway" >"$TMP/badgw.log" 2>&1 &
BAD_GW_PID=$!
for _ in $(seq 1 100); do
  kill -0 "$BAD_GW_PID" 2>/dev/null || break
  sleep 0.1
done
if kill -0 "$BAD_GW_PID" 2>/dev/null; then
  kill "$BAD_GW_PID" 2>/dev/null || true
  fail "Gateway with TLS but no client CA stayed running (expected fail-closed startup error)"
fi
grep -q "CLIENT_CA" "$TMP/badgw.log" || fail "missing fail-closed error in gateway log: $(cat "$TMP/badgw.log")"
pass "Gateway refuses to start with TLS but no client CA"

echo "== PASS: mTLS is wired into the Gateway/control plane and fails closed =="