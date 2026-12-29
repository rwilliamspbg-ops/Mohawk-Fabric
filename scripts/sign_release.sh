#!/usr/bin/env bash
# Sign and verify a Mohawk Fabric release bundle.
#
# Default is a DRY RUN with a fresh ephemeral key: it exercises the full
# hash -> sign -> verify -> publish-shaped-output path, writes only public
# cert/signature files, and deletes the private key. Real publication requires
# --key (a persistent PEM private key) and refuses to use an ephemeral key,
# because an ephemeral signature cannot be verified by consumers.
#
# Cosign is not used by this script: the cosign builds available here (v2.4.1
# and v3.1.7) reject local PEM keys with "unsupported pem type" and expect a
# KMS/signing-config/OIDC flow. Use cosign separately in an OIDC/KMS pipeline,
# or use this script's openssl path for offline, reproducible dry runs.
#
# Usage:
#   scripts/sign_release.sh [--dry-run|--publish] [--artifacts DIR] [--out DIR]
#                          [--key FILE] [--cert FILE] [--force] [--keep]
#   scripts/sign_release.sh --verify-only DIR
#
# VERSION defaults to the VERSION file in --artifacts (or the repo root);
# set VERSION explicitly to override.
#
# Outputs (public only; no private key):
#   SHA256SUMS, SHA256SUMS.sig, manifest.json, manifest.json.sig,
#   signing.crt, plus the signed artifacts.
set -euo pipefail

MODE="dry-run"
ARTIFACTS_DIR="dist"
OUT_DIR="build/security/release-dryrun"
KEY_FILE=""
CERT_FILE=""
VERIFY_ONLY=""
FORCE=0
KEEP=0
VERSION_WAS_SET=0
if [[ -n "${VERSION:-}" ]]; then
  VERSION_WAS_SET=1
fi
VERSION="${VERSION:-0.1.0}"
COMMIT="${COMMIT:-}"

usage() {
  sed -n '2,24p' "$0"
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    --dry-run) MODE="dry-run"; shift ;;
    --publish|--real) MODE="publish"; shift ;;
    --verify-only) VERIFY_ONLY="$2"; shift 2 ;;
    --artifacts) ARTIFACTS_DIR="$2"; shift 2 ;;
    --out) OUT_DIR="$2"; shift 2 ;;
    --key) KEY_FILE="$2"; shift 2 ;;
    --cert) CERT_FILE="$2"; shift 2 ;;
    --force) FORCE=1; shift ;;
    --keep) KEEP=1; shift ;;
    -h|--help) usage; exit 0 ;;
    *) echo "unknown option: $1" >&2; exit 2 ;;
  esac
done

# Default the manifest version to the release being signed, not a hardcoded
# value: prefer --artifacts/VERSION, then the repo VERSION file.
if [[ "$VERSION_WAS_SET" == "0" ]]; then
  for version_file in "$ARTIFACTS_DIR/VERSION" \
      "$(cd "$(dirname "$0")/.." && pwd)/VERSION"; do
    if [[ -f "$version_file" ]]; then
      candidate="$(tr -d '[:space:]' < "$version_file")"
      if [[ -n "$candidate" ]]; then
        VERSION="$candidate"
        break
      fi
    fi
  done
fi

if [[ -z "$COMMIT" ]]; then
  COMMIT="$(git rev-parse HEAD 2>/dev/null || echo unknown)"
fi

STAGE="$(mktemp -d "${TMPDIR:-/tmp}/mohawk-release.XXXXXX")"
cleanup() {
  if [[ "$KEEP" == "1" ]]; then
    echo "kept temporary workdir: $STAGE (contains a private key; delete it securely)" >&2
  else
    rm -rf "$STAGE"
  fi
}
trap cleanup EXIT

umask 077

