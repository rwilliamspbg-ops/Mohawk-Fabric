// Package mtls provides dependency-free mutual-TLS helpers for internal
// Mohawk Fabric traffic: Gateway <-> control plane <-> workers.
//
// The package deliberately has no InsecureSkipVerify escape hatch. Every client
// configuration must supply a CA pool, and every server configuration verifies
// client certificates by default. Certificate identity is taken from the
// verified leaf chain, never from a hostname or a header.
package mtls

import (
	"crypto/tls"
	"crypto/x509"
	"errors"
	"fmt"
	"net"
	"net/url"
	"os"
	"time"
)

// Config is the material needed to build a mutual-TLS client or server.
//
// File-based fields and in-memory fields are alternatives: when a *File field
// is non-empty it is loaded, otherwise the matching *Certificate is used when
// non-nil. Certificates must be non-nil for the role they serve (server
// certificate for a server, optional client certificate for a client).
type Config struct {
	// CAFile is the PEM bundle of roots used to verify the peer. Required for
	// both client and server configurations. Roots overrides CAFile.
	CAFile string

	ServerCertFile string
	ServerKeyFile  string
	ClientCertFile string
	ClientKeyFile  string

	// ServerName overrides the name used for SNI and server certificate
	// verification. For clients dialing an IP address, either set this to a
	// DNS SAN present in the certificate or include an IP SAN in the cert.
	ServerName string

	// Roots and the certificate fields override the file-based inputs (for
	// tests and the standalone demo). They do not disable verification.
	Roots             *x509.CertPool
	ServerCertificate *tls.Certificate
	ClientCertificate *tls.Certificate

	// ClientAuth is the server's policy for client certificates. The zero
	// value (0) means RequireAndVerifyClientCert, which is the safe default.
	// NoClientCert is accepted for negative tests and local tooling only.
	ClientAuth tls.ClientAuthType

	MinVersion   uint16
	MaxVersion   uint16
	CipherSuites []uint16

	// AllowMissingClientCertificate permits a client config with no client
	// certificate. Keep it false in production; a server that requires client
	// certificates will reject the connection either way. It exists so the
	// standalone demo can prove that rejection.
	AllowMissingClientCertificate bool

	// Now overrides time.Now in rotation checks. Nil means time.Now.
	Now func() time.Time
}

// ServerTLSConfig returns a TLS server configuration that requires and verifies
// a client certificate signed by the configured CA.
func (c Config) ServerTLSConfig() (*tls.Config, error) {
	roots, err := c.rootPool()
	if err != nil {
		return nil, err
	}
	serverCert, err := c.serverCertificate()
	if err != nil {
		return nil, err
	}
	clientAuth := c.ClientAuth
	if clientAuth == 0 {
		clientAuth = tls.RequireAndVerifyClientCert
	}
	conf := &tls.Config{
		Certificates: []tls.Certificate{serverCert},
		ClientCAs:    roots,
		ClientAuth:   clientAuth,
		MinVersion:   c.minVersion(),
		MaxVersion:   c.maxVersion(),
		CipherSuites: c.CipherSuites,
	}
	return conf, nil
}

// ClientTLSConfig returns a TLS client configuration that verifies the server
// against the configured CA and presents a client certificate when one is
// available or required.
func (c Config) ClientTLSConfig() (*tls.Config, error) {
	roots, err := c.rootPool()
	if err != nil {
		return nil, err
	}
	conf := &tls.Config{
		RootCAs:      roots,
		MinVersion:   c.minVersion(),
		MaxVersion:   c.maxVersion(),
		CipherSuites: c.CipherSuites,
		ServerName:   c.ServerName,
	}
	if c.ClientCertificate != nil {
		conf.Certificates = []tls.Certificate{*c.ClientCertificate}
	} else if c.ClientCertFile != "" || c.ClientKeyFile != "" {
		cert, err := tls.LoadX509KeyPair(c.ClientCertFile, c.ClientKeyFile)
		if err != nil {
			return nil, fmt.Errorf("load client certificate: %w", err)
		}
		conf.Certificates = []tls.Certificate{cert}
	} else if !c.AllowMissingClientCertificate {
		return nil, errors.New("client certificate is required (set ClientCertFile/ClientCertificate or AllowMissingClientCertificate for a negative test)")
	}
	return conf, nil
}

