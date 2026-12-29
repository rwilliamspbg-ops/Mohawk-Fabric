#!/usr/bin/env bash
# Live SDK conformance: run all four SDK conformance suites (manifest, examples,
# negatives, and integration) against a real control plane + Gateway + worker.
#
# The integration checks in live mode cover health/version/models/chat/stream
# parity/anonymous 401. Mock-only fault injection (503/no-retry, optional 404s)
# stays in the mock path; the Gateway's fail-closed behavior is covered by
# scripts/gateway_e2e.sh and make gateway-e2e-real.
#
# Env overrides: SDK_LIVE_CP_PORT, SDK_LIVE_GW_PORT, SDK_LIVE_WORKER_PORT.
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
CP_PORT="${SDK_LIVE_CP_PORT:-18081}"
GW_PORT="${SDK_LIVE_GW_PORT:-18001}"
WORKER_PORT="${SDK_LIVE_WORKER_PORT:-19001}"
API_KEY="live-sdk-key-0001"
ADMIN_KEY="live-admin-key-0001"
MODEL="mock-model"
VERSION="$(cat "$ROOT/VERSION")"

TMP="$(mktemp -d)"
CP_PID=""; GW_PID=""; WORKER_PID=""

# Refuse to run if any port is already bound: a foreign control plane/gateway/
# worker would otherwise answer /health and the gate would pass against a
# service this script did not start.
port_in_use() {
  local port="$1"
  if command -v ss >/dev/null 2>&1; then
    ss -ltnH "sport = :$port" 2>/dev/null | grep -q .
  else
    (exec 3<>"/dev/tcp/127.0.0.1/$port") 2>/dev/null
  fi
}

require_free_port() {
  local name="$1" port="$2"
  if port_in_use "$port"; then
    echo "FAIL: $name port $port is already in use; refusing to test against a foreign service" >&2
    if command -v ss >/dev/null 2>&1; then
      ss -ltnp "sport = :$port" 2>/dev/null | sed 's/^/      /' >&2 || true
    fi
    echo "      stop the occupant or pick free ports with SDK_LIVE_CP_PORT / SDK_LIVE_GW_PORT / SDK_LIVE_WORKER_PORT." >&2
    exit 1
  fi
}

require_alive() {
  local name="$1" pid="$2" log="$3"
  if ! kill -0 "$pid" 2>/dev/null; then
    echo "FAIL: $name exited during startup (port may be occupied or build is broken)" >&2
    tail -n 30 "$log" >&2 || true
    exit 1
  fi
}

for pair in "control plane:$CP_PORT" "gateway:$GW_PORT" "mock worker:$WORKER_PORT"; do
  require_free_port "${pair%%:*}" "${pair##*:}"
done

cleanup() {
  [ -n "${GW_PID:-}" ] && kill "$GW_PID" 2>/dev/null || true
  [ -n "${CP_PID:-}" ] && kill "$CP_PID" 2>/dev/null || true
  [ -n "${WORKER_PID:-}" ] && kill "$WORKER_PID" 2>/dev/null || true
  rm -rf "$TMP"
}
trap cleanup EXIT

wait_for() {
  local url="$1" name="$2" i
  for i in $(seq 1 80); do
    if curl -fsS -m 1 -o /dev/null "$url" 2>/dev/null; then return 0; fi
    sleep 0.1
  done
  echo "FAIL: timed out waiting for $name ($url)" >&2
  tail -n 30 "$TMP/cp.log" "$TMP/gw.log" "$TMP/worker.log" 2>/dev/null || true
  return 1
}

echo "== building packaged amd64 binaries =="
python3 "$ROOT/deploy/package.py" build --version "$VERSION" --out "$TMP/pkg" --targets amd64 >/dev/null
tar -xzf "$TMP/pkg/$VERSION/mohawk-control-plane_${VERSION}_linux_amd64.tar.gz" -C "$TMP"
test -x "$TMP/bin/mohawk-control-plane" && test -x "$TMP/bin/mohawk-gateway"

echo "== starting mock worker ($MODEL) =="
python3 "$ROOT/deploy/mock-worker/main.py" --host 127.0.0.1 --port "$WORKER_PORT" --model "$MODEL" \
  >"$TMP/worker.log" 2>&1 &
WORKER_PID=$!
wait_for "http://127.0.0.1:$WORKER_PORT/health" "mock worker"

DIGEST="$(printf '%s' "$MODEL" | sha256sum | cut -d' ' -f1)"
cat >"$TMP/nodes.json" <<JSON
[{"schema":"mohawk.node_manifest","node_id":"w1","created_at":"2026-12-28T00:00:00Z","url":"http://127.0.0.1:$WORKER_PORT","capabilities":{"os":"linux","arch":"amd64","cpu_cores":4,"ram_bytes":8000000000,"transports":["ggml-rpc"],"max_model_bytes":1000001,"max_layers":100}}]
JSON
cat >"$TMP/models.json" <<JSON
[{"model_id":"$MODEL","model_digest":"sha256:$DIGEST","total_layers":1,"weight_bytes":100}]
JSON

