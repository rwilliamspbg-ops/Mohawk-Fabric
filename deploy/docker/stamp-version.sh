#!/bin/sh
# Stamp the release version into the control-plane and (with --gateway) the
# Gateway version constants. Used by the Docker build and by packaging so images
# and tarballs report the same version as release/1.0.0/VERSION. The repository
# source is never modified (build copy only).
#
#   stamp-version.sh VERSION main.go
#   stamp-version.sh --gateway VERSION internal/gateway/types.go
set -eu

version=""
file=""
gateway=0
while [ $# -gt 0 ]; do
  case "$1" in
    --gateway) gateway=1 ;;
    *)
      if [ -z "$version" ]; then
        version="$1"
      elif [ -z "$file" ]; then
        file="$1"
      fi
      ;;
  esac
  shift
done

if [ -z "$version" ] || [ -z "$file" ]; then
  echo "usage: stamp-version.sh [--gateway] VERSION FILE" >&2
  exit 2
fi

if [ "$gateway" -eq 1 ]; then
  # internal/gateway/types.go: Version = "1.0.0" (ContractVer is a separate const)
  if ! grep -qE '^[[:space:]]*Version[[:space:]]*=' "$file"; then
    echo "error: Version const not found in $file" >&2
    exit 1
  fi
  tmp="${file}.mf-tmp"
  awk -v v="$version" '
    /^[[:space:]]*Version[[:space:]]*=/ { printf "Version = \"%s\"\n", v; next }
    { print }
  ' "$file" >"$tmp"
  mv "$tmp" "$file"
  if ! grep -q "Version = \"${version}\"" "$file"; then
    echo "error: version stamp failed in $file" >&2
    exit 1
  fi
  echo "stamped Version=$version in $file"
else
  # control-plane/main.go: controlPlaneVersion = "0.1.0"
  if ! grep -q 'controlPlaneVersion' "$file"; then
    echo "error: controlPlaneVersion not found in $file" >&2
    exit 1
  fi

  tmp="${file}.mf-tmp"
  awk -v v="$version" '
    /^[[:space:]]*controlPlaneVersion[[:space:]]*=/ { printf "controlPlaneVersion = \"%s\"\n", v; next }
    { print }
  ' "$file" >"$tmp"
  mv "$tmp" "$file"

  if ! grep -q "controlPlaneVersion = \"${version}\"" "$file"; then
    echo "error: version stamp failed in $file" >&2
    exit 1
  fi

  echo "stamped controlPlaneVersion=$version in $file"
fi