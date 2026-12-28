package mtls

import (
	"context"
	"crypto/tls"
	"crypto/x509"
	"encoding/json"
	"errors"
	"fmt"
	"net"
	"net/http"
	"time"
)

// NewListener wraps a TCP listener in TLS using the server side of cfg. The
// returned listener accepts only connections that present a verified client
// certificate (unless Config.ClientAuth explicitly says otherwise).
func NewListener(addr string, cfg Config) (net.Listener, error) {
	conf, err := cfg.ServerTLSConfig()
	if err != nil {
		return nil, err
	}
	ln, err := tls.Listen("tcp", addr, conf)
	if err != nil {
		return nil, fmt.Errorf("mtls listen %s: %w", addr, err)
	}
	return ln, nil
}

// Dial performs a mutual-TLS connection to addr using the client side of cfg.
// The returned connection has already completed the handshake, including peer
// certificate verification.
func Dial(ctx context.Context, cfg Config, addr string) (*tls.Conn, error) {
	conf, err := cfg.ClientTLSConfig()
	if err != nil {
		return nil, err
	}
	dialer := &tls.Dialer{
		Config:    conf,
		NetDialer: &net.Dialer{Timeout: 10 * time.Second},
	}
	conn, err := dialer.DialContext(ctx, "tcp", addr)
	if err != nil {
		return nil, fmt.Errorf("mtls dial %s: %w", addr, err)
	}
	tlsConn, ok := conn.(*tls.Conn)
	if !ok {
		_ = conn.Close()
		return nil, errors.New("mtls: unexpected connection type")
	}
	return tlsConn, nil
}

type IdentityKey struct{}

// RequireClientCertificate rejects any request that does not carry a verified
// client certificate with the clientAuth EKU, and attaches the verified
// identity to the request context. Use it on internal Gateway/control-plane/
// worker routes; public edge routes may keep API-key auth as a separate layer.
func RequireClientCertificate(next http.Handler) http.Handler {
	return http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		id, err := ClientIdentityFromRequest(r)
		if err != nil {
			status := http.StatusUnauthorized
			if r.TLS != nil && len(r.TLS.PeerCertificates) > 0 {
				status = http.StatusForbidden
			}
			w.Header().Set("Content-Type", "application/json")
			w.WriteHeader(status)
			_ = json.NewEncoder(w).Encode(map[string]string{
				"error": "mTLS client certificate required or invalid",
			})
			return
		}
		ctx := r.Context()
		ctx = contextWithIdentity(ctx, id)
		next.ServeHTTP(w, r.WithContext(ctx))
	})
}

// ClientIdentityFromRequest extracts and validates the client identity from an
// HTTP request. It returns an error when the request is not TLS, has no peer
// certificate, or the peer certificate lacks the clientAuth EKU.
func ClientIdentityFromRequest(r *http.Request) (*Identity, error) {
	if r == nil {
		return nil, errors.New("nil request")
	}
	if r.TLS == nil {
		return nil, errors.New("request is not over TLS")
	}
	return PeerIdentity(r.TLS, x509.ExtKeyUsageClientAuth)
}

// IdentityFromRequest returns the identity attached by RequireClientCertificate.
func IdentityFromRequest(r *http.Request) (*Identity, bool) {
	if r == nil {
		return nil, false
	}
	id, ok := r.Context().Value(IdentityKey{}).(*Identity)
	return id, ok
}

func contextWithIdentity(ctx context.Context, id *Identity) context.Context {
	return context.WithValue(ctx, IdentityKey{}, id)
}
