#!/usr/bin/env bash
# Generate a local mTLS PKI for Mohawk Fabric Gateway/control-plane/worker lab
# and CI smoke tests. The CA key is sensitive: keep it mode 0600, do not
# commit it, and treat this as a lab/ops PKI rather than a production CA.
#
# Usage:
#   scripts/gen_certs.sh [--out DIR] [--days N] [--ca-days N] [--check]
#
# Outputs (default security/certs, gitignored):
#   ca.key, ca.crt
#   gateway.key, gateway.crt   (serverAuth, DNS:gateway/localhost + 127.0.0.1)
#   worker.key, worker.crt     (serverAuth, DNS:worker/localhost + 127.0.0.1)
#   client.key, client.crt     (clientAuth, CN=mohawk-client)
set -euo pipefail

OUT="security/certs"
DAYS=90
CA_DAYS=3650
RENEW=0
CA_DIR=""
CHECK=0

while [[ $# -gt 0 ]]; do
  case "$1" in
    --out) OUT="$2"; shift 2 ;;
    --days) DAYS="$2"; shift 2 ;;
    --ca-days) CA_DAYS="$2"; shift 2 ;;
    --renew) RENEW=1; shift ;;
    --ca-dir) CA_DIR="$2"; shift 2 ;;
    --check) CHECK=1; shift ;;
    -h|--help) sed -n '2,20p' "$0"; exit 0 ;;
    *) echo "unknown option: $1" >&2; exit 2 ;;
  esac
done

for bin in openssl; do
  command -v "$bin" >/dev/null || { echo "error: $bin is required" >&2; exit 2; }
done

if [[ "$CHECK" == "1" ]]; then
  for f in ca.crt gateway.crt worker.crt client.crt; do
    [[ -s "$OUT/$f" ]] || { echo "error: missing $OUT/$f (run without --check first)" >&2; exit 2; }
  done
  openssl verify -CAfile "$OUT/ca.crt" \
    "$OUT/gateway.crt" "$OUT/worker.crt" "$OUT/client.crt"
  echo "certificate check ok (CA: $OUT/ca.crt)"
  exit 0
fi

umask 077
mkdir -p "$OUT"
cd "$OUT"

if [[ -z "$CA_DIR" ]]; then
  CA_DIR="$OUT"
fi

if [[ "$RENEW" == "1" ]]; then
  [[ -s "$CA_DIR/ca.crt" && -s "$CA_DIR/ca.key" ]] || {
    echo "error: --renew requires $CA_DIR/ca.crt and $CA_DIR/ca.key" >&2
    exit 2
  }
  if [[ "$CA_DIR" != "$OUT" ]]; then
    cp "$CA_DIR/ca.crt" "$OUT/ca.crt"
    cp "$CA_DIR/ca.key" "$OUT/ca.key"
  else
    # Keep the previous leaves so they can serve during the overlap window.
    for name in gateway worker client; do
      [[ -f "$name.crt" ]] && mv "$name.crt" "$name.crt.old"
      [[ -f "$name.key" ]] && mv "$name.key" "$name.key.old"
    done
  fi
else
  # Offline root CA. In a real deployment this key stays offline/HSM-backed; the
  # lab keeps it beside the certs so smoke tests are self-contained.
  openssl req -x509 -newkey rsa:3072 -nodes \
    -keyout ca.key -out ca.crt -sha256 -days "$CA_DAYS" \
    -subj "/CN=Mohawk Fabric Local CA/O=Mohawk Fabric" \
    -addext "basicConstraints=critical,CA:TRUE" \
    -addext "keyUsage=critical,keyCertSign,cRLSign" \
    -addext "subjectKeyIdentifier=hash" 2>/dev/null
fi

make_leaf() {
  local name="$1" cn="$2" eku="$3" san="$4"
  openssl req -newkey rsa:3072 -nodes \
    -keyout "$name.key" -out "$name.csr" -sha256 \
    -subj "/CN=$cn/O=Mohawk Fabric" 2>/dev/null
  printf '%s\n' \
    "basicConstraints=critical,CA:FALSE" \
    "keyUsage=critical,digitalSignature,keyEncipherment" \
    "extendedKeyUsage=$eku" \
    "subjectAltName=$san" \
    "subjectKeyIdentifier=hash" \
    "authorityKeyIdentifier=keyid,issuer" > "$name.ext"
  openssl x509 -req -in "$name.csr" \
    -CA ca.crt -CAkey ca.key -CAcreateserial \
    -out "$name.crt" -days "$DAYS" -sha256 \
    -extfile "$name.ext" 2>/dev/null
  rm -f "$name.csr" "$name.ext" ca.srl
}

make_leaf gateway "gateway" "serverAuth" "DNS:gateway,DNS:control-plane,DNS:worker,DNS:localhost,IP:127.0.0.1"
make_leaf worker "worker" "serverAuth" "DNS:worker,DNS:localhost,IP:127.0.0.1"
make_leaf client "mohawk-client" "clientAuth" "DNS:mohawk-client"

chmod 600 ./*.key
chmod 644 ./*.crt

openssl verify -CAfile ca.crt gateway.crt worker.crt client.crt

echo "mTLS lab PKI written to $OUT"
echo "  CA:      $OUT/ca.crt"
echo "  server:  $OUT/gateway.crt (also valid for worker/localhost/127.0.0.1)"
echo "  client:  $OUT/client.crt"
echo "  key mode: 0600; CA key is sensitive and must not be committed."
echo "  fingerprint (SHA-256):"
openssl x509 -in ca.crt -noout -fingerprint -sha256 | sed 's/^/    /'
echo "NOTE: lab PKI only. Production should use an internal CA/HSM and CRL/OCSP or equivalent revocation."