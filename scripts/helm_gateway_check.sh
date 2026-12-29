#!/usr/bin/env bash
# Helm Gateway coverage: render the default (no Gateway) and enabled
# (Gateway + Secret + registration Job) charts and assert the Gateway config.
#
# Exit 0: coverage passes. Exit 2: helm missing or unusable (loud failure;
# there is no silent SKIP/exit 77). Exit 1: failure.
#
# MF_ALLOW_MISSING_HELM_CHECK=1 is an explicit, printed opt-out for an
# environment that intentionally has no Helm; it is not the default.
set -euo pipefail

CHART="${CHART:-deploy/helm/mohawk-fabric}"
RELEASE="${RELEASE:-mohawk}"
NAMESPACE="${NAMESPACE:-mohawk-fabric}"

if ! command -v helm >/dev/null 2>&1; then
  if [ "${MF_ALLOW_MISSING_HELM_CHECK:-0}" = "1" ]; then
    echo "WARNING: helm not found on PATH; Helm Gateway coverage SKIPPED by explicit MF_ALLOW_MISSING_HELM_CHECK=1" >&2
    echo "WARNING: this is an explicit opt-out, not an automatic skip." >&2
    echo "Install Helm 3.13+ (https://helm.sh/docs/intro/install/) or add it to PATH, then re-run: make helm-gateway-check" >&2
    exit 0
  fi
  echo "ERROR: helm not found on PATH; cannot run Helm Gateway coverage." >&2
  echo "Install Helm 3.13+ (https://helm.sh/docs/intro/install/) or add it to PATH, then re-run: make helm-gateway-check" >&2
  echo "If Helm is installed but not on PATH, export its directory, e.g. PATH=/tmp/helmbin:\$PATH" >&2
  echo "To intentionally skip this check in an environment without Helm:" >&2
  echo "  MF_ALLOW_MISSING_HELM_CHECK=1 make helm-gateway-check" >&2
  exit 2
fi

if ! helm version >/dev/null 2>&1; then
  echo "ERROR: helm found on PATH but 'helm version' failed; is it a usable Helm 3 binary?" >&2
  exit 2
fi
echo "helm: $(helm version --short 2>/dev/null || helm version)"

tmp="$(mktemp -d)"
trap 'rm -rf "$tmp"' EXIT

fail() { echo "FAIL: $*" >&2; exit 1; }
pass() { echo "PASS: $*"; }

helm template "$RELEASE" "$CHART" --namespace "$NAMESPACE" > "$tmp/default.yaml" \
  || fail "helm template (default) failed"
helm template "$RELEASE" "$CHART" --namespace "$NAMESPACE" --set gateway.enabled=true > "$tmp/enabled.yaml" \
  || fail "helm template (gateway.enabled=true) failed"

EXPECTED_VERSION="$(awk '/^appVersion:/{gsub(/["[:space:]]/, "", $2); print $2; exit}' "$CHART/Chart.yaml")"
[ -n "$EXPECTED_VERSION" ] || fail "could not determine appVersion from $CHART/Chart.yaml"

# Default: control plane + workers only; no Gateway resources.
default_deployments=$(grep -c '^kind: Deployment' "$tmp/default.yaml" || true)
default_services=$(grep -c '^kind: Service' "$tmp/default.yaml" || true)
default_jobs=$(grep -c '^kind: Job' "$tmp/default.yaml" || true)
[ "$default_deployments" = "2" ] || fail "default render should have 2 Deployments (got $default_deployments)"
[ "$default_services" = "2" ] || fail "default render should have 2 Services (got $default_services)"
[ "$default_jobs" = "0" ] || fail "default render should have 0 Jobs (got $default_jobs)"
if grep -q 'app.kubernetes.io/name: mohawk-gateway' "$tmp/default.yaml"; then
  fail "default render must not include the Gateway"
fi
pass "default render: 2 Deployments, 2 Services, 0 Jobs, no Gateway"

