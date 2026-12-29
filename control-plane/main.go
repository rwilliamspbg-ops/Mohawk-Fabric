// Command control-plane runs the Mohawk Fabric control plane on :8080.
//
// It owns the declarative node registry (bridge mohawk.node_manifest documents),
// deterministic placement planning/validation (shared with the Gateway), and a
// status proxy for the FL coordinator (cmd/federationd). It does not implement
// FL aggregation: federationd remains the only coordinator.
//
// Boundaries: the control plane is internal. Bind it to loopback or a private
// network and put the Gateway (:8000) in front for authenticated, audited
// client traffic. The optional AF_XDP plugin is not required.
package main

import (
	"bytes"
	"context"
	"crypto/rand"
	"encoding/hex"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"log"
	"net/http"
	"os"
	"os/signal"
	"sort"
	"strconv"
	"strings"
	"sync"
	"syscall"
	"time"

	"mohawk-fabric/control-plane/internal/placement"
	"mohawk-fabric/control-plane/internal/tlscfg"
)

const (
	productName         = "Mohawk Fabric Control Plane"
	controlPlaneVersion = "1.0.0"
	contractVersion     = "1.0.0"
	defaultAddr         = "127.0.0.1:8080"
	pluginNote          = "the optional AF_XDP plugin is not required; the core runs without it"
	maxBodyBytes        = 1 << 20
)

type serverConfig struct {
	addr            string
	federationdAddr string
	authToken       string
	pluginEnabled   bool
	pluginTransport string
	logger          *log.Logger
	metrics         *controlMetrics
}

type server struct {
	cfg        serverConfig
	mu         sync.RWMutex
	nodes      map[string]*registeredNode
	federation *federationClient
	metrics    *controlMetrics
}

type capabilities struct {
	OS            string        `json:"os"`
	Arch          string        `json:"arch"`
	CPUCores      int           `json:"cpu_cores"`
	RamBytes      int64         `json:"ram_bytes"`
	Accelerators  []accelerator `json:"accelerators,omitempty"`
	Transports    []string      `json:"transports,omitempty"`
	MaxModelBytes int64         `json:"max_model_bytes"`
	MaxLayers     int           `json:"max_layers"`
}

type accelerator struct {
	Kind      string `json:"kind"`
	VRAMBytes int64  `json:"vram_bytes,omitempty"`
	Compute   string `json:"compute,omitempty"`
}

// nodeManifest is the bridge mohawk.node_manifest document. Field names and
// the accepted capability keys match bridge/bridge_contract.schema.json.
type nodeManifest struct {
	Schema       string       `json:"schema"`
	NodeID       string       `json:"node_id"`
	CreatedAt    string       `json:"created_at"`
	Capabilities capabilities `json:"capabilities"`
}

type registeredNode struct {
	NodeID       string       `json:"node_id"`
	CreatedAt    string       `json:"created_at"`
	Capabilities capabilities `json:"capabilities"`
	State        string       `json:"state"`
	UpdatedAt    time.Time    `json:"updated_at"`
}

type federationClient struct {
	baseURL string
	token   string
	http    *http.Client
}

type federationStatus struct {
	Enabled           bool            `json:"enabled"`
	State             string          `json:"state"`
	Coordinator       string          `json:"coordinator,omitempty"`
	Healthy           bool            `json:"healthy,omitempty"`
	CoordinatorStatus json.RawMessage `json:"coordinator_status,omitempty"`
	Reason            string          `json:"reason,omitempty"`
}

type controlMetrics struct {
	mu         sync.Mutex
	requests   map[string]float64 // key: method{route,status}
	nodes      map[string]float64 // key: state
	placements map[string]float64 // key: result
	federation float64
}

func newControlMetrics() *controlMetrics {
	return &controlMetrics{
		requests:   map[string]float64{},
		nodes:      map[string]float64{},
		placements: map[string]float64{},
	}
}

func (m *controlMetrics) inc(name string, labels map[string]string) {
	m.mu.Lock()
	defer m.mu.Unlock()
	switch name {
	case "requests":
		m.requests[metricKey("mohawk_control_plane_http_requests_total", labels)]++
	case "nodes":
		m.nodes[metricKey("mohawk_control_plane_nodes", labels)]++
	case "placements":
		m.placements[metricKey("mohawk_control_plane_placement_plans_total", labels)]++
	}
}

