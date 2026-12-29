// Command gateway runs the Mohawk Fabric Gateway on :8000.
//
// The Gateway is the public edge: clients authenticate with an API key, get a
// deterministic placement plan, and have their request sent once to one worker.
// It never retries an in-flight inference call; failures are clear 502/503/504
// responses with Retry-After. The optional AF_XDP plugin is not required.
package main

import (
	"context"
	"crypto/tls"
	"errors"
	"fmt"
	"log"
	"net/http"
	"os"
	"os/signal"
	"strconv"
	"strings"
	"syscall"
	"time"

	"mohawk-fabric/control-plane/internal/gateway"
	"mohawk-fabric/control-plane/internal/tlscfg"
)

const defaultAddr = "127.0.0.1:8000"

type config struct {
	addr            string
	apiKeys         []string
	adminKey        string
	nodesFile       string
	modelsFile      string
	auditLog        string
	controlPlaneURL string
	federationURL   string
	federationToken string
	workerToken     string
	requestTimeout  time.Duration
	tlsConfig       *tls.Config
	controlPlaneTLS *tls.Config
}

func loadConfig() (config, error) {
	cfg := config{
		addr:            envOrDefault("GATEWAY_ADDR", defaultAddr),
		adminKey:        os.Getenv("GATEWAY_ADMIN_KEY"),
		nodesFile:       os.Getenv("GATEWAY_NODES_FILE"),
		modelsFile:      os.Getenv("GATEWAY_MODELS_FILE"),
		auditLog:        os.Getenv("GATEWAY_AUDIT_LOG"),
		controlPlaneURL: strings.TrimSpace(os.Getenv("GATEWAY_CONTROL_PLANE_URL")),
		federationURL:   strings.TrimSpace(os.Getenv("GATEWAY_FEDERATION_URL")),
		federationToken: os.Getenv("GATEWAY_FEDERATION_TOKEN"),
		workerToken:     os.Getenv("GATEWAY_WORKER_TOKEN"),
	}
	rawKeys := os.Getenv("GATEWAY_API_KEYS")
	if strings.TrimSpace(rawKeys) == "" {
		return cfg, errors.New("GATEWAY_API_KEYS is required (comma-separated; at least 16 characters per key)")
	}
	for _, raw := range strings.Split(rawKeys, ",") {
		key := strings.TrimSpace(raw)
		if key == "" {
			continue
		}
		if len(key) < 16 {
			return cfg, errors.New("GATEWAY_API_KEYS contains a key shorter than 16 characters; use a generated secret")
		}
		cfg.apiKeys = append(cfg.apiKeys, key)
	}
	if len(cfg.apiKeys) == 0 {
		return cfg, errors.New("GATEWAY_API_KEYS must contain at least one non-empty key")
	}
	if cfg.adminKey != "" && len(cfg.adminKey) < 16 {
		return cfg, errors.New("GATEWAY_ADMIN_KEY must be at least 16 characters when set")
	}
	timeoutMS, err := strconv.Atoi(envOrDefault("GATEWAY_REQUEST_TIMEOUT_MS", "30000"))
	if err != nil || timeoutMS <= 0 {
		return cfg, errors.New("GATEWAY_REQUEST_TIMEOUT_MS must be a positive integer")
	}
	cfg.requestTimeout = time.Duration(timeoutMS) * time.Millisecond
	cfg.tlsConfig, err = tlscfg.Server("GATEWAY")
	if err != nil {
		return cfg, err
	}
	cfg.controlPlaneTLS, err = tlscfg.Client("GATEWAY_CONTROL_PLANE", cfg.controlPlaneURL)
	if err != nil {
		return cfg, err
	}
	return cfg, nil
}

func envOrDefault(key, fallback string) string {
	if value := os.Getenv(key); value != "" {
		return value
	}
	return fallback
}

func run() error {
	cfg, err := loadConfig()
	if err != nil {
		return err
	}
	server, err := gateway.NewServer(gateway.Config{
		APIKeys:         cfg.apiKeys,
		AdminKey:        cfg.adminKey,
		NodesFile:       cfg.nodesFile,
		ModelsFile:      cfg.modelsFile,
		AuditLog:        cfg.auditLog,
		ControlPlaneURL: cfg.controlPlaneURL,
		FederationURL:   cfg.federationURL,
		FederationToken: cfg.federationToken,
		WorkerToken:     cfg.workerToken,
		RequestTimeout:  cfg.requestTimeout,
		ControlPlaneTLS: cfg.controlPlaneTLS,
		Logger:          log.New(os.Stderr, "", log.LstdFlags),
	})
	if err != nil {
		return err
	}
	defer func() { _ = server.Close() }()

	httpServer := &http.Server{
		Addr:              cfg.addr,
		Handler:           server,
		ReadHeaderTimeout: 5 * time.Second,
		ReadTimeout:       60 * time.Second,
		WriteTimeout:      120 * time.Second,
		IdleTimeout:       90 * time.Second,
		TLSConfig:         cfg.tlsConfig,
	}

	ctx, stop := signal.NotifyContext(context.Background(), os.Interrupt, syscall.SIGTERM)
	defer stop()

	listen := httpServer.ListenAndServe
	if cfg.tlsConfig != nil {
		// Certificates live in TLSConfig; empty cert/key filenames are correct.
		listen = func() error { return httpServer.ListenAndServeTLS("", "") }
	}
	fmt.Printf("listening on %s (TLS/mTLS: %v)\n", cfg.addr, cfg.tlsConfig != nil)
	serveErr := make(chan error, 1)
	go func() {
		if err := listen(); err != nil && !errors.Is(err, http.ErrServerClosed) {
			serveErr <- err
			return
		}
		serveErr <- nil
	}()

	select {
	case err := <-serveErr:
		if err != nil {
			return err
		}
		return nil
	case <-ctx.Done():
	}

	shutdownCtx, cancel := context.WithTimeout(context.Background(), 10*time.Second)
	defer cancel()
	if err := httpServer.Shutdown(shutdownCtx); err != nil {
		_ = httpServer.Close()
		return fmt.Errorf("shutdown: %w", err)
	}
	return nil
}

func main() {
	if err := run(); err != nil {
		fmt.Fprintf(os.Stderr, "gateway: %v\n", err)
		os.Exit(1)
	}
}
