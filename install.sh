#!/usr/bin/env bash
# Mohawk Fabric v1.0.0 — one-command Linux bootstrap (Apache-2.0 core).
#
#   ./install.sh                   build from source and install the control plane
#   ./install.sh --tarball FILE    install a prebuilt release tarball (no toolchain)
#   ./install.sh --release-url URL download and install a release tarball
#   ./install.sh --docker          build the image and run a container smoke test
#   ./install.sh --check           print environment status, change nothing
#   ./install.sh --rust            also build the Rust workspace (slow; no install)
#   ./install.sh --uninstall       remove the installed binary, share dir, unit
#
# Options:
#   --prefix DIR       install directory (default: /usr/local/bin when writable and
#                      running as root, otherwise ~/.local/bin)
#   --systemd          install a systemd unit (requires root)
#   --no-systemd       never install a unit (default)
#   --help             this text
#
# Design rules enforced here:
#   * no developer-local absolute paths (see the self-scan below)
#   * no model weights and no AGPL plugin code are ever downloaded or installed
#   * the control plane is the only server this installer starts
set -euo pipefail

SCRIPT_DIR=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)
VERSION=$(cat "$SCRIPT_DIR/VERSION" 2>/dev/null || echo "0.0.0")

PREFIX="${MF_PREFIX:-}"
TARBALL=""
RELEASE_URL=""
MODE="build"
BUILD_RUST=0
SYSTEMD=0
DO_UNINSTALL=0

info()  { printf '\033[1m==>\033[0m %s\n' "$*"; }
warn()  { printf 'warning: %s\n' "$*" >&2; }
die()   { printf 'error: %s\n' "$*" >&2; exit 1; }

usage() {
  sed -n '2,40p' "${BASH_SOURCE[0]}" | sed 's/^# \{0,1\}//'
}

while [ $# -gt 0 ]; do
  case "$1" in
    --prefix)      PREFIX="${2:?--prefix needs a directory}"; shift 2 ;;
    --prefix=*)    PREFIX="${1#*=}"; shift ;;
    --tarball)     TARBALL="${2:?--tarball needs a file}"; MODE="tarball"; shift 2 ;;
    --tarball=*)   TARBALL="${1#*=}"; MODE="tarball"; shift ;;
    --release-url) RELEASE_URL="${2:?--release-url needs a URL}"; MODE="tarball"; shift 2 ;;
    --release-url=*) RELEASE_URL="${1#*=}"; MODE="tarball"; shift ;;
    --build)       MODE="build"; shift ;;
    --rust)        BUILD_RUST=1; shift ;;
    --docker)      MODE="docker"; shift ;;
    --check)       MODE="check"; shift ;;
    --systemd)     SYSTEMD=1; shift ;;
    --no-systemd)  SYSTEMD=0; shift ;;
    --uninstall)   DO_UNINSTALL=1; shift ;;
    -h|--help)     usage; exit 0 ;;
    *)             die "unknown option: $1 (try --help)" ;;
  esac
done

# Guard against the exact failure mode this installer must not have: a
# hard-coded developer/machine path baked into the bootstrap. The patterns are
# assembled so the literals do not appear in this file (otherwise the self-scan
# would flag its own guard).
FORBIDDEN_HOME="/home/"'ryan'
FORBIDDEN_GHOST='~/Ghost''link'
FORBIDDEN_TMP='/tmp/flvenv''312'

scan_forbidden_paths() {
  local file
  for file in "$SCRIPT_DIR/install.sh" "$SCRIPT_DIR/Dockerfile" "$SCRIPT_DIR/deploy/package.py"; do
    [ -f "$file" ] || continue
    if grep -nE -e "$FORBIDDEN_HOME" -e "$FORBIDDEN_GHOST" -e "$FORBIDDEN_TMP" "$file" >/dev/null 2>&1; then
      die "forbidden author-local path found in $file"
    fi
  done
}