func (m *controlMetrics) setFederation(up bool) {
	m.mu.Lock()
	defer m.mu.Unlock()
	if up {
		m.federation = 1
	} else {
		m.federation = 0
	}
}

// render writes the Prometheus text exposition format.
func (m *controlMetrics) render() []byte {
	m.mu.Lock()
	defer m.mu.Unlock()
	var out bytes.Buffer
	emit := func(format string, args ...any) { fmt.Fprintf(&out, format, args...) }

	emit("# HELP mohawk_control_plane_http_requests_total Total control plane HTTP requests.\n")
	emit("# TYPE mohawk_control_plane_http_requests_total counter\n")
	keys := make([]string, 0, len(m.requests))
	for key := range m.requests {
		keys = append(keys, key)
	}
	sort.Strings(keys)
	for _, key := range keys {
		emit("%s %g\n", key, m.requests[key])
	}

	emit("# HELP mohawk_control_plane_nodes Registered nodes by state.\n")
	emit("# TYPE mohawk_control_plane_nodes gauge\n")
	nodeKeys := make([]string, 0, len(m.nodes))
	for key := range m.nodes {
		nodeKeys = append(nodeKeys, key)
	}
	sort.Strings(nodeKeys)
	for _, key := range nodeKeys {
		emit("%s %g\n", key, m.nodes[key])
	}

	emit("# HELP mohawk_control_plane_placement_plans_total Placement plan requests.\n")
	emit("# TYPE mohawk_control_plane_placement_plans_total counter\n")
	placementKeys := make([]string, 0, len(m.placements))
	for key := range m.placements {
		placementKeys = append(placementKeys, key)
	}
	sort.Strings(placementKeys)
	for _, key := range placementKeys {
		emit("%s %g\n", key, m.placements[key])
	}

	emit("# HELP mohawk_control_plane_federation_up 1 when the configured federation coordinator is reachable.\n")
	emit("# TYPE mohawk_control_plane_federation_up gauge\n")
	emit("mohawk_control_plane_federation_up %g\n", m.federation)
	return out.Bytes()
}

func metricKey(name string, labels map[string]string) string {
	keys := make([]string, 0, len(labels))
	for key := range labels {
		keys = append(keys, key)
	}
	sort.Strings(keys)
	out := name
	if len(keys) == 0 {
		return out
	}
	out += "{"
	for i, key := range keys {
		if i > 0 {
			out += ","
		}
		out += key + "=\"" + escapeLabel(labels[key]) + "\""
	}
	return out + "}"
}

func escapeLabel(value string) string {
	out := make([]byte, 0, len(value))
	for i := 0; i < len(value); i++ {
		switch value[i] {
		case '\\':
			out = append(out, '\\', '\\')
		case '"':
			out = append(out, '\\', '"')
		case '\n':
			out = append(out, '\\', 'n')
		default:
			out = append(out, value[i])
		}
	}
	return string(out)
}

func newServer(cfg serverConfig) (*server, error) {
	if cfg.logger == nil {
		cfg.logger = log.New(os.Stderr, "", log.LstdFlags)
	}
	if cfg.metrics == nil {
		cfg.metrics = newControlMetrics()
	}
	s := &server{
		cfg:        cfg,
		nodes:      map[string]*registeredNode{},
		federation: newFederationClient(cfg.federationdAddr, cfg.authToken),
		metrics:    cfg.metrics,
	}
	return s, nil
}

func newFederationClient(baseURL, token string) *federationClient {
	if baseURL == "" {
		return &federationClient{}
	}
	return &federationClient{
		baseURL: strings.TrimRight(baseURL, "/"),
		token:   token,
		http:    &http.Client{Timeout: 5 * time.Second},
	}
}

