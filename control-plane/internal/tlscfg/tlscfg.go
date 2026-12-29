// Package tlscfg wires the reusable security/mtls package into the control
// plane and Gateway listeners and clients.
//
// Policy: TLS means mutual TLS. Enabling TLS without a client CA is a startup
// error, and an https control-plane URL requires client-certificate material.
// There is intentionally no plaintext fallback once TLS is requested, and no
// InsecureSkipVerify path.
package tlscfg

import (
	"crypto/tls"
	"fmt"
	"net/url"
	"os"

	"mohawk-fabric/security/mtls"
)

// Server builds a mutual-TLS server config from <PREFIX>_TLS_CERT,
// <PREFIX>_TLS_KEY, <PREFIX>_CLIENT_CA, and <PREFIX>_MTLS. It returns
// (nil, nil) when all inputs are empty (plain HTTP, the default for local dev).
// Any partial TLS configuration is an error: the process must not start with a
// half-configured TLS listener.
func Server(prefix string) (*tls.Config, error) {
	cert := os.Getenv(prefix + "_TLS_CERT")
	key := os.Getenv(prefix + "_TLS_KEY")
	ca := os.Getenv(prefix + "_CLIENT_CA")
	mtlsFlag := os.Getenv(prefix+"_MTLS") == "true" || os.Getenv(prefix+"_MTLS") == "1"

	if cert == "" && key == "" && ca == "" && !mtlsFlag {
		return nil, nil
	}
	if cert == "" || key == "" {
		return nil, fmt.Errorf("%s_TLS_CERT and %s_TLS_KEY are required when TLS is enabled", prefix, prefix)
	}
	if ca == "" {
		return nil, fmt.Errorf("%s_CLIENT_CA is required when TLS is enabled (client certificates must be verifiable; refusing to start)", prefix)
	}
	return (mtls.Config{
		CAFile:         ca,
		ServerCertFile: cert,
		ServerKeyFile:  key,
		ClientAuth:     tls.RequireAndVerifyClientCert,
	}).ServerTLSConfig()
}

// Client builds a TLS client config for an https base URL using
// <PREFIX>_CLIENT_CA and <PREFIX>_CLIENT_CERT/_KEY. It returns (nil, nil) for
// http URLs. An https URL without a CA is an error: the caller must either
// configure a trusted CA or use http for loopback/internal traffic. A client
// certificate is required because the control plane verifies clients.
func Client(prefix, rawURL string) (*tls.Config, error) {
	parsed, err := url.Parse(rawURL)
	if err != nil {
		return nil, fmt.Errorf("parse %s URL: %w", prefix, err)
	}
	if parsed.Scheme == "" || parsed.Scheme == "http" {
		return nil, nil
	}
	if parsed.Scheme != "https" {
		return nil, fmt.Errorf("%s URL must be http or https, got %q", prefix, parsed.Scheme)
	}
	ca := os.Getenv(prefix + "_CLIENT_CA")
	cert := os.Getenv(prefix + "_CLIENT_CERT")
	key := os.Getenv(prefix + "_CLIENT_KEY")
	if ca == "" {
		return nil, fmt.Errorf("%s_CLIENT_CA is required for the https %s URL (fail-closed: set a CA or use http for loopback)", prefix, rawURL)
	}
	if cert == "" || key == "" {
		return nil, fmt.Errorf("%s_CLIENT_CERT and %s_CLIENT_KEY are required for mTLS to %s", prefix, prefix, rawURL)
	}
	return (mtls.Config{
		CAFile:         ca,
		ServerName:     parsed.Hostname(),
		ClientCertFile: cert,
		ClientKeyFile:  key,
	}).ClientTLSConfig()
}