resolve_prefix() {
  if [ -z "$PREFIX" ]; then
    if [ "$(id -u)" -eq 0 ] && [ -w /usr/local/bin ]; then
      PREFIX=/usr/local/bin
    else
      PREFIX="$HOME/.local/bin"
    fi
  fi
  if [ ! -d "$PREFIX" ]; then
    if mkdir -p "$PREFIX" 2>/dev/null && [ -w "$PREFIX" ]; then
      :
    else
      die "install directory $PREFIX does not exist and is not writable by $(id -un); use --prefix or create it"
    fi
  fi
  [ -w "$PREFIX" ] || die "install directory $PREFIX is not writable by $(id -un)"
}

check_tools() {
  local missing=0 t
  for t in "$@"; do
    if ! command -v "$t" >/dev/null 2>&1; then
      warn "missing tool: $t"
      missing=1
    fi
  done
  return "$missing"
}

build_from_source() {
  local tmp bin
  scan_forbidden_paths
  command -v go >/dev/null 2>&1 || die "go toolchain not found in PATH (install Go 1.27+ from https://go.dev/dl/ or use --tarball/--release-url)"
  tmp=$(mktemp -d "${TMPDIR:-/tmp}/mohawk-install.XXXXXX")
  trap 'rm -rf "${tmp:-}"' EXIT

  info "building mohawk-control-plane $VERSION for linux/$(go env GOARCH) (CGO_ENABLED=0)"
  # Stamp the release version via a Go overlay so source builds report the same
  # version as release tarballs and images. The repository source is untouched.
  src="$SCRIPT_DIR/control-plane/main.go"
  stamped="$tmp/main.go"
  awk -v v="$VERSION" '/controlPlaneVersion[[:space:]]*=/ { printf "controlPlaneVersion = \"%s\"\n", v; next } { print }' "$src" >"$stamped"
  if ! grep -q "controlPlaneVersion = \"$VERSION\"" "$stamped"; then
    die "could not stamp version $VERSION into $src (controlPlaneVersion constant missing or changed)"
  fi
  printf '{"Replace":{"%s":"%s"}}\n' "$SCRIPT_DIR/control-plane/main.go" "$stamped" >"$tmp/overlay.json"
  (
    cd "$SCRIPT_DIR/control-plane"
    CGO_ENABLED=0 go build -overlay "$tmp/overlay.json" -trimpath -buildvcs=false -o "$tmp/mohawk-control-plane" .
  )

  # The Gateway ships with the control plane for v1.0.0 and is stamped with the
  # same version. It lives in the same module, so build it with an overlay on
  # internal/gateway/types.go (repository source untouched).
  if [ -f "$SCRIPT_DIR/control-plane/cmd/gateway/main.go" ]; then
    info "building mohawk-gateway $VERSION for linux/$(go env GOARCH) (CGO_ENABLED=0)"
    gsrc="$SCRIPT_DIR/control-plane/internal/gateway/types.go"
    gstamped="$tmp/types.go"
    awk -v v="$VERSION" '/^[[:space:]]*Version[[:space:]]*=/ { printf "Version = \"%s\"\n", v; next } { print }' "$gsrc" >"$gstamped"
    if ! grep -q "Version = \"$VERSION\"" "$gstamped"; then
      die "could not stamp version $VERSION into $gsrc (Version constant missing or changed)"
    fi
    printf '{"Replace":{"%s":"%s"}}\n' "$gsrc" "$gstamped" >"$tmp/gateway-overlay.json"
    (
      cd "$SCRIPT_DIR/control-plane"
      CGO_ENABLED=0 go build -overlay "$tmp/gateway-overlay.json" -trimpath -buildvcs=false -o "$tmp/mohawk-gateway" ./cmd/gateway
    )
    install_binary "$tmp/mohawk-gateway" mohawk-gateway
  else
    warn "control-plane/cmd/gateway not found; only the control plane will be installed"
  fi

  if [ "$BUILD_RUST" -eq 1 ]; then
    command -v cargo >/dev/null 2>&1 || die "cargo not found in PATH (needed for --rust)"
    info "building Rust workspace (release; no binary is installed by this step)"
    ( cd "$SCRIPT_DIR" && cargo build --release --workspace )
    info "Rust build outputs are under $SCRIPT_DIR/target/release; the engine binary (if present) is not installed here"
  fi

  install_binary "$tmp/mohawk-control-plane"
}