// run loads configuration, seeds the registry from the environment (none by
// default), and serves until SIGINT/SIGTERM or a bind error.
func run() error {
	cfg := serverConfig{
		addr:            envOrDefault("CONTROL_PLANE_ADDR", defaultAddr),
		federationdAddr: os.Getenv("FEDERATIOND_ADDR"),
		authToken:       os.Getenv("FL_AUTH_TOKEN"),
		pluginEnabled:   os.Getenv("PLUGIN_ENABLED") == "true",
		pluginTransport: envOrDefault("PLUGIN_TRANSPORT", "ggml-rpc"),
		logger:          log.New(os.Stderr, "", log.LstdFlags),
		metrics:         newControlMetrics(),
	}
	tlsConfig, err := tlscfg.Server("CONTROL_PLANE")
	if err != nil {
		return err
	}
	server, err := newServer(cfg)
	if err != nil {
		return err
	}

	ctx, stop := signal.NotifyContext(context.Background(), os.Interrupt, syscall.SIGTERM)
	defer stop()

	httpServer := &http.Server{
		Addr:              cfg.addr,
		Handler:           server,
		ReadHeaderTimeout: 5 * time.Second,
		ReadTimeout:       30 * time.Second,
		WriteTimeout:      30 * time.Second,
		IdleTimeout:       60 * time.Second,
		TLSConfig:         tlsConfig,
	}
	listen := httpServer.ListenAndServe
	if tlsConfig != nil {
		// Certificates live in TLSConfig; empty cert/key filenames are correct.
		listen = func() error { return httpServer.ListenAndServeTLS("", "") }
	}
	fmt.Printf("listening on %s (TLS/mTLS: %v)\n", cfg.addr, tlsConfig != nil)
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

func envOrDefault(key, fallback string) string {
	if value := os.Getenv(key); value != "" {
		return value
	}
	return fallback
}

func main() {
	if err := run(); err != nil {
		fmt.Fprintf(os.Stderr, "control-plane: %v\n", err)
		os.Exit(1)
	}
}

// ServeHTTP routes the control plane and records one metric per request.
func (s *server) ServeHTTP(w http.ResponseWriter, r *http.Request) {
	start := time.Now()
	recorder := &statusRecorder{ResponseWriter: w}
	defer func() {
		if recorder.status == 0 {
			recorder.status = http.StatusOK
		}
		s.metrics.inc("requests", map[string]string{
			"method": r.Method,
			"route":  routeLabel(r),
			"status": strconv.Itoa(recorder.status),
		})
		_ = time.Since(start)
	}()
	w.Header().Set("X-Request-ID", requestID(r))
	s.route().ServeHTTP(recorder, r)
}

func (s *server) route() http.Handler {
	mux := http.NewServeMux()
	mux.HandleFunc("/health", s.handleHealth)
	mux.HandleFunc("/ready", s.handleReady)
	mux.HandleFunc("/version", s.handleVersion)
	mux.HandleFunc("/metrics", s.handleMetrics)

	mux.HandleFunc("/api/federation/status", s.handleFederationStatus)
	mux.HandleFunc("/api/federation/metrics", s.handleFederationMetrics)
	mux.HandleFunc("/api/plugin/status", s.handlePluginStatus)

	mux.HandleFunc("/api/nodes", s.handleNodes)
	mux.HandleFunc("/api/nodes/", s.handleNodeByID)
	mux.HandleFunc("/api/placement/plan", s.handlePlacementPlan)
	mux.HandleFunc("/api/placement/validate", s.handlePlacementValidate)

	mux.HandleFunc("/", s.handleNotFound)
	return mux
}

type statusRecorder struct {
	http.ResponseWriter
	status      int
	wroteHeader bool
}

func (r *statusRecorder) WriteHeader(status int) {
	if r.wroteHeader {
		return
	}
	r.wroteHeader = true
	r.status = status
	r.ResponseWriter.WriteHeader(status)
}

func (r *statusRecorder) Write(body []byte) (int, error) {
	if !r.wroteHeader {
		r.WriteHeader(http.StatusOK)
	}
	n, err := r.ResponseWriter.Write(body)
	return n, err
}

func routeLabel(r *http.Request) string {
	switch {
	case r.URL.Path == "/health":
		return "/health"
	case r.URL.Path == "/ready":
		return "/ready"
	case r.URL.Path == "/version":
		return "/version"
	case r.URL.Path == "/metrics":
		return "/metrics"
	case r.URL.Path == "/api/federation/status":
		return "/api/federation/status"
	case r.URL.Path == "/api/federation/metrics":
		return "/api/federation/metrics"
	case r.URL.Path == "/api/plugin/status":
		return "/api/plugin/status"
	case r.URL.Path == "/api/nodes":
		return "/api/nodes"
	case strings.HasPrefix(r.URL.Path, "/api/nodes/"):
		return "/api/nodes/{id}"
	case r.URL.Path == "/api/placement/plan":
		return "/api/placement/plan"
	case r.URL.Path == "/api/placement/validate":
		return "/api/placement/validate"
	default:
		return "/"
	}
}

func requestID(r *http.Request) string {
	if candidate := strings.TrimSpace(r.Header.Get("X-Request-ID")); candidate != "" && len(candidate) <= 128 {
		return candidate
	}
	buf := make([]byte, 16)
	if _, err := rand.Read(buf); err != nil {
		return fmt.Sprintf("req-%d", time.Now().UnixNano())
	}
	return hex.EncodeToString(buf)
}

func writeJSON(w http.ResponseWriter, status int, payload any) {
	w.Header().Set("Content-Type", "application/json")
	w.WriteHeader(status)
	_ = json.NewEncoder(w).Encode(payload)
}

func writeError(w http.ResponseWriter, status int, code, message string) {
	writeJSON(w, status, map[string]string{"error": code, "message": message})
}

func methodNotAllowed(w http.ResponseWriter, allowed string) {
	w.Header().Set("Allow", allowed)
	writeError(w, http.StatusMethodNotAllowed, "method_not_allowed", "method not allowed; expected "+allowed)
}

func decodeJSON(data []byte, dst any) error {
	decoder := json.NewDecoder(bytes.NewReader(data))
	if err := decoder.Decode(dst); err != nil {
		return err
	}
	if err := decoder.Decode(&struct{}{}); !errors.Is(err, io.EOF) {
		return errors.New("body must contain a single JSON value")
	}
	return nil
}

func readLimitedBody(r *http.Request, limit int64) ([]byte, error) {
	body, err := io.ReadAll(io.LimitReader(r.Body, limit+1))
	if err != nil {
		return nil, errors.New("failed to read request body")
	}
	if int64(len(body)) > limit {
		return nil, fmt.Errorf("request body exceeds %d bytes", limit)
	}
	return bytes.TrimSpace(body), nil
}

// --- operational endpoints ----------------------------------------------

func (s *server) handleHealth(w http.ResponseWriter, r *http.Request) {
	if r.Method != http.MethodGet {
		methodNotAllowed(w, http.MethodGet)
		return
	}
	writeJSON(w, http.StatusOK, map[string]any{
		"status":  "ok",
		"service": "mohawk-fabric-control-plane",
		"version": controlPlaneVersion,
		"time":    time.Now().UTC(),
	})
}

func (s *server) handleReady(w http.ResponseWriter, r *http.Request) {
	if r.Method != http.MethodGet {
		methodNotAllowed(w, http.MethodGet)
		return
	}
	s.mu.RLock()
	healthy, total := 0, len(s.nodes)
	for _, node := range s.nodes {
		if node.State == "healthy" {
			healthy++
		}
	}
	s.mu.RUnlock()
	if healthy == 0 {
		writeJSON(w, http.StatusServiceUnavailable, map[string]any{
			"status":      "unready",
			"reason":      "no healthy nodes",
			"healthy":     0,
			"total_nodes": total,
		})
		return
	}
	writeJSON(w, http.StatusOK, map[string]any{
		"status":      "ok",
		"healthy":     healthy,
		"total_nodes": total,
	})
}

func (s *server) handleVersion(w http.ResponseWriter, r *http.Request) {
	if r.Method != http.MethodGet {
		methodNotAllowed(w, http.MethodGet)
		return
	}
	federation := "disabled"
	if s.cfg.federationdAddr != "" {
		federation = "configured"
	}
	plugin := "disabled"
	if s.cfg.pluginEnabled {
		plugin = "configured"
	}
	writeJSON(w, http.StatusOK, map[string]any{
		"name":              productName,
		"version":           controlPlaneVersion,
		"contract_version":  contractVersion,
		"default_transport": "ggml-rpc",
		"plugin":            plugin,
		"federation":        federation,
	})
}

func (s *server) handleMetrics(w http.ResponseWriter, r *http.Request) {
	if r.Method != http.MethodGet {
		methodNotAllowed(w, http.MethodGet)
		return
	}
	s.refreshNodeGauges()
	w.Header().Set("Content-Type", "text/plain; version=0.0.4; charset=utf-8")
	w.WriteHeader(http.StatusOK)
	_, _ = w.Write(s.metrics.render())
}

// refreshNodeGauges recomputes the per-state node gauge from the registry.
func (s *server) refreshNodeGauges() {
	s.mu.RLock()
	counts := map[string]int{"healthy": 0, "unhealthy": 0}
	for _, node := range s.nodes {
		counts[node.State]++
	}
	s.mu.RUnlock()
	s.metrics.mu.Lock()
	defer s.metrics.mu.Unlock()
	for state, value := range counts {
		s.metrics.nodes[metricKey("mohawk_control_plane_nodes", map[string]string{"state": state})] = float64(value)
	}
}

func (s *server) handleNotFound(w http.ResponseWriter, r *http.Request) {
	writeError(w, http.StatusNotFound, "not_found", "unknown endpoint: "+r.URL.Path)
}

// --- node registry -------------------------------------------------------

func (s *server) handleNodes(w http.ResponseWriter, r *http.Request) {
	switch r.Method {
	case http.MethodGet:
		s.mu.RLock()
		nodes := make([]*registeredNode, 0, len(s.nodes))
		for _, node := range s.nodes {
			clone := *node
			nodes = append(nodes, &clone)
		}
		s.mu.RUnlock()
		sort.Slice(nodes, func(i, j int) bool { return nodes[i].NodeID < nodes[j].NodeID })
		writeJSON(w, http.StatusOK, map[string]any{"nodes": nodes, "count": len(nodes)})
	case http.MethodPost:
		body, err := readLimitedBody(r, maxBodyBytes)
		if err != nil {
			writeError(w, http.StatusBadRequest, "invalid_request", err.Error())
			return
		}
		var manifest nodeManifest
		if err := decodeStrict(body, &manifest); err != nil {
			writeError(w, http.StatusBadRequest, "invalid_request", "invalid node manifest: "+err.Error())
			return
		}
		node, err := manifest.node()
		if err != nil {
			writeError(w, http.StatusBadRequest, "invalid_request", err.Error())
			return
		}
		s.mu.Lock()
		if _, exists := s.nodes[node.NodeID]; exists {
			s.mu.Unlock()
			writeError(w, http.StatusConflict, "duplicate_node", "node "+node.NodeID+" is already registered")
			return
		}
		s.nodes[node.NodeID] = node
		s.mu.Unlock()
		writeJSON(w, http.StatusCreated, node)
	default:
		methodNotAllowed(w, http.MethodGet+", "+http.MethodPost)
	}
}

func (s *server) handleNodeByID(w http.ResponseWriter, r *http.Request) {
	rest := strings.TrimPrefix(r.URL.Path, "/api/nodes/")
	if strings.HasSuffix(rest, "/health") {
		s.handleNodeHealth(w, r)
		return
	}
	nodeID := strings.TrimSuffix(rest, "/health")
	if nodeID == "" || strings.Contains(nodeID, "/") {
		writeError(w, http.StatusNotFound, "not_found", "unknown endpoint")
		return
	}
	switch r.Method {
	case http.MethodGet:
		s.mu.RLock()
		node, ok := s.nodes[nodeID]
		s.mu.RUnlock()
		if !ok {
			writeError(w, http.StatusNotFound, "not_found", "node not found: "+nodeID)
			return
		}
		clone := *node
		writeJSON(w, http.StatusOK, clone)
	case http.MethodDelete:
		s.mu.Lock()
		_, ok := s.nodes[nodeID]
		if ok {
			delete(s.nodes, nodeID)
		}
		s.mu.Unlock()
		if !ok {
			writeError(w, http.StatusNotFound, "not_found", "node not found: "+nodeID)
			return
		}
		w.WriteHeader(http.StatusNoContent)
	default:
		methodNotAllowed(w, http.MethodGet+", "+http.MethodDelete)
	}
}

// handleNodeHealth flips a registered node's state for failover drills and
// operational maintenance. It is an internal control-plane operation.
func (s *server) handleNodeHealth(w http.ResponseWriter, r *http.Request) {
	if r.Method != http.MethodPost {
		methodNotAllowed(w, http.MethodPost)
		return
	}
	rest := strings.TrimPrefix(r.URL.Path, "/api/nodes/")
	nodeID := strings.TrimSuffix(rest, "/health")
	if nodeID == "" || strings.Contains(nodeID, "/") {
		writeError(w, http.StatusNotFound, "not_found", "unknown endpoint")
		return
	}
	body, err := readLimitedBody(r, maxBodyBytes)
	if err != nil {
		writeError(w, http.StatusBadRequest, "invalid_request", err.Error())
		return
	}
	var request struct {
		State  string `json:"state"`
		Reason string `json:"reason"`
	}
	if err := decodeJSON(body, &request); err != nil {
		writeError(w, http.StatusBadRequest, "invalid_request", "invalid health body: "+err.Error())
		return
	}
	if request.State != "healthy" && request.State != "unhealthy" {
		writeError(w, http.StatusBadRequest, "invalid_request", "state must be healthy or unhealthy")
		return
	}
	s.mu.Lock()
	node, ok := s.nodes[nodeID]
	if !ok {
		s.mu.Unlock()
		writeError(w, http.StatusNotFound, "not_found", "node not found: "+nodeID)
		return
	}
	node.State = request.State
	node.UpdatedAt = time.Now().UTC()
	if request.State == "unhealthy" && strings.TrimSpace(request.Reason) != "" {
		// Reason is intentionally not persisted on the node to keep the
		// registry schema stable; operators can read it from logs/audit.
		_ = request.Reason
	}
	s.mu.Unlock()
	clone := *node
	writeJSON(w, http.StatusOK, clone)
}

// decodeStrict decodes one JSON value with unknown fields rejected, matching
// the bridge schemas' additionalProperties:false.
func decodeStrict(data []byte, dst any) error {
	decoder := json.NewDecoder(bytes.NewReader(data))
	decoder.DisallowUnknownFields()
	if err := decoder.Decode(dst); err != nil {
		return err
	}
	if err := decoder.Decode(&struct{}{}); !errors.Is(err, io.EOF) {
		return errors.New("body must contain a single JSON value")
	}
	return nil
}

func (m nodeManifest) node() (*registeredNode, error) {
	if m.Schema != "mohawk.node_manifest" {
		return nil, errors.New("schema must be \"mohawk.node_manifest\"")
	}
	nodeID := strings.TrimSpace(m.NodeID)
	if nodeID == "" {
		return nil, errors.New("node_id is required")
	}
	if _, err := time.Parse(time.RFC3339, m.CreatedAt); err != nil {
		return nil, errors.New("created_at must be an RFC3339 date-time")
	}
	if err := validateCapabilities(m.Capabilities); err != nil {
		return nil, err
	}
	return &registeredNode{
		NodeID:       nodeID,
		CreatedAt:    m.CreatedAt,
		Capabilities: m.Capabilities,
		State:        "healthy",
		UpdatedAt:    time.Now().UTC(),
	}, nil
}

func validateCapabilities(capabilities capabilities) error {
	if strings.TrimSpace(capabilities.OS) == "" {
		return errors.New("capabilities.os is required")
	}
	if strings.TrimSpace(capabilities.Arch) == "" {
		return errors.New("capabilities.arch is required")
	}
	if capabilities.CPUCores < 1 {
		return errors.New("capabilities.cpu_cores must be at least 1")
	}
	if capabilities.RamBytes < 1 {
		return errors.New("capabilities.ram_bytes must be at least 1")
	}
	if capabilities.MaxModelBytes < 0 {
		return errors.New("capabilities.max_model_bytes must be non-negative")
	}
	if capabilities.MaxLayers < 1 {
		return errors.New("capabilities.max_layers must be at least 1")
	}
	seen := map[string]struct{}{}
	for _, transport := range capabilities.Transports {
		if transport != "ggml-rpc" && transport != "afxd" {
			return fmt.Errorf("capabilities.transports contains unsupported transport %q", transport)
		}
		seen[transport] = struct{}{}
	}
	if len(seen) == 0 {
		return errors.New("capabilities.transports must contain at least one transport")
	}
	for _, accelerator := range capabilities.Accelerators {
		switch accelerator.Kind {
		case "cpu", "cuda", "rocm", "vulkan", "metal", "npu":
		default:
			return fmt.Errorf("capabilities.accelerators contains unsupported kind %q", accelerator.Kind)
		}
	}
	return nil
}

// --- placement -----------------------------------------------------------

type placementCandidate struct {
	NodeID        string `json:"node_id"`
	MaxLayers     int    `json:"max_layers"`
	MaxModelBytes int64  `json:"max_model_bytes"`
	Transport     string `json:"transport"`
	Healthy       *bool  `json:"healthy,omitempty"`
}

type placementPlanRequest struct {
	ModelDigest string               `json:"model_digest"`
	TotalLayers int                  `json:"total_layers"`
	WeightBytes int64                `json:"weight_bytes"`
	Mode        string               `json:"mode"`
	Nodes       []placementCandidate `json:"nodes,omitempty"`
}

type placementValidateRequest struct {
	Schema      string           `json:"schema"`
	PlanID      string           `json:"plan_id"`
	CreatedAt   string           `json:"created_at"`
	ModelDigest string           `json:"model_digest"`
	TotalLayers int              `json:"total_layers"`
	Nodes       []placementShard `json:"nodes"`
}

type placementShard struct {
	NodeID      string `json:"node_id"`
	LayerStart  int    `json:"layer_start"`
	LayerEnd    int    `json:"layer_end"`
	WeightBytes int64  `json:"weight_bytes"`
	Transport   string `json:"transport"`
}

func (s *server) handlePlacementPlan(w http.ResponseWriter, r *http.Request) {
	if r.Method != http.MethodPost {
		methodNotAllowed(w, http.MethodPost)
		return
	}
	body, err := readLimitedBody(r, maxBodyBytes)
	if err != nil {
		writeError(w, http.StatusBadRequest, "invalid_request", err.Error())
		return
	}
	var request placementPlanRequest
	if err := decodeJSON(body, &request); err != nil {
		writeError(w, http.StatusBadRequest, "invalid_request", "invalid placement request: "+err.Error())
		return
	}
	mode := placement.Mode(request.Mode)
	if mode == "" {
		mode = placement.ModeSharded
	}

	candidates := request.Nodes
	if len(candidates) == 0 {
		s.mu.RLock()
		for _, node := range s.nodes {
			healthy := node.State == "healthy"
			candidates = append(candidates, placementCandidate{
				NodeID:        node.NodeID,
				MaxLayers:     node.Capabilities.MaxLayers,
				MaxModelBytes: node.Capabilities.MaxModelBytes,
				Transport:     firstTransport(node.Capabilities.Transports),
				Healthy:       &healthy,
			})
		}
		s.mu.RUnlock()
	}
	converted := make([]placement.Candidate, 0, len(candidates))
	for _, candidate := range candidates {
		healthy := candidate.Healthy == nil || *candidate.Healthy
		converted = append(converted, placement.Candidate{
			NodeID:        candidate.NodeID,
			MaxLayers:     candidate.MaxLayers,
			MaxModelBytes: candidate.MaxModelBytes,
			Transport:     candidate.Transport,
			Healthy:       healthy,
		})
	}

	plan, err := placement.BuildPlan(placement.BuildOptions{
		ModelDigest: request.ModelDigest,
		TotalLayers: request.TotalLayers,
		WeightBytes: request.WeightBytes,
		Mode:        mode,
		Candidates:  converted,
	})
	if err != nil {
		code, message := placement.ErrorMessage(err)
		s.metrics.inc("placements", map[string]string{"result": "error"})
		writeError(w, http.StatusUnprocessableEntity, code, message)
		return
	}
	s.metrics.inc("placements", map[string]string{"result": "ok"})
	writeJSON(w, http.StatusOK, map[string]any{
		"plan":       plan,
		"plan_id":    plan.PlanID,
		"executable": mode == placement.ModeReplicas,
		"mode":       string(mode),
	})
}

func firstTransport(transports []string) string {
	if len(transports) == 0 {
		return "ggml-rpc"
	}
	return transports[0]
}

func (s *server) handlePlacementValidate(w http.ResponseWriter, r *http.Request) {
	if r.Method != http.MethodPost {
		methodNotAllowed(w, http.MethodPost)
		return
	}
	body, err := readLimitedBody(r, maxBodyBytes)
	if err != nil {
		writeError(w, http.StatusBadRequest, "invalid_request", err.Error())
		return
	}
	var document placementValidateRequest
	if err := decodeJSON(body, &document); err != nil {
		writeError(w, http.StatusBadRequest, "invalid_request", "invalid placement plan: "+err.Error())
		return
	}
	if document.Schema != SchemaPlacement {
		writeJSON(w, http.StatusUnprocessableEntity, map[string]any{"valid": false, "errors": []string{fmt.Sprintf("schema must be %q", SchemaPlacement)}})
		return
	}
	if strings.TrimSpace(document.PlanID) == "" {
		writeJSON(w, http.StatusUnprocessableEntity, map[string]any{"valid": false, "errors": []string{"plan_id is required"}})
		return
	}
	if _, err := time.Parse(time.RFC3339, document.CreatedAt); err != nil {
		writeJSON(w, http.StatusUnprocessableEntity, map[string]any{"valid": false, "errors": []string{"created_at must be an RFC3339 date-time"}})
		return
	}
	problems := placement.ValidatePlan(placement.Plan{
		TotalLayers: document.TotalLayers,
		Nodes:       toPlacementShards(document.Nodes),
	})
	if len(problems) > 0 {
		writeJSON(w, http.StatusUnprocessableEntity, map[string]any{"valid": false, "errors": problems})
		return
	}
	writeJSON(w, http.StatusOK, map[string]any{"valid": true, "errors": []string{}})
}

const SchemaPlacement = "mohawk.placement_plan"

func toPlacementShards(shards []placementShard) []placement.Shard {
	out := make([]placement.Shard, len(shards))
	for index, shard := range shards {
		out[index] = placement.Shard(shard)
	}
	return out
}

// --- federation status ----------------------------------------------------

func (s *server) handleFederationStatus(w http.ResponseWriter, r *http.Request) {
	if r.Method != http.MethodGet {
		methodNotAllowed(w, http.MethodGet)
		return
	}
	if s.cfg.federationdAddr == "" {
		writeJSON(w, http.StatusOK, federationStatus{
			Enabled: false,
			State:   "disabled",
			Reason:  "FEDERATIOND_ADDR is not set",
		})
		return
	}
	ctx, cancel := context.WithTimeout(r.Context(), 3*time.Second)
	defer cancel()
	body, statusCode, err := s.federation.get(ctx, "/v1/federation/status")
	if err != nil {
		s.metrics.setFederation(false)
		w.Header().Set("Retry-After", "2")
		writeError(w, http.StatusServiceUnavailable, "federation_unavailable",
			"federation coordinator is unavailable: "+err.Error())
		return
	}
	if statusCode != http.StatusOK {
		s.metrics.setFederation(false)
		w.Header().Set("Retry-After", "2")
		writeError(w, http.StatusBadGateway, "federation_unavailable",
			fmt.Sprintf("federation coordinator returned HTTP %d", statusCode))
		return
	}
	s.metrics.setFederation(true)
	writeJSON(w, http.StatusOK, federationStatus{
		Enabled:           true,
		State:             "available",
		Coordinator:       s.cfg.federationdAddr,
		Healthy:           true,
		CoordinatorStatus: json.RawMessage(body),
	})
}

func (s *server) handleFederationMetrics(w http.ResponseWriter, r *http.Request) {
	if r.Method != http.MethodGet {
		methodNotAllowed(w, http.MethodGet)
		return
	}
	if s.cfg.federationdAddr == "" {
		writeJSON(w, http.StatusOK, map[string]any{"enabled": false, "metrics": map[string]int{}})
		return
	}
	ctx, cancel := context.WithTimeout(r.Context(), 3*time.Second)
	defer cancel()
	body, statusCode, err := s.federation.get(ctx, "/v1/federation/metrics")
	if err != nil || statusCode != http.StatusOK {
		s.metrics.setFederation(false)
		writeError(w, http.StatusServiceUnavailable, "federation_unavailable",
			"federation metrics are unavailable: "+err.Error())
		return
	}
	s.metrics.setFederation(true)
	writeJSON(w, http.StatusOK, map[string]any{"enabled": true, "metrics": json.RawMessage(body)})
}

func (s *server) handlePluginStatus(w http.ResponseWriter, r *http.Request) {
	if r.Method != http.MethodGet {
		methodNotAllowed(w, http.MethodGet)
		return
	}
	writeJSON(w, http.StatusOK, map[string]any{
		"configured": s.cfg.pluginEnabled,
		"transport":  s.cfg.pluginTransport,
		"required":   false,
		"note":       pluginNote,
	})
}

func (c *federationClient) get(ctx context.Context, path string) ([]byte, int, error) {
	if c == nil || c.baseURL == "" {
		return nil, 0, errors.New("federation coordinator is not configured")
	}
	request, err := http.NewRequestWithContext(ctx, http.MethodGet, c.baseURL+path, nil)
	if err != nil {
		return nil, 0, err
	}
	request.Header.Set("Accept", "application/json")
	if c.token != "" {
		request.Header.Set("Authorization", "Bearer "+c.token)
	}
	response, err := c.http.Do(request)
	if err != nil {
		return nil, 0, err
	}
	defer response.Body.Close()
	body, err := io.ReadAll(io.LimitReader(response.Body, 1<<20))
	if err != nil {
		return nil, response.StatusCode, err
	}
	return body, response.StatusCode, nil
}