func (c Config) rootPool() (*x509.CertPool, error) {
	if c.Roots != nil {
		return c.Roots, nil
	}
	if c.CAFile == "" {
		return nil, errors.New("CA is required: set CAFile or Roots")
	}
	pem, err := os.ReadFile(c.CAFile)
	if err != nil {
		return nil, fmt.Errorf("read CA: %w", err)
	}
	pool := x509.NewCertPool()
	if !pool.AppendCertsFromPEM(pem) {
		return nil, errors.New("CA file contains no usable PEM certificates")
	}
	return pool, nil
}

func (c Config) serverCertificate() (tls.Certificate, error) {
	if c.ServerCertificate != nil {
		return *c.ServerCertificate, nil
	}
	if c.ServerCertFile == "" || c.ServerKeyFile == "" {
		return tls.Certificate{}, errors.New("server certificate and key are required")
	}
	cert, err := tls.LoadX509KeyPair(c.ServerCertFile, c.ServerKeyFile)
	if err != nil {
		return tls.Certificate{}, fmt.Errorf("load server certificate: %w", err)
	}
	return cert, nil
}

func (c Config) minVersion() uint16 {
	if c.MinVersion != 0 {
		return c.MinVersion
	}
	return tls.VersionTLS12
}

func (c Config) maxVersion() uint16 {
	return c.MaxVersion
}

// ValidateRotation checks that incoming can replace current with the requested
// overlap. It is a policy helper for runbooks, not deployment orchestration.
//
// Rules:
//   - current must not already be expired at now
//   - incoming must be valid at now
//   - incoming must overlap current (incoming.NotBefore before current.NotAfter)
//   - incoming must outlive current by at least minOverlap (grace/rollback window)
//   - both certificates must carry the same DNS/IP/URI SAN set (identity drift check)
func ValidateRotation(current, incoming *x509.Certificate, now time.Time, minOverlap time.Duration) error {
	if current == nil || incoming == nil {
		return errors.New("current and incoming certificates are required")
	}
	if now.IsZero() {
		now = time.Now()
	}
	if now.After(current.NotAfter) {
		return fmt.Errorf("current certificate expired at %s; rotate before expiry", current.NotAfter.Format(time.RFC3339))
	}
	if now.Before(incoming.NotBefore) {
		return fmt.Errorf("incoming certificate not valid before %s", incoming.NotBefore.Format(time.RFC3339))
	}
	if now.After(incoming.NotAfter) {
		return fmt.Errorf("incoming certificate expired at %s", incoming.NotAfter.Format(time.RFC3339))
	}
	if !incoming.NotBefore.Before(current.NotAfter) {
		return fmt.Errorf("no overlap: incoming becomes valid at %s after current expires at %s",
			incoming.NotBefore.Format(time.RFC3339), current.NotAfter.Format(time.RFC3339))
	}
	if grace := incoming.NotAfter.Sub(current.NotAfter); grace < minOverlap {
		return fmt.Errorf("overlap grace is %s, below required %s", grace, minOverlap)
	}
	if !sameSANs(current, incoming) {
		return errors.New("incoming SAN set differs from current; refusing identity drift")
	}
	return nil
}

func sameSANs(a, b *x509.Certificate) bool {
	if len(a.DNSNames) != len(b.DNSNames) || len(a.IPAddresses) != len(b.IPAddresses) || len(a.URIs) != len(b.URIs) {
		return false
	}
	if !sameStrings(a.DNSNames, b.DNSNames) || !sameIPs(a.IPAddresses, b.IPAddresses) || !sameURIs(a.URIs, b.URIs) {
		return false
	}
	return true
}

func sameStrings(a, b []string) bool {
	if len(a) != len(b) {
		return false
	}
	seen := make(map[string]struct{}, len(a))
	for _, v := range a {
		seen[v] = struct{}{}
	}
	for _, v := range b {
		if _, ok := seen[v]; !ok {
			return false
		}
	}
	return true
}

func sameIPs(a, b []net.IP) bool {
	if len(a) != len(b) {
		return false
	}
	seen := make(map[string]struct{}, len(a))
	for _, v := range a {
		seen[v.String()] = struct{}{}
	}
	for _, v := range b {
		if _, ok := seen[v.String()]; !ok {
			return false
		}
	}
	return true
}

func sameURIs(a, b []*url.URL) bool {
	if len(a) != len(b) {
		return false
	}
	seen := make(map[string]struct{}, len(a))
	for _, v := range a {
		seen[v.String()] = struct{}{}
	}
	for _, v := range b {
		if _, ok := seen[v.String()]; !ok {
			return false
		}
	}
	return true
}
