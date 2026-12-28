# mTLS package and standalone demo

`security/mtls` is a dependency-free Go package for internal Mohawk Fabric
mutual TLS: Gateway ↔ control plane ↔ workers. It has no `InsecureSkipVerify`
path, requires a CA pool, and verifies client certificates by default.

## Files

- `config.go` — `Config`, server/client TLS config builders, rotation policy.
- `identity.go` — verified peer identity, fingerprint, EKU checks.
- `tls.go` — `NewListener`, `Dial`, HTTP middleware (`RequireClientCertificate`,
  `IdentityFromRequest`).
- `certgen.go` — test/demo CA + leaf generation (not a production issuer).
- `cmd/demo` — standalone loopback handshake demo with positive and negative
  paths (untrusted CA, missing client cert, hostname mismatch).
- `mtls_test.go` — file-based handshake, negative cases, middleware, rotation.

## Quick start

Generate lab/ops material (gitignored, keys `0600`):

```bash
./scripts/gen_certs.sh --out security/certs --days 90
./scripts/gen_certs.sh --check --out security/certs
```

Use it in a Go service (file-based):

```go
cfg := mtls.Config{
    CAFile:         "security/certs/ca.crt",
    ServerCertFile: "security/certs/gateway.crt",
    ServerKeyFile:  "security/certs/gateway.key",
    ClientCertFile: "security/certs/client.crt",
    ClientKeyFile:  "security/certs/client.key",
    ServerName:     "gateway",
}
serverTLS, err := cfg.ServerTLSConfig() // requires and verifies client certs
clientTLS, err := cfg.ClientTLSConfig() // verifies the server, presents client cert
```

For a server, `cfg.ServerTLSConfig()` sets `ClientAuth` to
`RequireAndVerifyClientCert` unless explicitly overridden. For a client,
`cfg.ClientTLSConfig()` requires a client certificate unless
`AllowMissingClientCertificate` is set (negative tests only).

HTTP middleware:

```go
handler := mtls.RequireClientCertificate(appHandler)
// inside the handler:
id, ok := mtls.IdentityFromRequest(r)
```

`Dial`/`NewListener` are available for raw TCP; `PeerIdentity` works with any
`*tls.ConnectionState`.

## Rotation

`ValidateRotation(current, incoming, now, minOverlap)` enforces overlap,
expiry, grace, and SAN identity stability. `scripts/gen_certs.sh --renew
--ca-dir <existing-ca>` reuses the CA and issues new leaves into a new output
directory for overlap; see `docs/SECURITY_ROTATION.md`.

## Tests / demo

```bash
make test-mtls   # go test ./...
make mtls-demo   # positive + 3 negative handshake paths
```

The demo writes no keys and uses only loopback. Tests generate ephemeral certs in
memory/temp dirs and never touch the network beyond loopback.

## Limitations

- Lab/ops PKI only; production should use an internal CA/HSM with revocation
  (CRL/OCSP or equivalent) and expiry monitoring. This package has no built-in
  revocation checking.
- No production WAN/full-model/remote-plugin claims. Remote plugin remains
  post-v1.0 and mTLS-only.