echo "== starting control plane =="
CONTROL_PLANE_ADDR="127.0.0.1:$CP_PORT" "$TMP/bin/mohawk-control-plane" >"$TMP/cp.log" 2>&1 &
CP_PID=$!
wait_for "http://127.0.0.1:$CP_PORT/health" "control plane"
require_alive "control plane" "$CP_PID" "$TMP/cp.log"

echo "== starting Gateway =="
GATEWAY_ADDR="127.0.0.1:$GW_PORT" \
GATEWAY_API_KEYS="$API_KEY" \
GATEWAY_ADMIN_KEY="$ADMIN_KEY" \
GATEWAY_NODES_FILE="$TMP/nodes.json" \
GATEWAY_MODELS_FILE="$TMP/models.json" \
GATEWAY_AUDIT_LOG="$TMP/audit.jsonl" \
GATEWAY_CONTROL_PLANE_URL="http://127.0.0.1:$CP_PORT" \
GATEWAY_HEALTH_INTERVAL_MS=500 \
  "$TMP/bin/mohawk-gateway" >"$TMP/gw.log" 2>&1 &
GW_PID=$!
wait_for "http://127.0.0.1:$GW_PORT/ready" "Gateway"
require_alive "Gateway" "$GW_PID" "$TMP/gw.log"

# Assert the gateway we just started serves the packaged version, not a stale or
# foreign binary (e.g. one left over from a previous build).
GW_VERSION="$(curl -fsS -m 2 "http://127.0.0.1:$GW_PORT/version" 2>/dev/null \
  | python3 -c 'import json,sys; print(json.load(sys.stdin).get("version",""))' 2>/dev/null || true)"
if [ "$GW_VERSION" != "$VERSION" ]; then
  echo "FAIL: Gateway reports version '${GW_VERSION:-unreadable}', expected $VERSION from VERSION" >&2
  tail -n 30 "$TMP/gw.log" >&2 || true
  exit 1
fi

LIVE_ARGS=(--gateway-url "http://127.0.0.1:$GW_PORT" --api-key "$API_KEY" --model "$MODEL")
FAILURES=0
TOTAL_CHECKS=0
TOTAL_PASSED=0

run_sdk() {
  local name="$1"; shift
  local out status
  if ! out="$("$@")" 2>"$TMP/$name.err"; then
    echo "FAIL: $name CLI exited non-zero"
    printf '%s\n' "$out" | head -40
    cat "$TMP/$name.err" >&2
    FAILURES=$((FAILURES + 1))
    return 1
  fi
  local summary
  summary="$(printf '%s' "$out" | python3 -c '
import json, sys
d = json.load(sys.stdin)
checks = d.get("integration_checks", 0)
passed = d.get("integration_passed", 0)
failures = d.get("failures", [])
live = d.get("live", False)
ok = live and checks > 0 and passed == checks and not failures
status = "PASS" if ok else "FAIL"
print(status + "  " + str(d.get("sdk", "?")) + ": " + str(passed) + "/" + str(checks) + " integration checks")
for failure in failures[:5]:
    print("  - " + str(failure))
sys.exit(0 if ok else 1)
')"
  local code=$?
  echo "$summary"
  if [ "$code" -ne 0 ]; then
    FAILURES=$((FAILURES + 1))
    return 1
  fi
  TOTAL_CHECKS=$((TOTAL_CHECKS + $(printf '%s' "$out" | python3 -c 'import json,sys; print(json.load(sys.stdin).get("integration_checks",0))')))
  TOTAL_PASSED=$((TOTAL_PASSED + $(printf '%s' "$out" | python3 -c 'import json,sys; print(json.load(sys.stdin).get("integration_passed",0))')))
  return 0
}

echo "== running live SDK conformance =="
run_sdk python env PYTHONPATH="$ROOT/sdk/python${PYTHONPATH:+:$PYTHONPATH}" python3 -m mohawk_fabric.conformance_cli --repo-root "$ROOT" "${LIVE_ARGS[@]}" || true
run_sdk go bash -c "cd '$ROOT/sdk/go' && go run ./cmd/conformance --root '$ROOT' ${LIVE_ARGS[*]}" || true
run_sdk rust bash -c "cd '$ROOT/sdk/rust' && cargo run --offline --quiet --bin conformance -- --root '$ROOT' ${LIVE_ARGS[*]}" || true
run_sdk ts bash -c "cd '$ROOT/sdk/ts' && node test/conformance_cli.js ${LIVE_ARGS[*]}" || true

echo
if [ "$FAILURES" -ne 0 ]; then
  echo "LIVE SDK CONFORMANCE: FAIL ($FAILURES SDK failure(s))"
  exit 1
fi
echo "LIVE SDK CONFORMANCE: PASS ($TOTAL_PASSED/$TOTAL_CHECKS integration checks across 4 SDKs)"