# Enabled: Gateway Deployment + Service + Secret + registration Job.
enabled_deployments=$(grep -c '^kind: Deployment' "$tmp/enabled.yaml" || true)
enabled_services=$(grep -c '^kind: Service' "$tmp/enabled.yaml" || true)
enabled_jobs=$(grep -c '^kind: Job' "$tmp/enabled.yaml" || true)
enabled_secrets=$(grep -c '^kind: Secret' "$tmp/enabled.yaml" || true)
[ "$enabled_deployments" = "3" ] || fail "enabled render should have 3 Deployments (got $enabled_deployments)"
[ "$enabled_services" = "3" ] || fail "enabled render should have 3 Services (got $enabled_services)"
[ "$enabled_jobs" = "1" ] || fail "enabled render should have 1 Job (got $enabled_jobs)"
[ "$enabled_secrets" = "1" ] || fail "enabled render should have 1 Secret (got $enabled_secrets)"
pass "enabled render: 3 Deployments, 3 Services, 1 Job, 1 Secret"

grep -q 'app.kubernetes.io/name: mohawk-gateway' "$tmp/enabled.yaml" \
  || fail "enabled render missing the Gateway Deployment/Service"
grep -q "image: 'mohawk-fabric-control-plane:${EXPECTED_VERSION}'" "$tmp/enabled.yaml" \
  || fail "enabled render Gateway image is not the core image ${EXPECTED_VERSION}"
grep -q 'name: MF_SERVICE' "$tmp/enabled.yaml" && grep -q 'value: gateway' "$tmp/enabled.yaml" \
  || fail "enabled render missing MF_SERVICE=gateway"
grep -q 'name: GATEWAY_ADDR' "$tmp/enabled.yaml" && grep -q 'value: "0.0.0.0:8000"' "$tmp/enabled.yaml" \
  || fail "enabled render missing GATEWAY_ADDR=0.0.0.0:8000"
grep -q 'name: GATEWAY_CONTROL_PLANE_URL' "$tmp/enabled.yaml" \
  && grep -q 'http://.*-control-plane:8080' "$tmp/enabled.yaml" \
  || fail "enabled render missing GATEWAY_CONTROL_PLANE_URL to the control plane"
grep -q 'name: GATEWAY_API_KEYS' "$tmp/enabled.yaml" && grep -q 'key: api_key' "$tmp/enabled.yaml" \
  && grep -q 'name: GATEWAY_ADMIN_KEY' "$tmp/enabled.yaml" && grep -q 'key: admin_key' "$tmp/enabled.yaml" \
  || fail "enabled render missing Gateway API/admin key secret refs"
grep -q 'path: /ready' "$tmp/enabled.yaml" || fail "enabled render missing Gateway /ready readiness probe"
grep -q 'path: /health' "$tmp/enabled.yaml" || fail "enabled render missing Gateway /health liveness probe"
grep -q 'name: http' "$tmp/enabled.yaml" && grep -q 'containerPort: 8000' "$tmp/enabled.yaml" \
  || fail "enabled render missing Gateway :8000 container port"
grep -q 'port: 8000' "$tmp/enabled.yaml" && grep -q 'targetPort: 8000' "$tmp/enabled.yaml" \
  || fail "enabled render missing Gateway Service :8000 target port"
grep -q 'api_key: "replace-me-with-a-long-client-key-0001"' "$tmp/enabled.yaml" \
  && grep -q 'admin_key: "replace-me-with-an-admin-key-0002"' "$tmp/enabled.yaml" \
  || fail "enabled render missing the gateway secret keys"
grep -q 'name: GATEWAY_URL' "$tmp/enabled.yaml" && grep -q 'http://.*-gateway:8000' "$tmp/enabled.yaml" \
  && grep -q 'name: WORKER_URL' "$tmp/enabled.yaml" && grep -q 'http://.*-workers:9000' "$tmp/enabled.yaml" \
  || fail "enabled render missing registration Job Gateway/worker URLs"
grep -q '/api/nodes' "$tmp/enabled.yaml" && grep -q '/api/models' "$tmp/enabled.yaml" \
  || fail "enabled render registration Job missing /api/nodes or /api/models"
grep -q 'app.kubernetes.io/name: mohawk-register-worker' "$tmp/enabled.yaml" \
  || fail "enabled render missing the registration Job"
pass "enabled Gateway: core image, MF_SERVICE=gateway, :8000, CP URL, secret refs, /ready+/health, registration Job"

echo "PASS: Helm Gateway coverage (default 2/2, enabled 3/3 + Secret/Job)"