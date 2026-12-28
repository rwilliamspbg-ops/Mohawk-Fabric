package mtls

// Test/fixture certificate generation for the standalone mTLS demo and Go
// tests. This is not a CA issuance service: callers hold the CA key and should
// not expose this helper to untrusted input. Production issuance uses
// scripts/gen_certs.sh or an internal CA with the same EKU/SAN rules.

import (
	"crypto/ecdsa"
	"crypto/elliptic"
	"crypto/rand"
	"crypto/x509"
	"crypto/x509/pkix"
	"math/big"
	"net"
	"time"
)

// Bundle contains a CA and two certificates issued by it.
type Bundle struct {
	CA        *x509.Certificate
	CAKey     *ecdsa.PrivateKey
	Server    *x509.Certificate
	ServerKey *ecdsa.PrivateKey
	Client    *x509.Certificate
	ClientKey *ecdsa.PrivateKey
}

// GenerateBundle creates a local CA, a server certificate with localhost/127.0.0.1
// DNS/IP SANs and serverAuth EKU, and a client certificate with clientAuth EKU.
func GenerateBundle(validity time.Duration) (*Bundle, error) {
	if validity <= 0 {
		validity = 24 * time.Hour
	}
	now := time.Now().Add(-5 * time.Minute)

	caKey, err := ecdsa.GenerateKey(elliptic.P256(), rand.Reader)
	if err != nil {
		return nil, err
	}
	caTmpl := &x509.Certificate{
		SerialNumber:          newSerial(),
		Subject:               pkix.Name{CommonName: "Mohawk Fabric Test CA", Organization: []string{"Mohawk Fabric"}},
		NotBefore:             now,
		NotAfter:              now.Add(validity),
		KeyUsage:              x509.KeyUsageCertSign | x509.KeyUsageCRLSign,
		BasicConstraintsValid: true,
		IsCA:                  true,
	}
	caDER, err := x509.CreateCertificate(rand.Reader, caTmpl, caTmpl, &caKey.PublicKey, caKey)
	if err != nil {
		return nil, err
	}
	ca, err := x509.ParseCertificate(caDER)
	if err != nil {
		return nil, err
	}

	serverKey, err := ecdsa.GenerateKey(elliptic.P256(), rand.Reader)
	if err != nil {
		return nil, err
	}
	serverTmpl := &x509.Certificate{
		SerialNumber: newSerial(),
		Subject:      pkix.Name{CommonName: "gateway", Organization: []string{"Mohawk Fabric"}},
		NotBefore:    now,
		NotAfter:     now.Add(validity),
		KeyUsage:     x509.KeyUsageDigitalSignature | x509.KeyUsageKeyEncipherment,
		ExtKeyUsage:  []x509.ExtKeyUsage{x509.ExtKeyUsageServerAuth},
		DNSNames:     []string{"localhost", "gateway", "control-plane"},
		IPAddresses:  []net.IP{net.ParseIP("127.0.0.1")},
	}
	serverDER, err := x509.CreateCertificate(rand.Reader, serverTmpl, ca, &serverKey.PublicKey, caKey)
	if err != nil {
		return nil, err
	}
	server, err := x509.ParseCertificate(serverDER)
	if err != nil {
		return nil, err
	}

	clientKey, err := ecdsa.GenerateKey(elliptic.P256(), rand.Reader)
	if err != nil {
		return nil, err
	}
	clientTmpl := &x509.Certificate{
		SerialNumber: newSerial(),
		Subject:      pkix.Name{CommonName: "worker-client", Organization: []string{"Mohawk Fabric"}},
		NotBefore:    now,
		NotAfter:     now.Add(validity),
		KeyUsage:     x509.KeyUsageDigitalSignature,
		ExtKeyUsage:  []x509.ExtKeyUsage{x509.ExtKeyUsageClientAuth},
	}
	clientDER, err := x509.CreateCertificate(rand.Reader, clientTmpl, ca, &clientKey.PublicKey, caKey)
	if err != nil {
		return nil, err
	}
	client, err := x509.ParseCertificate(clientDER)
	if err != nil {
		return nil, err
	}

	return &Bundle{CA: ca, CAKey: caKey, Server: server, ServerKey: serverKey, Client: client, ClientKey: clientKey}, nil
}

func newSerial() *big.Int {
	serial, err := rand.Int(rand.Reader, new(big.Int).Lsh(big.NewInt(1), 128))
	if err != nil {
		// Unreachable in practice; fail closed rather than emit a predictable serial.
		panic(err)
	}
	return serial
}
