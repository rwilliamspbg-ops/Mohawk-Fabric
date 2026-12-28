package main

import (
	"crypto/ecdsa"
	"crypto/tls"
	"crypto/x509"
	"fmt"
	"io"
	"log"
	"net/http"
	"net/http/httptest"
	"os"
	"strings"
	"time"

	"mohawk-fabric/security/mtls"
)

// Standalone mTLS handshake demo. It generates an ephemeral CA/server/client
// trio in memory, runs a loopback HTTP server that requires client
// authentication, and proves the positive and negative paths. It writes no
// keys and touches no network beyond loopback.
func main() {
	failures := 0
	check := func(name string, err error) {
		if err != nil {
			fmt.Printf("FAIL %s: %v\n", name, err)
			failures++
			return
		}
		fmt.Printf("PASS %s\n", name)
	}
	// checkRejected expects a non-nil error: the negative path must fail closed.
	checkRejected := func(name string, err error) {
		if err == nil {
			fmt.Printf("FAIL %s: request was accepted but should have been rejected\n", name)
			failures++
			return
		}
		fmt.Printf("PASS %s (rejected: %v)\n", name, err)
	}

	bundle, err := mtls.GenerateBundle(24 * time.Hour)
	check("generate ephemeral CA/server/client bundle", err)
	if err != nil {
		fmt.Printf("RESULT: FAIL (%d)\n", failures)
		os.Exit(1)
	}

	roots := x509.NewCertPool()
	roots.AddCert(bundle.CA)

	serverTLS, err := mtls.Config{
		Roots:             roots,
		ServerCertificate: tlsCert(bundle.Server, bundle.ServerKey),
		ClientAuth:        tls.RequireAndVerifyClientCert,
	}.ServerTLSConfig()
	check("build server mTLS config", err)
	if err != nil {
		report(failures)
	}

	handler := mtls.RequireClientCertificate(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		id, ok := mtls.IdentityFromRequest(r)
		if !ok {
			http.Error(w, "missing identity", http.StatusInternalServerError)
			return
		}
		w.Header().Set("Content-Type", "text/plain")
		_, _ = fmt.Fprintf(w, "identity=%s fingerprint=%s\n", id.CommonName, id.SHA256)
	}))
	srv := httptest.NewUnstartedServer(handler)
	srv.Config.ErrorLog = log.New(io.Discard, "", 0)
	srv.TLS = serverTLS
	srv.StartTLS()
	defer srv.Close()
	base := strings.TrimPrefix(srv.URL, "https://")

	clientTLS, err := mtls.Config{
		Roots:             roots,
		ClientCertificate: tlsCert(bundle.Client, bundle.ClientKey),
		ServerName:        "localhost",
	}.ClientTLSConfig()
	check("build client mTLS config", err)
	if err != nil {
		report(failures)
	}
	client := &http.Client{
		Transport: &http.Transport{TLSClientConfig: clientTLS},
		Timeout:   5 * time.Second,
	}

	resp, err := client.Get("https://" + base + "/secure")
	if err != nil {
		check("authenticated mTLS request", err)
	} else {
		body, readErr := io.ReadAll(resp.Body)
		resp.Body.Close()
		if readErr != nil {
			check("read authenticated response", readErr)
		} else if resp.StatusCode != http.StatusOK {
			check("authenticated status 200", fmt.Errorf("got %d: %s", resp.StatusCode, body))
		} else if !strings.Contains(string(body), "identity=worker-client") {
			check("authenticated identity", fmt.Errorf("unexpected body %q", body))
		} else {
			check("authenticated mTLS request returns verified identity", nil)
		}
	}

	// Negative 1: the server certificate is not signed by the client's CA.
	otherBundle, err := mtls.GenerateBundle(24 * time.Hour)
	if err == nil {
		otherRoots := x509.NewCertPool()
		otherRoots.AddCert(otherBundle.CA)
		otherClientTLS, err := mtls.Config{
			Roots:             otherRoots,
			ClientCertificate: tlsCert(bundle.Client, bundle.ClientKey),
			ServerName:        "localhost",
		}.ClientTLSConfig()
		if err == nil {
			badClient := &http.Client{Transport: &http.Transport{TLSClientConfig: otherClientTLS}, Timeout: 5 * time.Second}
			_, err = badClient.Get("https://" + base + "/secure")
		}
		checkRejected("untrusted CA is rejected", err)
	} else {
		checkRejected("untrusted CA is rejected", err)
	}

	// Negative 2: no client certificate at all.
	noCertTLS := &tls.Config{RootCAs: roots, ServerName: "localhost"}
	noCertClient := &http.Client{Transport: &http.Transport{TLSClientConfig: noCertTLS}, Timeout: 5 * time.Second}
	_, err = noCertClient.Get("https://" + base + "/secure")
	checkRejected("missing client certificate is rejected", err)

	// Negative 3: correct material but the wrong hostname/SNI.
	wrongNameTLS, err := mtls.Config{
		Roots:             roots,
		ClientCertificate: tlsCert(bundle.Client, bundle.ClientKey),
		ServerName:        "wrong.example",
	}.ClientTLSConfig()
	if err == nil {
		wrongClient := &http.Client{Transport: &http.Transport{TLSClientConfig: wrongNameTLS}, Timeout: 5 * time.Second}
		_, err = wrongClient.Get("https://" + base + "/secure")
	}
	checkRejected("hostname mismatch is rejected", err)

	report(failures)
}

func tlsCert(cert *x509.Certificate, key *ecdsa.PrivateKey) *tls.Certificate {
	return &tls.Certificate{Certificate: [][]byte{cert.Raw}, PrivateKey: key}
}

func report(failures int) {
	if failures > 0 {
		fmt.Printf("RESULT: FAIL (%d failure(s))\n", failures)
		os.Exit(1)
	}
	fmt.Println("RESULT: PASS (mTLS positive + 3 negative paths)")
}