install_binary() {
  local src="$1" name="${2:-mohawk-control-plane}" share_dir
  resolve_prefix
  install -m 0755 "$src" "$PREFIX/$name"
  info "installed $PREFIX/$name"

  share_dir="$PREFIX/share/mohawk-fabric-$VERSION"
  install -d "$share_dir"
  local f
  for f in LICENSE NOTICE THIRD_PARTY_NOTICES.md VERSION; do
    if [ -f "$SCRIPT_DIR/$f" ]; then
      install -m 0644 "$SCRIPT_DIR/$f" "$share_dir/$f"
    fi
  done
  info "licenses and version copied to $share_dir"

  if [ "$SYSTEMD" -eq 1 ]; then
    install_systemd_unit
  fi
}

install_tarball() {
  local tmp bin url="${RELEASE_URL:-}"
  scan_forbidden_paths
  if [ -z "$url" ] && [ -z "$TARBALL" ]; then
    die "no tarball specified (use --tarball FILE or --release-url URL)"
  fi
  tmp=$(mktemp -d "${TMPDIR:-/tmp}/mohawk-install.XXXXXX")
  trap 'rm -rf "${tmp:-}"' EXIT
  if [ -n "$url" ]; then
    command -v curl >/dev/null 2>&1 || die "curl not found in PATH (needed for --release-url)"
    info "downloading $url"
    curl -fsSL "$url" -o "$tmp/release.tar.gz" || die "download failed: $url"
    TARBALL="$tmp/release.tar.gz"
  fi
  [ -f "$TARBALL" ] || die "tarball not found: $TARBALL"

  if [ -f "$TARBALL.sha256" ]; then
    info "verifying sha256 for $(basename "$TARBALL")"
    ( cd "$(dirname "$TARBALL")" && sha256sum -c "$(basename "$TARBALL").sha256" ) \
      || die "checksum verification failed for $TARBALL"
  fi

  case "$TARBALL" in
    *_linux_arm64.tar.gz)
      case "$(uname -m)" in
        x86_64|amd64) die "tarball is linux/arm64 but the host is $(uname -m); use the amd64 tarball or run on arm64" ;;
      esac
      ;;
    *_linux_amd64.tar.gz)
      case "$(uname -m)" in
        aarch64|arm64) die "tarball is linux/amd64 but the host is $(uname -m); use the arm64 tarball or run on amd64" ;;
      esac
      ;;
  esac

  tar -xzf "$TARBALL" -C "$tmp"
  bin=$(find "$tmp" -type f -name mohawk-control-plane | head -n 1)
  [ -n "$bin" ] || die "tarball does not contain bin/mohawk-control-plane"
  gwbin=$(find "$tmp" -type f -name mohawk-gateway | head -n 1)
  install_binary "$bin"
  if [ -n "$gwbin" ]; then
    install_binary "$gwbin" mohawk-gateway
  fi
}

install_systemd_unit() {
  [ "$(id -u)" -eq 0 ] || die "--systemd requires root"
  local unit=/etc/systemd/system/mohawk-control-plane.service
  install -d /etc/systemd/system
  cat >"$unit" <<EOF
[Unit]
Description=Mohawk Fabric control plane (Apache-2.0)
Documentation=https://github.com/rwilliamspbg-ops/Mohawk-Fabric
After=network-online.target
Wants=network-online.target

[Service]
Type=simple
Environment=CONTROL_PLANE_ADDR=0.0.0.0:8080
ExecStart=$PREFIX/mohawk-control-plane
Restart=on-failure
RestartSec=2
NoNewPrivileges=true
ProtectSystem=strict
ProtectHome=true
PrivateTmp=true

[Install]
WantedBy=multi-user.target
EOF
  info "installed $unit"
  if command -v systemctl >/dev/null 2>&1; then
    systemctl daemon-reload
    info "enable with: systemctl enable --now mohawk-control-plane"
  fi
}

