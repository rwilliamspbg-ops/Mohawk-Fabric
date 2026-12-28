package mtls

import (
	"crypto/ecdsa"
	"crypto/elliptic"
	"crypto/rand"
	"crypto/tls"
	"crypto/x509"
	"crypto/x509/pkix"
	"encoding/pem"
	"net/http"
	"net/http/httptest"
	"os"
	"path/filepath"
	"testing"
	"time"
)

func writePEM(t *testing.T, path, kind string, data []byte) {
	t.Helper()
	f, err := os.Create(path)
	if err != nil {
		t.Fatalf("create %s: %v", path, err)
	}
	defer f.Close()
	if err := pem.Encode(f, &pem.Block{Type: kind, Bytes: data}); err != nil {
		t.Fatalf("encode %s: %v", path, err)
	}
}

func certPEM(t *testing.T, cert *x509.Certificate) []byte {
	t.Helper()
	return pem.EncodeToMemory(&pem.Block{Type: "CERTIFICATE", Bytes: cert.Raw})
}

func keyPEM(t *testing.T, key *ecdsa.PrivateKey) []byte {
	t.Helper()
	der, err := x509.MarshalECPrivateKey(key)
	if err != nil {
		t.Fatalf("marshal key: %v", err)
	}
	return pem.EncodeToMemory(&pem.Block{Type: "EC PRIVATE KEY", Bytes: der})
}

func writeCertFiles(t *testing.T, bundle *Bundle) (ca, serverCert, serverKey, clientCert, clientKey string) {
	t.Helper()
	dir := t.TempDir()
	ca = filepath.Join(dir, "ca.pem")
	serverCert = filepath.Join(dir, "server.pem")
	serverKey = filepath.Join(dir, "server.key")
	clientCert = filepath.Join(dir, "client.pem")
	clientKey = filepath.Join(dir, "client.key")
	if err := os.WriteFile(ca, certPEM(t, bundle.CA), 0o600); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(serverCert, certPEM(t, bundle.Server), 0o600); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(serverKey, keyPEM(t, bundle.ServerKey), 0o600); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(clientCert, certPEM(t, bundle.Client), 0o600); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(clientKey, keyPEM(t, bundle.ClientKey), 0o600); err != nil {
		t.Fatal(err)
	}
	return ca, serverCert, serverKey, clientCert, clientKey
}

func newFileConfig(t *testing.T, bundle *Bundle) (Config, Config) {
	t.Helper()
	ca, serverCert, serverKey, clientCert, clientKey := writeCertFiles(t, bundle)
	server := Config{CAFile: ca, ServerCertFile: serverCert, ServerKeyFile: serverKey}
	client := Config{CAFile: ca, ClientCertFile: clientCert, ClientKeyFile: clientKey, ServerName: "localhost"}
	return server, client
}

func startTestServer(t *testing.T, server Config, handler http.Handler) *httptest.Server {
	t.Helper()
	conf, err := server.ServerTLSConfig()
	if err != nil {
		t.Fatalf("server config: %v", err)
	}
	srv := httptest.NewUnstartedServer(handler)
	srv.TLS = conf
	srv.StartTLS()
	t.Cleanup(srv.Close)
	return srv
}

func TestHandshakeWithFiles(t *testing.T) {
	bundle, err := GenerateBundle(time.Hour)
	if err != nil {
		t.Fatal(err)
	}
	server, client := newFileConfig(t, bundle)
	srv := startTestServer(t, server, mtlsRequire(handlerForIdentity(t)))

	tr := &http.Transport{TLSClientConfig: mustClient(t, client)}
	defer tr.CloseIdleConnections()
	clientHTTP := &http.Client{Transport: tr, Timeout: 5 * time.Second}

	resp, err := clientHTTP.Get(srv.URL + "/secure")
	if err != nil {
		t.Fatalf("request: %v", err)
	}
	defer resp.Body.Close()
	if resp.StatusCode != http.StatusOK {
		t.Fatalf("status = %d, want 200", resp.StatusCode)
	}
}

