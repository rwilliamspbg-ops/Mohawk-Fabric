# syntax=docker/dockerfile:1
# Mohawk Fabric v1.0.0 — Apache-2.0 core image (control plane + Gateway).
#
#   docker build -t mohawk-fabric-control-plane:1.0.0 .
#   docker run --rm -p 8080:8080 mohawk-fabric-control-plane:1.0.0
#   docker run --rm -p 8000:8000 -e MF_SERVICE=gateway \
#     -e GATEWAY_API_KEYS=... -e GATEWAY_CONTROL_PLANE_URL=http://host:8080 \
#     mohawk-fabric-control-plane:1.0.0
#
# The image contains the Go control plane and the OpenAI-compatible Gateway
# (:8000), selected with MF_SERVICE. Inference workers are external
# llama.cpp/ggml-rpc servers (or the demo mock worker); no model weights, no
# AGPL AF_XDP plugin code, and no author-local paths are baked in.

ARG GO_IMAGE=golang:1.27.2-bookworm
ARG RUNTIME_IMAGE=debian:bookworm-slim
ARG MF_VERSION=1.0.0

FROM ${GO_IMAGE} AS build
ARG MF_VERSION=1.0.0
WORKDIR /src
COPY . /src
COPY deploy/docker/stamp-version.sh /usr/local/bin/stamp-version.sh

RUN set -eux; \
    mkdir -p /out; \
    test -f /src/control-plane/go.mod; \
    cd /src/control-plane; \
    /usr/local/bin/stamp-version.sh "${MF_VERSION}" main.go; \
    CGO_ENABLED=0 go build -trimpath -buildvcs=false -o /out/mohawk-control-plane .; \
    if [ -f /src/control-plane/cmd/gateway/main.go ]; then \
      /usr/local/bin/stamp-version.sh --gateway "${MF_VERSION}" internal/gateway/types.go; \
      CGO_ENABLED=0 go build -trimpath -buildvcs=false -o /out/mohawk-gateway ./cmd/gateway; \
      test -f /out/mohawk-gateway; \
    else \
      echo "error: control-plane/cmd/gateway not found (the Gateway is required for v1.0.0)" >&2; \
      exit 1; \
    fi

FROM ${RUNTIME_IMAGE} AS runtime
ARG MF_VERSION=1.0.0
RUN set -eux; \
    apt-get update; \
    apt-get install -y --no-install-recommends ca-certificates curl; \
    rm -rf /var/lib/apt/lists/*; \
    useradd --system --create-home --uid 10001 --shell /usr/sbin/nologin mohawk
COPY --from=build /out/ /usr/local/bin/
COPY deploy/docker/docker-entrypoint.sh /usr/local/bin/docker-entrypoint.sh
RUN chmod 0755 /usr/local/bin/docker-entrypoint.sh
ENV CONTROL_PLANE_ADDR=0.0.0.0:8080 \
    MF_SERVICE=control-plane \
    MF_VERSION=${MF_VERSION}
EXPOSE 8080 8000
USER mohawk
HEALTHCHECK --interval=10s --timeout=3s --start-period=5s --retries=3 \
  CMD curl -fsS http://127.0.0.1:8080/health >/dev/null 2>&1 || curl -fsS http://127.0.0.1:8000/health >/dev/null 2>&1
ENTRYPOINT ["/usr/local/bin/docker-entrypoint.sh"]

# ---- smoke target: same runtime plus curl already present, for CI/logs ----
FROM runtime AS smoke