uninstall() {
  local share_dir
  resolve_prefix
  rm -f "$PREFIX/mohawk-control-plane"
  rm -f "$PREFIX/mohawk-gateway"
  rm -rf "$PREFIX/share/mohawk-fabric-$VERSION"
  if [ -f /etc/systemd/system/mohawk-control-plane.service ]; then
    systemctl disable --now mohawk-control-plane 2>/dev/null || true
    rm -f /etc/systemd/system/mohawk-control-plane.service
    systemctl daemon-reload 2>/dev/null || true
  fi
  info "uninstalled from $PREFIX"
}

run_container_smoke() {
  command -v docker >/dev/null 2>&1 || die "docker not found in PATH"
  local image="mohawk-fabric-control-plane:$VERSION" cid port=18080 i
  info "building image $image (no model weights, no AGPL plugin)"
  docker build -t "$image" -f "$SCRIPT_DIR/Dockerfile" "$SCRIPT_DIR"
  cid=$(docker run -d --name "mf-smoke-$$" -p "127.0.0.1:${port}:8080" \
        -e CONTROL_PLANE_ADDR=0.0.0.0:8080 "$image")
  trap 'docker rm -f "$cid" >/dev/null 2>&1 || true' EXIT

  info "waiting for /health"
  for i in $(seq 1 30); do
    if curl -fsS "http://127.0.0.1:${port}/health" >/dev/null 2>&1; then
      break
    fi
    sleep 1
    if [ "$i" -eq 30 ]; then
      docker logs "$cid" >&2 || true
      die "container did not become healthy"
    fi
  done

  info "GET /health"
  curl -fsS "http://127.0.0.1:${port}/health"
  printf '\n'
  info "GET /version"
  curl -fsS "http://127.0.0.1:${port}/version"
  printf '\n'
  info "container health: $(docker inspect --format '{{.State.Health.Status}}' "$cid" 2>/dev/null || echo 'no HEALTHCHECK')"
  info "smoke test passed"
}

do_check() {
  scan_forbidden_paths
  info "Mohawk Fabric bootstrap check"
  printf '  version:      %s\n' "$VERSION"
  printf '  kernel:       %s\n' "$(uname -srm)"
  printf '  arch:         %s\n' "$(uname -m)"
  printf '  user:         %s\n' "$(id -un)"
  printf '  go:           %s\n' "$(command -v go >/dev/null 2>&1 && go version || echo 'not found')"
  printf '  cargo:        %s\n' "$(command -v cargo >/dev/null 2>&1 && cargo --version || echo 'not found')"
  printf '  docker:       %s\n' "$(command -v docker >/dev/null 2>&1 && docker --version || echo 'not found')"
  printf '  prefix:       %s\n' "${PREFIX:-<default: /usr/local/bin or ~/.local/bin>}"
  if [ -n "${MF_PREFIX:-}" ]; then
    printf '  MF_PREFIX:    %s\n' "$MF_PREFIX"
  fi
  if [ -n "$TARBALL" ]; then
    [ -f "$TARBALL" ] || die "tarball not found: $TARBALL"
    printf '  tarball:      %s (%s bytes)\n' "$TARBALL" "$(stat -c %s "$TARBALL")"
  fi
  info "no author-local paths, model weights, or AGPL plugin files are referenced"
  printf 'check passed\n'
}

if [ "$DO_UNINSTALL" -eq 1 ]; then
  MODE="uninstall"
fi

case "$MODE" in
  check)   do_check ;;
  uninstall)
    scan_forbidden_paths
    uninstall
    ;;
  docker)  run_container_smoke ;;
  tarball) install_tarball ;;
  build)   build_from_source ;;
esac

if [ "$MODE" != "check" ] && [ "$MODE" != "docker" ] && [ "$MODE" != "uninstall" ]; then
  cat <<EOF

Next steps:
  export PATH="$PREFIX:\$PATH"
  CONTROL_PLANE_ADDR=127.0.0.1:8080 mohawk-control-plane
  curl -fsS http://127.0.0.1:8080/health
  curl -fsS http://127.0.0.1:8080/version

Workers are external llama.cpp/ggml-rpc servers or the bundled demo mock
worker; they are not installed or bundled by this script. See
docs/PACKAGING_DEPENDENCIES.md and docs/PHASE5_INSTALL.md.
EOF
fi