verify_bundle() {
  local dir
  dir="$(cd "$1" && pwd)"
  local pub
  pub="$(mktemp "${TMPDIR:-/tmp}/mohawk-pub.XXXXXX.pem")"
  # shellcheck disable=SC2064
  trap "rm -f '$pub'" RETURN
  openssl x509 -in "$dir/signing.crt" -pubkey -noout > "$pub"

  (
    cd "$dir"
    sha256sum -c SHA256SUMS >/dev/null
    openssl dgst -sha256 -verify "$pub" -signature SHA256SUMS.sig SHA256SUMS >/dev/null
    openssl dgst -sha256 -verify "$pub" -signature manifest.json.sig manifest.json >/dev/null
    python3 - "$dir" <<'PY'
import hashlib
import json
import pathlib
import sys

root = pathlib.Path(sys.argv[1])
manifest = json.loads((root / "manifest.json").read_text())
sums = {}
for line in (root / "SHA256SUMS").read_text().splitlines():
    digest, name = line.split(None, 1)
    sums[name.strip()] = digest

if manifest.get("sha256sums_sha256") != hashlib.sha256((root / "SHA256SUMS").read_bytes()).hexdigest():
    raise SystemExit("manifest SHA256SUMS digest mismatch")
if manifest.get("signing_cert_sha256") != hashlib.sha256((root / "signing.crt").read_bytes()).hexdigest():
    raise SystemExit("manifest signing.crt digest mismatch")
if manifest.get("artifact_count") != len(manifest.get("artifacts", [])):
    raise SystemExit("manifest artifact_count mismatch")
for artifact in manifest["artifacts"]:
    name = artifact["name"]
    if sums.get(name) != artifact["sha256"]:
        raise SystemExit(f"manifest digest mismatch for {name}")
    if hashlib.sha256((root / name).read_bytes()).hexdigest() != artifact["sha256"]:
        raise SystemExit(f"artifact digest mismatch for {name}")
print(f"manifest ok: {manifest['artifact_count']} artifacts, version {manifest['version']}")
PY
  )
}

if [[ -n "$VERIFY_ONLY" ]]; then
  [[ -d "$VERIFY_ONLY" ]] || { echo "error: not a directory: $VERIFY_ONLY" >&2; exit 2; }
  for f in SHA256SUMS SHA256SUMS.sig manifest.json manifest.json.sig signing.crt; do
    [[ -s "$VERIFY_ONLY/$f" ]] || { echo "error: missing $VERIFY_ONLY/$f" >&2; exit 2; }
  done
  verify_bundle "$VERIFY_ONLY"
  echo "VERIFY OK: $VERIFY_ONLY"
  exit 0
fi

collect_artifacts() {
  local dir="$1"
  [[ -d "$dir" ]] || return 1
  local found=0
  while IFS= read -r -d '' f; do
    [[ -f "$f" ]] || continue
    # Do not sign/ checksum the previous bundle's generated metadata; it is
    # regenerated below and would be self-referential.
    case "$(basename "$f")" in
      SHA256SUMS|SHA256SUMS.sig|manifest.json|manifest.json.sig|signing.crt) continue ;;
    esac
    cp "$f" "$STAGE/stage/$(basename "$f")"
    found=$((found + 1))
  done < <(find "$dir" -maxdepth 1 -type f -print0 | sort -z)
  [[ "$found" -gt 0 ]]
}

mkdir -p "$STAGE/stage"
SMOKE=0
if collect_artifacts "$ARTIFACTS_DIR"; then
  :
else
  if [[ "$MODE" == "publish" ]]; then
    echo "error: no artifacts in $ARTIFACTS_DIR; real signing requires release artifacts" >&2
    exit 2
  fi
  echo "no artifacts in $ARTIFACTS_DIR; using a smoke bundle for the dry run"
  echo "Mohawk Fabric release smoke artifact" > "$STAGE/stage/mohawk-fabric-smoke.txt"
  if [[ -f build/sbom/mohawk-fabric-core.cdx.json ]]; then
    cp build/sbom/mohawk-fabric-core.cdx.json "$STAGE/stage/"
  fi
  SMOKE=1
fi

if [[ "$MODE" == "publish" && -z "$KEY_FILE" ]]; then
  echo "error: real signing requires --key FILE; refusing an ephemeral key for publication" >&2
  exit 2
fi

if [[ -z "$KEY_FILE" ]]; then
  openssl genpkey -algorithm EC -pkeyopt ec_paramgen_curve:P-256 -out "$STAGE/signing.key" 2>/dev/null
  KEY_FILE="$STAGE/signing.key"
fi

if [[ -z "$CERT_FILE" ]]; then
  openssl req -new -x509 -key "$KEY_FILE" -out "$STAGE/signing.crt" -days 2 -sha256 \
    -subj "/CN=Mohawk Fabric release signer/O=Mohawk Fabric" 2>/dev/null
  CERT_FILE="$STAGE/signing.crt"
