#!/usr/bin/env sh
# Mohawk Fabric container entrypoint.
# Default service is the control plane on :8080. If a Gateway binary was built
# into the image and MF_SERVICE=gateway, run that instead on :8000.
set -eu

SERVICE="${MF_SERVICE:-control-plane}"
CONTROL_PLANE_ADDR="${CONTROL_PLANE_ADDR:-0.0.0.0:8080}"
GATEWAY_ADDR="${GATEWAY_ADDR:-0.0.0.0:8000}"
VERSION="${MF_VERSION:-1.0.0}"

case "$SERVICE" in
  control-plane)
    export CONTROL_PLANE_ADDR
    exec /usr/local/bin/mohawk-control-plane
    ;;
  gateway)
    if [ -x /usr/local/bin/mohawk-gateway ]; then
      export GATEWAY_ADDR
      exec /usr/local/bin/mohawk-gateway
    fi
    echo "error: MF_SERVICE=gateway but /usr/local/bin/mohawk-gateway was not built" >&2
    echo "hint: rebuild with the Gateway module present, or use MF_SERVICE=control-plane" >&2
    exit 1
    ;;
  *)
    echo "error: unknown MF_SERVICE=$SERVICE (expected control-plane or gateway)" >&2
    exit 1
    ;;
esac