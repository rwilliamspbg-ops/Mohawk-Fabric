package mtls

import (
	"crypto/sha256"
	"crypto/tls"
	"crypto/x509"
	"encoding/hex"
	"errors"
	"fmt"
	"time"
)

// Identity is the verified identity of a TLS peer. It is derived from the leaf
// certificate after the TLS handshake has completed chain and EKU validation.
type Identity struct {
	Subject      string    `json:"subject"`
	CommonName   string    `json:"common_name"`
	DNSNames     []string  `json:"dns_names"`
	URIs         []string  `json:"uris"`
	SerialNumber string    `json:"serial_number"`
	Issuer       string    `json:"issuer"`
	NotBefore    time.Time `json:"not_before"`
	NotAfter     time.Time `json:"not_after"`
	SHA256       string    `json:"sha256"`
}

// IdentityFromCertificate extracts a stable identity summary from a leaf
// certificate. It does not perform chain verification; callers must use a TLS
// connection or x509.Certificate.Verify first.
func IdentityFromCertificate(cert *x509.Certificate) (*Identity, error) {
	if cert == nil {
		return nil, errors.New("nil certificate")
	}
	uris := make([]string, 0, len(cert.URIs))
	for _, u := range cert.URIs {
		uris = append(uris, u.String())
	}
	return &Identity{
		Subject:      cert.Subject.String(),
		CommonName:   cert.Subject.CommonName,
		DNSNames:     append([]string(nil), cert.DNSNames...),
		URIs:         uris,
		SerialNumber: cert.SerialNumber.Text(16),
		Issuer:       cert.Issuer.String(),
		NotBefore:    cert.NotBefore.UTC(),
		NotAfter:     cert.NotAfter.UTC(),
		SHA256:       CertificateFingerprint(cert),
	}, nil
}

// CertificateFingerprint returns the lowercase SHA-256 of the raw DER leaf.
func CertificateFingerprint(cert *x509.Certificate) string {
	sum := sha256.Sum256(cert.Raw)
	return hex.EncodeToString(sum[:])
}

// PeerIdentity returns the verified identity of the peer in a TLS connection
// state. want is the extended key usage the peer certificate must carry:
// x509.ExtKeyUsageClientAuth on the server side,
// x509.ExtKeyUsageServerAuth on the client side.
func PeerIdentity(state *tls.ConnectionState, want x509.ExtKeyUsage) (*Identity, error) {
	if state == nil || len(state.PeerCertificates) == 0 {
		return nil, errors.New("TLS connection has no peer certificate")
	}
	leaf := state.PeerCertificates[0]
	if !hasEKU(leaf, want) {
		return nil, fmt.Errorf("peer certificate %q lacks required EKU %d", leaf.Subject, want)
	}
	return IdentityFromCertificate(leaf)
}

// ClientIdentity returns the identity of an mTLS client from a TLS connection
// state. It is intended for use behind RequireClientCertificate or in audit
// logging.
func ClientIdentity(state *tls.ConnectionState) (*Identity, error) {
	return PeerIdentity(state, x509.ExtKeyUsageClientAuth)
}

func hasEKU(cert *x509.Certificate, want x509.ExtKeyUsage) bool {
	if cert == nil {
		return false
	}
	for _, usage := range cert.ExtKeyUsage {
		if usage == want || usage == x509.ExtKeyUsageAny {
			return true
		}
	}
	return false
}

// Equal compares two identities by leaf fingerprint and SAN sets. It is useful
// for audit records and for asserting that a rotation preserved identity.
func Equal(a, b *Identity) bool {
	if a == nil || b == nil {
		return a == b
	}
	if a.SHA256 != b.SHA256 {
		return false
	}
	if len(a.DNSNames) != len(b.DNSNames) || len(a.URIs) != len(b.URIs) {
		return false
	}
	for i := range a.DNSNames {
		if a.DNSNames[i] != b.DNSNames[i] {
			return false
		}
	}
	for i := range a.URIs {
		if a.URIs[i] != b.URIs[i] {
			return false
		}
	}
	return true
}