fi

# The certificate is public and is included in the checksum manifest so the
# exact signer used for this release is covered by the signed checksums.
cp "$CERT_FILE" "$STAGE/stage/signing.crt"

(
  cd "$STAGE/stage"
  sha256sum -- * > SHA256SUMS
)

MANIFEST_VERSION="$VERSION" MANIFEST_COMMIT="$COMMIT" MANIFEST_SMOKE="$SMOKE" \
MANIFEST_MODE="$MODE" \
python3 - "$STAGE/stage" <<'PY'
import datetime
import hashlib
import json
import os
import pathlib
import subprocess
import sys

stage = pathlib.Path(sys.argv[1])
sums = {}
for line in (stage / "SHA256SUMS").read_text().splitlines():
    digest, name = line.split(None, 1)
    sums[name.strip()] = digest

cert = stage / "signing.crt"
fingerprint = subprocess.check_output(
    ["openssl", "x509", "-in", str(cert), "-noout", "-fingerprint", "-sha256"],
    text=True,
).strip().split("=", 1)[-1]

artifacts = [
    {"name": name, "sha256": sums[name], "size": (stage / name).stat().st_size}
    for name in sorted(sums)
]
manifest = {
    "schema": "mohawk-fabric-release-manifest/v1",
    "version": os.environ["MANIFEST_VERSION"],
    "commit": os.environ["MANIFEST_COMMIT"],
    "mode": os.environ["MANIFEST_MODE"],
    "smoke_bundle": os.environ["MANIFEST_SMOKE"] == "1",
    "tool": "openssl",
    "created_utc": datetime.datetime.now(datetime.timezone.utc).isoformat(),
    "artifact_count": len(artifacts),
    "sha256sums_sha256": hashlib.sha256((stage / "SHA256SUMS").read_bytes()).hexdigest(),
    "signing_cert_sha256": hashlib.sha256(cert.read_bytes()).hexdigest(),
    "signing_cert_fingerprint": fingerprint,
    "artifacts": artifacts,
}
(stage / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n")
PY

sign_file() {
  local file="$1"
  openssl dgst -sha256 -sign "$KEY_FILE" -out "$file.sig" "$file"
}

sign_file "$STAGE/stage/SHA256SUMS"
sign_file "$STAGE/stage/manifest.json"
verify_bundle "$STAGE/stage"

if [[ -d "$OUT_DIR" && "$FORCE" != "1" ]]; then
  echo "error: $OUT_DIR exists; pass --force to replace it" >&2
  exit 2
fi
rm -rf "$OUT_DIR"
mkdir -p "$OUT_DIR"
cp -a "$STAGE/stage/." "$OUT_DIR/"
chmod 0755 "$OUT_DIR"
find "$OUT_DIR" -maxdepth 1 -type f -exec chmod 0644 {} +

verify_bundle "$OUT_DIR"
if grep -RIl "PRIVATE KEY" "$OUT_DIR" >/dev/null 2>&1; then
  echo "error: private key material found in $OUT_DIR" >&2
  exit 1
fi

FP="$(openssl x509 -in "$CERT_FILE" -noout -fingerprint -sha256 | cut -d= -f2)"
COUNT="$(python3 -c 'import json,sys; print(json.load(open(sys.argv[1]))["artifact_count"])' "$OUT_DIR/manifest.json")"
if [[ "$MODE" == "dry-run" ]]; then
  echo "SIGNING OK (dry-run, ephemeral key, openssl)"
  echo "  artifacts: $COUNT"
  echo "  version:   $VERSION ($COMMIT)"
  echo "  key fingerprint: $FP"
  echo "  output:    $OUT_DIR (public cert/signatures only; private key removed)"
  echo "  not for publication: re-sign with a pinned release key or a cosign/OIDC/KMS flow before tagging."
else
  echo "SIGNING OK (publish, persistent key, openssl)"
  echo "  artifacts: $COUNT"
  echo "  version:   $VERSION ($COMMIT)"
  echo "  key fingerprint: $FP"
  echo "  output:    $OUT_DIR"
  echo "  Verify with: scripts/sign_release.sh --verify-only $OUT_DIR"
  echo "  Keep the private key in the release secret store; never commit it."
fi