func handlerForIdentity(t *testing.T) http.HandlerFunc {
	t.Helper()
	return func(w http.ResponseWriter, r *http.Request) {
		id, ok := IdentityFromRequest(r)
		if !ok {
			http.Error(w, "missing identity", http.StatusInternalServerError)
			return
		}
		if id.CommonName != "worker-client" {
			http.Error(w, "unexpected identity", http.StatusForbidden)
			return
		}
		w.WriteHeader(http.StatusOK)
		_, _ = w.Write([]byte("ok"))
	}
}

func mtlsRequire(h http.Handler) http.Handler {
	return RequireClientCertificate(h)
}

func mustClient(t *testing.T, cfg Config) *tls.Config {
	t.Helper()
	conf, err := cfg.ClientTLSConfig()
	if err != nil {
		t.Fatalf("client config: %v", err)
	}
	return conf
}

func TestMissingClientCertificateRejected(t *testing.T) {
	bundle, err := GenerateBundle(time.Hour)
	if err != nil {
		t.Fatal(err)
	}
	server, _ := newFileConfig(t, bundle)
	srv := startTestServer(t, server, handlerForIdentity(t))

	roots := x509.NewCertPool()
	roots.AddCert(bundle.CA)
	noCert := &tls.Config{RootCAs: roots, ServerName: "localhost"}
	client := &http.Client{Transport: &http.Transport{TLSClientConfig: noCert}, Timeout: 5 * time.Second}
	if resp, err := client.Get(srv.URL + "/secure"); err == nil {
		resp.Body.Close()
		t.Fatal("handshake with no client certificate succeeded")
	}
}

func TestUnknownCARejected(t *testing.T) {
	bundle, err := GenerateBundle(time.Hour)
	if err != nil {
		t.Fatal(err)
	}
	other, err := GenerateBundle(time.Hour)
	if err != nil {
		t.Fatal(err)
	}
	server, _ := newFileConfig(t, bundle)
	srv := startTestServer(t, server, handlerForIdentity(t))

	otherRoots := x509.NewCertPool()
	otherRoots.AddCert(other.CA)
	wrong, err := Config{Roots: otherRoots, ClientCertificate: &tls.Certificate{
		Certificate: [][]byte{bundle.Client.Raw},
		PrivateKey:  bundle.ClientKey,
	}, ServerName: "localhost"}.ClientTLSConfig()
	if err != nil {
		t.Fatal(err)
	}
	clientHTTP := &http.Client{Transport: &http.Transport{TLSClientConfig: wrong}, Timeout: 5 * time.Second}
	if resp, err := clientHTTP.Get(srv.URL + "/secure"); err == nil {
		resp.Body.Close()
		t.Fatal("request with untrusted CA succeeded")
	}
}

func TestHostnameMismatchRejected(t *testing.T) {
	bundle, err := GenerateBundle(time.Hour)
	if err != nil {
		t.Fatal(err)
	}
	server, client := newFileConfig(t, bundle)
	srv := startTestServer(t, server, handlerForIdentity(t))

	client.ServerName = "wrong.example"
	if resp, err := (&http.Client{Transport: &http.Transport{TLSClientConfig: mustClient(t, client)}, Timeout: 5 * time.Second}).Get(srv.URL + "/secure"); err == nil {
		resp.Body.Close()
		t.Fatal("hostname mismatch succeeded")
	}
}

func TestMiddlewareAllowsVerifiedIdentity(t *testing.T) {
	bundle, err := GenerateBundle(time.Hour)
	if err != nil {
		t.Fatal(err)
	}
	server, client := newFileConfig(t, bundle)
	srv := startTestServer(t, server, RequireClientCertificate(handlerForIdentity(t)))

	httpClient := &http.Client{Transport: &http.Transport{TLSClientConfig: mustClient(t, client)}, Timeout: 5 * time.Second}
	resp, err := httpClient.Get(srv.URL + "/secure")
	if err != nil {
		t.Fatalf("request: %v", err)
	}
	resp.Body.Close()
	if resp.StatusCode != http.StatusOK {
		t.Fatalf("status = %d, want 200", resp.StatusCode)
	}
}

func TestMiddlewareRejectsPlainHTTP(t *testing.T) {
	req := httptest.NewRequest(http.MethodGet, "http://example.com/secure", nil)
	rec := httptest.NewRecorder()
	RequireClientCertificate(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		t.Fatal("handler should not run")
	})).ServeHTTP(rec, req)
	if rec.Code != http.StatusUnauthorized {
		t.Fatalf("status = %d, want 401", rec.Code)
	}
}

func TestRotationValidation(t *testing.T) {
	caKey, err := ecdsa.GenerateKey(elliptic.P256(), rand.Reader)
	if err != nil {
		t.Fatal(err)
	}
	caTmpl := &x509.Certificate{
		SerialNumber:          newSerial(),
		Subject:               pkix.Name{CommonName: "rotation test CA"},
		NotBefore:             time.Now().Add(-time.Hour),
		NotAfter:              time.Now().Add(48 * time.Hour),
		KeyUsage:              x509.KeyUsageCertSign | x509.KeyUsageCRLSign,
		BasicConstraintsValid: true,
		IsCA:                  true,
	}
	caDER, err := x509.CreateCertificate(rand.Reader, caTmpl, caTmpl, &caKey.PublicKey, caKey)
	if err != nil {
		t.Fatal(err)
	}
	ca, err := x509.ParseCertificate(caDER)
	if err != nil {
		t.Fatal(err)
	}
	now := time.Now()

	current, err := issueLeaf(ca, caKey, "gateway", []string{"localhost"}, []x509.ExtKeyUsage{x509.ExtKeyUsageServerAuth}, now.Add(-time.Hour), now.Add(48*time.Hour))
	if err != nil {
		t.Fatal(err)
	}
	incoming, err := issueLeaf(ca, caKey, "gateway", []string{"localhost"}, []x509.ExtKeyUsage{x509.ExtKeyUsageServerAuth}, now.Add(-time.Minute), now.Add(96*time.Hour))
	if err != nil {
		t.Fatal(err)
	}
	if err := ValidateRotation(current, incoming, now, 24*time.Hour); err != nil {
		t.Fatalf("expected valid rotation: %v", err)
	}

	// No overlap: incoming starts after current expires.
	noOverlap, err := issueLeaf(ca, caKey, "gateway", []string{"localhost"}, []x509.ExtKeyUsage{x509.ExtKeyUsageServerAuth}, now.Add(49*time.Hour), now.Add(96*time.Hour))
	if err != nil {
		t.Fatal(err)
	}
	if err := ValidateRotation(current, noOverlap, now, 24*time.Hour); err == nil {
		t.Fatal("expected no-overlap error")
	}

	// Identity drift: different SAN.
	drifted, err := issueLeaf(ca, caKey, "gateway", []string{"other.example"}, []x509.ExtKeyUsage{x509.ExtKeyUsageServerAuth}, now.Add(-time.Minute), now.Add(96*time.Hour))
	if err != nil {
		t.Fatal(err)
	}
	if err := ValidateRotation(current, drifted, now, 24*time.Hour); err == nil {
		t.Fatal("expected SAN drift error")
	}
}

func issueLeaf(ca *x509.Certificate, caKey *ecdsa.PrivateKey, cn string, dns []string, usages []x509.ExtKeyUsage, notBefore, notAfter time.Time) (*x509.Certificate, error) {
	key, err := ecdsa.GenerateKey(elliptic.P256(), rand.Reader)
	if err != nil {
		return nil, err
	}
	tmpl := &x509.Certificate{
		SerialNumber: newSerial(),
		Subject:      pkix.Name{CommonName: cn},
		NotBefore:    notBefore,
		NotAfter:     notAfter,
		KeyUsage:     x509.KeyUsageDigitalSignature | x509.KeyUsageKeyEncipherment,
		ExtKeyUsage:  usages,
		DNSNames:     dns,
	}
	der, err := x509.CreateCertificate(rand.Reader, tmpl, ca, &key.PublicKey, caKey)
	if err != nil {
		return nil, err
	}
	return x509.ParseCertificate(der)
}
