package gateway

import (
	"bytes"
	"context"
	"crypto/rand"
	"crypto/sha256"
	"crypto/subtle"
	"crypto/tls"
	"encoding/hex"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"log"
	"net"
	"net/http"
	"net/url"
	"os"
	"sort"
	"strconv"
	"strings"
	"sync"
	"time"

	"mohawk-fabric/control-plane/internal/placement"
)

const (
	federationStatusRoute  = "/api/federation/status"
	federationMetricsRoute = "/api/federation/metrics"
	federationRoundsLatest = "/api/federation/rounds/latest"
	jobsRoute              = "/api/jobs"
	pluginStatusRoute      = "/api/plugin/status"
)

// requestInfo carries per-request facts that the audit trail needs. It is
// stored in the request context and mutated by handlers before the response is
// written; the server middleware records it afterwards.
type requestInfo struct {
	RequestID     string
	Method        string
	Path          string
	RemoteAddr    string
	Route         string
	APIKeyID      string
	Model         string
	NodeID        string
	PlanID        string
	ErrorCode     string
	WorkerOutcome string
}

type infoKey struct{}

func requestInfoFrom(ctx context.Context) *requestInfo {
	info, _ := ctx.Value(infoKey{}).(*requestInfo)
	if info == nil {
		return &requestInfo{}
	}
	return info
}

// auditLog keeps an in-memory ring and optionally appends JSONL to a file. The
// file is append-only: entries are never rewritten or trimmed on disk.
type auditLog struct {
	mu      sync.RWMutex
	entries []auditEntry
	max     int
	file    *os.File
}

func newAuditLog(max int, path string) (*auditLog, error) {
	if max <= 0 {
		max = 1000
	}
	log := &auditLog{entries: make([]auditEntry, 0, max), max: max}
	if path == "" {
		return log, nil
	}
	file, err := os.OpenFile(path, os.O_CREATE|os.O_WRONLY|os.O_APPEND, 0o600)
	if err != nil {
		return nil, fmt.Errorf("open audit log %s: %w", path, err)
	}
	log.file = file
	return log, nil
}

func (a *auditLog) record(entry auditEntry) {
	a.mu.Lock()
	defer a.mu.Unlock()
	a.entries = append(a.entries, entry)
	if len(a.entries) > a.max {
		copy(a.entries, a.entries[len(a.entries)-a.max:])
		a.entries = a.entries[:a.max]
	}
	if a.file != nil {
		line, err := json.Marshal(entry)
		if err == nil {
			_, _ = a.file.Write(append(line, '\n'))
		}
	}
}

func (a *auditLog) list(limit int) []auditEntry {
	a.mu.RLock()
	defer a.mu.RUnlock()
	if limit <= 0 || limit > len(a.entries) {
		limit = len(a.entries)
	}
	out := make([]auditEntry, limit)
	copy(out, a.entries[len(a.entries)-limit:])
	return out
}

// Server is the Gateway. It is safe for concurrent use: node/model maps are
// guarded by RWMutex and the audit log by its own mutex.
type Server struct {
	cfg     Config
	mu      sync.RWMutex
	nodes   map[string]*Node
	models  map[string]*Model
	audit   *auditLog
	metrics *Metrics
	workers *WorkerClient
	client  *http.Client
	logger  *log.Logger

	probeCancel context.CancelFunc
}

// NewServer loads configuration, files and the audit log, and starts the
// background health prober. It returns an error (and starts nothing) when the
// configuration is not safe to run, e.g. no API key or an unreadable audit log.
func NewServer(cfg Config) (*Server, error) {
	if len(cfg.APIKeys) == 0 {
		return nil, errors.New("at least one API key is required (GATEWAY_API_KEYS)")
	}
	if cfg.RequestTimeout <= 0 {
		cfg.RequestTimeout = DefaultTimeoutMS * time.Millisecond
	}
	logger := cfg.Logger
	if logger == nil {
		logger = log.New(os.Stderr, "", log.LstdFlags)
	}
	audit, err := newAuditLog(1000, cfg.AuditLog)
	if err != nil {
		return nil, err
	}
	s := &Server{
		cfg:     cfg,
		nodes:   map[string]*Node{},
		models:  map[string]*Model{},
		audit:   audit,
		metrics: NewMetrics(),
		workers: NewWorkerClient(cfg.RequestTimeout, cfg.WorkerToken),
		client:  newControlPlaneClient(cfg.ControlPlaneTLS),
		logger:  logger,
	}
	if err := s.loadNodes(cfg.NodesFile); err != nil {
		return nil, err
	}
	if err := s.loadModels(cfg.ModelsFile); err != nil {
		return nil, err
	}
	probeCtx, cancel := context.WithCancel(context.Background())
	s.probeCancel = cancel
	go s.probeLoop(probeCtx)
	return s, nil
}

// Close stops the prober and closes the audit file.
func (s *Server) Close() error {
	if s.probeCancel != nil {
		s.probeCancel()
	}
	if s.audit.file != nil {
		return s.audit.file.Close()
	}
	return nil
}

// newControlPlaneClient returns the client used for control-plane proxies. When
// a TLS config is configured (https control plane with mTLS), it uses a private
// transport; otherwise it uses the default HTTP client.
func newControlPlaneClient(tlsConfig *tls.Config) *http.Client {
	if tlsConfig == nil {
		return &http.Client{Timeout: 5 * time.Second}
	}
	return &http.Client{
		Timeout: 5 * time.Second,
		Transport: &http.Transport{
			TLSClientConfig: tlsConfig,
			Proxy:           http.ProxyFromEnvironment,
		},
	}
}

func (s *Server) loadNodes(path string) error {
	if path == "" {
		return nil
	}
	data, err := os.ReadFile(path)
	if err != nil {
		return fmt.Errorf("read nodes file %s: %w", path, err)
	}
	var registrations []nodeInput
	if err := decodeJSON(data, &registrations); err != nil {
		return fmt.Errorf("parse nodes file %s: %w", path, err)
	}
	for _, input := range registrations {
		node, err := input.node()
		if err != nil {
			return fmt.Errorf("nodes file: %w", err)
		}
		s.mu.Lock()
		s.nodes[node.NodeID] = node
		s.mu.Unlock()
	}
	return nil
}

func (s *Server) loadModels(path string) error {
	if path == "" {
		return nil
	}
	data, err := os.ReadFile(path)
	if err != nil {
		return fmt.Errorf("read models file %s: %w", path, err)
	}
	var models []Model
	if err := decodeJSON(data, &models); err != nil {
		return fmt.Errorf("parse models file %s: %w", path, err)
	}
	for i := range models {
		if err := models[i].validate(); err != nil {
			return fmt.Errorf("models file: %w", err)
		}
	}
	s.mu.Lock()
	for i := range models {
		model := models[i]
		s.models[model.ModelID] = &model
	}
	s.mu.Unlock()
	return nil
}

// nodeInput accepts a bridge mohawk.node_manifest plus the Gateway-only url.
// The manifest itself remains schema-conforming; url is the extension the
// bridge does not carry.
type nodeInput struct {
	Schema       string       `json:"schema"`
	NodeID       string       `json:"node_id"`
	CreatedAt    string       `json:"created_at"`
	URL          string       `json:"url"`
	Capabilities capabilities `json:"capabilities"`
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

func (i nodeInput) node() (*Node, error) {
	if i.Schema != "mohawk.node_manifest" {
		return nil, errors.New("schema must be \"mohawk.node_manifest\"")
	}
	nodeID := strings.TrimSpace(i.NodeID)
	if nodeID == "" {
		return nil, errors.New("node_id is required")
	}
	transport := "ggml-rpc"
	if len(i.Capabilities.Transports) > 0 {
		transport = i.Capabilities.Transports[0]
	}
	if transport != "ggml-rpc" {
		return nil, fmt.Errorf("unsupported transport %q: the Gateway exposes the ggml-rpc HTTP worker contract", transport)
	}
	if i.URL == "" {
		return nil, errors.New("url is required (Gateway extension with the worker base URL)")
	}
	parsed, err := url.ParseRequestURI(i.URL)
	if err != nil || (parsed.Scheme != "http" && parsed.Scheme != "https") || parsed.Host == "" {
		return nil, fmt.Errorf("url %q must be an absolute http(s) URL", i.URL)
	}
	if i.Capabilities.MaxLayers <= 0 {
		return nil, errors.New("capabilities.max_layers must be greater than zero")
	}
	if i.Capabilities.MaxModelBytes < 0 {
		return nil, errors.New("capabilities.max_model_bytes must be non-negative")
	}
	if err := validateCapabilities(i.Capabilities); err != nil {
		return nil, err
	}
	return &Node{
		NodeID:        nodeID,
		URL:           strings.TrimRight(i.URL, "/"),
		Transport:     transport,
		MaxLayers:     i.Capabilities.MaxLayers,
		MaxModelBytes: i.Capabilities.MaxModelBytes,
		CPUCores:      i.Capabilities.CPUCores,
		RamBytes:      i.Capabilities.RamBytes,
		Healthy:       false,
		LastChecked:   time.Now().UTC(),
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

func (m *Model) validate() error {
	if strings.TrimSpace(m.ModelID) == "" {
		return errors.New("model_id is required")
	}
	if strings.TrimSpace(m.ModelDigest) == "" {
		return errors.New("model_digest is required")
	}
	if m.TotalLayers <= 0 {
		return fmt.Errorf("total_layers must be greater than zero for model %q", m.ModelID)
	}
	if m.WeightBytes < 0 {
		return fmt.Errorf("weight_bytes must be non-negative for model %q", m.ModelID)
	}
	return nil
}

type modelInput struct {
	ModelID     string `json:"model_id"`
	ModelDigest string `json:"model_digest"`
	TotalLayers int    `json:"total_layers"`
	WeightBytes int64  `json:"weight_bytes"`
}

func (i modelInput) model() (*Model, error) {
	model := &Model{
		ModelID:     strings.TrimSpace(i.ModelID),
		ModelDigest: strings.TrimSpace(i.ModelDigest),
		TotalLayers: i.TotalLayers,
		WeightBytes: i.WeightBytes,
		CreatedAt:   time.Now().UTC(),
	}
	if err := model.validate(); err != nil {
		return nil, err
	}
	return model, nil
}

// ServeHTTP routes every request, stamps a request id, and records one audit
// entry plus metrics after the handler returns.
func (s *Server) ServeHTTP(w http.ResponseWriter, r *http.Request) {
	info := &requestInfo{
		RequestID:  requestID(r),
		Method:     r.Method,
		Path:       r.URL.Path,
		RemoteAddr: remoteHost(r.RemoteAddr),
		Route:      routeLabel(r),
	}
	ctx := context.WithValue(r.Context(), infoKey{}, info)
	r = r.WithContext(ctx)
	start := time.Now()
	recorder := &statusRecorder{ResponseWriter: w}
	defer func() {
		if recorder.status == 0 {
			recorder.status = http.StatusOK
		}
		s.recordAudit(info, recorder.status, time.Since(start))
		s.metrics.inc("mohawk_gateway_http_requests_total", map[string]string{
			"method": info.Method,
			"route":  info.Route,
			"status": strconv.Itoa(recorder.status),
		})
		s.metrics.observe("mohawk_gateway_request_duration_seconds", map[string]string{
			"method": info.Method,
			"route":  info.Route,
		}, time.Since(start))
	}()
	w.Header().Set("X-Request-ID", info.RequestID)

	s.route().ServeHTTP(recorder, r)
}

func (s *Server) route() http.Handler {
	mux := http.NewServeMux()
	// Public operational endpoints (no client auth).
	mux.HandleFunc("/health", s.handleHealth)
	mux.HandleFunc("/ready", s.handleReady)
	mux.HandleFunc("/version", s.handleVersion)
	mux.HandleFunc("/metrics", s.handleMetrics)

	// Client-facing OpenAI surface.
	mux.HandleFunc("/v1/chat/completions", s.withAPIKey(s.handleChatCompletions))
	mux.HandleFunc("/v1/models", s.withAPIKey(s.handleOpenAIModels))

	// Informational federation/plugin status (client key, no admin needed).
	mux.HandleFunc(federationStatusRoute, s.withAPIKey(s.handleFederationStatus))
	mux.HandleFunc(federationMetricsRoute, s.withAPIKey(s.handleFederationMetrics))
	mux.HandleFunc(federationRoundsLatest, s.withAPIKey(s.handleFederationRoundLatest))
	mux.HandleFunc(pluginStatusRoute, s.withAPIKey(s.handlePluginStatus))

	// Job history is derived from the append-only audit ring and is operator
	// data (model/node/error detail), so it follows /api/audit: admin key when
	// GATEWAY_ADMIN_KEY is set, client key in trusted mode.
	mux.HandleFunc(jobsRoute, s.withAPIKey(s.withAdmin(s.handleJobs)))

	// Operator surface: admin key when configured, otherwise the gateway is
	// treated as trusted and bound to loopback by default.
	mux.HandleFunc("/api/nodes", s.withAPIKey(s.withAdmin(s.handleNodes)))
	mux.HandleFunc("/api/nodes/", s.withAPIKey(s.withAdmin(s.handleNodeByID)))
	mux.HandleFunc("/api/models", s.withAPIKey(s.withAdmin(s.handleAdminModels)))
	mux.HandleFunc("/api/models/", s.withAPIKey(s.withAdmin(s.handleModelByID)))
	mux.HandleFunc("/api/audit", s.withAPIKey(s.withAdmin(s.handleAudit)))
	mux.HandleFunc("/api/placement/plan", s.withAPIKey(s.withAdmin(s.handlePlacementPlan)))
	mux.HandleFunc("/api/placement/validate", s.withAPIKey(s.withAdmin(s.handlePlacementValidate)))

	mux.HandleFunc("/", s.handleNotFound)
	return mux
}

func (s *Server) withAPIKey(next http.HandlerFunc) http.HandlerFunc {
	return func(w http.ResponseWriter, r *http.Request) {
		key, ok := extractAPIKey(r)
		if !ok || !s.validKey(key) {
			writeOpenAIError(w, http.StatusUnauthorized, "invalid_api_key",
				"Missing or invalid API key. Send X-API-Key: <api-key> or Authorization: Bearer <api-key>", "")
			return
		}
		requestInfoFrom(r.Context()).APIKeyID = apiKeyID(key)
		next(w, r)
	}
}

func (s *Server) withAdmin(next http.HandlerFunc) http.HandlerFunc {
	if s.cfg.AdminKey == "" {
		// Trusted mode: the gateway is expected to be bound to loopback or a
		// private network. Set GATEWAY_ADMIN_KEY to require an operator key.
		return next
	}
	return func(w http.ResponseWriter, r *http.Request) {
		key := r.Header.Get("X-Admin-Key")
		if subtle.ConstantTimeCompare([]byte(key), []byte(s.cfg.AdminKey)) != 1 {
			writeOpenAIError(w, http.StatusUnauthorized, "admin_unauthorized",
				"Missing or invalid X-Admin-Key for this operator endpoint.", "")
			return
		}
		next(w, r)
	}
}

func (s *Server) validKey(key string) bool {
	valid := false
	for _, candidate := range s.cfg.APIKeys {
		if subtle.ConstantTimeCompare([]byte(key), []byte(candidate)) == 1 {
			valid = true
		}
	}
	return valid
}

// extractAPIKey accepts X-API-Key or an Authorization Bearer scheme.
// The scheme is case-insensitive; the token itself is opaque.
func extractAPIKey(r *http.Request) (string, bool) {
	if key := strings.TrimSpace(r.Header.Get("X-API-Key")); key != "" {
		return key, true
	}
	parts := strings.Fields(r.Header.Get("Authorization"))
	if len(parts) == 2 && strings.EqualFold(parts[0], "Bearer") && parts[1] != "" {
		return parts[1], true
	}
	return "", false
}

func requestID(r *http.Request) string {
	if candidate := strings.TrimSpace(r.Header.Get("X-Request-ID")); candidate != "" && len(candidate) <= 128 && isPrintable(candidate) {
		return candidate
	}
	buf := make([]byte, 16)
	if _, err := rand.Read(buf); err != nil {
		return fmt.Sprintf("req-%d", time.Now().UnixNano())
	}
	return hex.EncodeToString(buf)
}

func isPrintable(value string) bool {
	for i := 0; i < len(value); i++ {
		if value[i] < 0x20 || value[i] > 0x7e {
			return false
		}
	}
	return true
}

func remoteHost(remoteAddr string) string {
	host, _, err := net.SplitHostPort(remoteAddr)
	if err != nil {
		return remoteAddr
	}
	return host
}

// routeLabel returns a low-cardinality route label for metrics.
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
	case r.URL.Path == "/v1/chat/completions":
		return "/v1/chat/completions"
	case r.URL.Path == "/v1/models":
		return "/v1/models"
	case r.URL.Path == "/api/nodes":
		return "/api/nodes"
	case strings.HasPrefix(r.URL.Path, "/api/nodes/"):
		return "/api/nodes/{id}"
	case r.URL.Path == "/api/models":
		return "/api/models"
	case strings.HasPrefix(r.URL.Path, "/api/models/"):
		return "/api/models/{id}"
	case r.URL.Path == "/api/audit":
		return "/api/audit"
	case r.URL.Path == "/api/placement/plan":
		return "/api/placement/plan"
	case r.URL.Path == "/api/placement/validate":
		return "/api/placement/validate"
	case r.URL.Path == federationStatusRoute:
		return "/api/federation/status"
	case r.URL.Path == federationMetricsRoute:
		return "/api/federation/metrics"
	case r.URL.Path == federationRoundsLatest:
		return "/api/federation/rounds/latest"
	case r.URL.Path == jobsRoute:
		return "/api/jobs"
	case r.URL.Path == pluginStatusRoute:
		return "/api/plugin/status"
	default:
		return "/"
	}
}

type statusRecorder struct {
	http.ResponseWriter
	status      int
	wroteHeader bool
	bytes       int64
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
	r.bytes += int64(n)
	return n, err
}

// Flush delegates to the underlying writer so streaming responses are not
// buffered by the recorder. Without it the wrapper hides the http.Flusher
// capability and an SSE stream would be sent only when the handler returns.
func (r *statusRecorder) Flush() {
	if flusher, ok := r.ResponseWriter.(http.Flusher); ok {
		flusher.Flush()
	}
}

func (s *Server) recordAudit(info *requestInfo, status int, duration time.Duration) {
	entry := auditEntry{
		Timestamp:     time.Now().UTC(),
		RequestID:     info.RequestID,
		Method:        info.Method,
		Path:          info.Path,
		Status:        status,
		DurationMS:    duration.Milliseconds(),
		ClientIP:      info.RemoteAddr,
		APIKeyID:      info.APIKeyID,
		Model:         info.Model,
		NodeID:        info.NodeID,
		PlanID:        info.PlanID,
		ErrorCode:     info.ErrorCode,
		WorkerOutcome: info.WorkerOutcome,
	}
	s.audit.record(entry)
}

// decodeJSON decodes exactly one JSON value and rejects trailing data.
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

func writeJSON(w http.ResponseWriter, status int, payload any) {
	w.Header().Set("Content-Type", "application/json")
	w.WriteHeader(status)
	_ = json.NewEncoder(w).Encode(payload)
}

func writeOpenAIError(w http.ResponseWriter, status int, code, message, param string) {
	codeType := "api_error"
	switch {
	case status == http.StatusUnauthorized:
		codeType = "authentication_error"
	case status == http.StatusBadRequest:
		codeType = "invalid_request_error"
	case status == http.StatusNotFound:
		codeType = "not_found"
	}
	errorObject := map[string]any{
		"message": message,
		"type":    codeType,
		"code":    code,
	}
	if param != "" {
		errorObject["param"] = param
	}
	if status == http.StatusBadGateway || status == http.StatusServiceUnavailable || status == http.StatusGatewayTimeout {
		w.Header().Set("Retry-After", "2")
	}
	writeJSON(w, status, map[string]any{"error": errorObject})
}

func methodNotAllowed(w http.ResponseWriter, allowed string) {
	w.Header().Set("Allow", allowed)
	writeOpenAIError(w, http.StatusMethodNotAllowed, "method_not_allowed",
		"method not allowed; expected "+allowed, "")
}

func readLimitedBody(r *http.Request, limit int) ([]byte, error) {
	body, err := io.ReadAll(io.LimitReader(r.Body, int64(limit)+1))
	if err != nil {
		return nil, errors.New("failed to read request body")
	}
	if len(body) > limit {
		return nil, fmt.Errorf("request body exceeds %d bytes", limit)
	}
	return bytes.TrimSpace(body), nil
}

// handleHealth is a liveness probe: it does not check workers so the gateway
// can be diagnosed when every worker is down.
func (s *Server) handleHealth(w http.ResponseWriter, r *http.Request) {
	if r.Method != http.MethodGet {
		methodNotAllowed(w, http.MethodGet)
		return
	}
	writeJSON(w, http.StatusOK, map[string]any{
		"status":  "ok",
		"service": "mohawk-gateway",
		"version": Version,
		"time":    time.Now().UTC(),
	})
}

// handleReady reports whether at least one worker is reachable right now.
func (s *Server) handleReady(w http.ResponseWriter, r *http.Request) {
	if r.Method != http.MethodGet {
		methodNotAllowed(w, http.MethodGet)
		return
	}
	ctx, cancel := context.WithTimeout(r.Context(), 3*time.Second)
	defer cancel()
	healthy := s.probeAll(ctx)
	s.mu.RLock()
	total := len(s.nodes)
	s.mu.RUnlock()
	if healthy == 0 {
		writeJSON(w, http.StatusServiceUnavailable, map[string]any{
			"status":        "unready",
			"reason":        "no healthy workers",
			"healthy_nodes": 0,
			"total_nodes":   total,
		})
		return
	}
	writeJSON(w, http.StatusOK, map[string]any{
		"status":        "ok",
		"healthy_nodes": healthy,
		"total_nodes":   total,
	})
}

func (s *Server) handleVersion(w http.ResponseWriter, r *http.Request) {
	if r.Method != http.MethodGet {
		methodNotAllowed(w, http.MethodGet)
		return
	}
	federation := "disabled"
	if s.cfg.ControlPlaneURL != "" || s.cfg.FederationURL != "" {
		federation = "configured"
	}
	writeJSON(w, http.StatusOK, map[string]any{
		"name":              ProductName,
		"version":           Version,
		"contract_version":  ContractVer,
		"default_transport": DefaultTransport,
		"plugin":            "optional",
		"federation":        federation,
	})
}

func (s *Server) handleMetrics(w http.ResponseWriter, r *http.Request) {
	if r.Method != http.MethodGet {
		methodNotAllowed(w, http.MethodGet)
		return
	}
	w.Header().Set("Content-Type", "text/plain; version=0.0.4; charset=utf-8")
	w.WriteHeader(http.StatusOK)
	_, _ = w.Write(s.metrics.render())
}

func (s *Server) handleNotFound(w http.ResponseWriter, r *http.Request) {
	writeOpenAIError(w, http.StatusNotFound, "not_found", "unknown endpoint: "+r.URL.Path, "")
}

// --- chat completions ---------------------------------------------------

func (s *Server) handleChatCompletions(w http.ResponseWriter, r *http.Request) {
	info := requestInfoFrom(r.Context())
	if r.Method != http.MethodPost {
		methodNotAllowed(w, http.MethodPost)
		return
	}
	body, err := readLimitedBody(r, MaxBodyBytes)
	if err != nil {
		info.ErrorCode = "invalid_request"
		writeOpenAIError(w, http.StatusBadRequest, "invalid_request", err.Error(), "")
		return
	}
	req, parseErr := parseChatRequest(body)
	if parseErr != nil {
		failure, ok := parseErr.(*chatParseError)
		if !ok {
			info.ErrorCode = "internal_error"
			writeOpenAIError(w, http.StatusInternalServerError, "internal_error", parseErr.Error(), "")
			return
		}
		info.ErrorCode = failure.code
		writeOpenAIError(w, failure.status, failure.code, failure.message, failure.param)
		return
	}
	info.Model = req.Model

	model, ok := s.getModel(req.Model)
	if !ok {
		info.ErrorCode = "model_not_found"
		writeOpenAIError(w, http.StatusNotFound, "model_not_found",
			fmt.Sprintf("model %q is not registered; register it with POST /api/models", req.Model), "model")
		return
	}
	if problem := s.capacityProblem(model); problem != "" {
		info.ErrorCode = problem
		s.metrics.inc("mohawk_gateway_placement_plans_total", map[string]string{"result": "error"})
		writeOpenAIError(w, http.StatusServiceUnavailable, problem, s.capacityMessage(model, problem), "model")
		return
	}

	plan, err := s.placementForModel(model)
	if err != nil {
		code, message := placement.ErrorMessage(err)
		s.metrics.inc("mohawk_gateway_placement_plans_total", map[string]string{"result": "error"})
		if code == "no_eligible_nodes" {
			info.ErrorCode = "worker_unavailable"
			writeOpenAIError(w, http.StatusServiceUnavailable, "worker_unavailable",
				"no healthy worker can serve the full model: "+message, "model")
		} else {
			info.ErrorCode = "model_not_placeable"
			writeOpenAIError(w, http.StatusServiceUnavailable, "model_not_placeable", message, "model")
		}
		return
	}
	s.metrics.inc("mohawk_gateway_placement_plans_total", map[string]string{"result": "ok"})

	node := s.selectExecutionNode(plan)
	if node == nil {
		info.ErrorCode = "worker_unavailable"
		writeOpenAIError(w, http.StatusServiceUnavailable, "worker_unavailable",
			"no healthy worker could serve the full model; add a worker with sufficient max_layers/max_model_bytes", "model")
		return
	}
	info.NodeID = node.NodeID
	info.PlanID = plan.PlanID

	job := s.buildJob(info, req, model, plan)
	result, workerErr := s.workers.infer(r.Context(), *node, job)
	if workerErr != nil {
		info.WorkerOutcome = workerErr.Code
		s.metrics.inc("mohawk_gateway_inference_attempts_total", map[string]string{
			"worker_id": node.NodeID,
			"outcome":   workerErr.Code,
		})
		s.metrics.inc("mohawk_gateway_upstream_errors_total", map[string]string{"code": workerErr.Code})
		status, code, message := s.mapWorkerError(workerErr)
		info.ErrorCode = code
		writeOpenAIError(w, status, code, message, "model")
		return
	}

	if req.Stream {
		s.streamCompletion(w, r, info, result)
		return
	}
	s.metrics.inc("mohawk_gateway_inference_attempts_total", map[string]string{
		"worker_id": node.NodeID,
		"outcome":   "success",
	})
	writeJSON(w, http.StatusOK, s.buildCompletion(req, info.RequestID, result.Completion))
	info.WorkerOutcome = "success"
}

// streamCompletion relays the worker's SSE stream and guarantees a terminal
// [DONE] event. Once headers are sent, an upstream failure cannot become a JSON
// error status; it surfaces as a stream error recorded in the audit trail.
func (s *Server) streamCompletion(w http.ResponseWriter, r *http.Request, info *requestInfo, result *WorkerResult) {
	flusher, _ := w.(http.Flusher)
	w.Header().Set("Content-Type", "text/event-stream")
	w.Header().Set("Cache-Control", "no-cache")
	w.Header().Set("Connection", "keep-alive")
	w.WriteHeader(http.StatusOK)
	if flusher != nil {
		flusher.Flush()
	}

	tracker := &doneTracker{reader: result.body()}
	defer tracker.Close()
	writer := &sseWriter{ResponseWriter: w, flusher: flusher}
	if _, err := io.Copy(writer, tracker); err != nil {
		info.WorkerOutcome = "stream_error"
		info.ErrorCode = "upstream_error"
		return
	}
	if !tracker.Done() {
		io.WriteString(writer, "data: [DONE]\n\n")
	}
	if flusher != nil {
		flusher.Flush()
	}
	info.WorkerOutcome = "success"
}

type doneTracker struct {
	reader io.ReadCloser
	done   bool
	buf    bytes.Buffer
}

func (t *doneTracker) Read(p []byte) (int, error) {
	n, err := t.reader.Read(p)
	if n > 0 {
		t.buf.Write(p[:n])
		if bytes.Contains(t.buf.Bytes(), []byte("[DONE]")) {
			t.done = true
		}
	}
	return n, err
}

func (t *doneTracker) Done() bool { return t.done }

func (t *doneTracker) Close() error { return t.reader.Close() }

type sseWriter struct {
	http.ResponseWriter
	flusher http.Flusher
}

func (w *sseWriter) Write(body []byte) (int, error) {
	n, err := w.ResponseWriter.Write(body)
	if w.flusher != nil {
		w.flusher.Flush()
	}
	return n, err
}

type chatParseError struct {
	status  int
	code    string
	message string
	param   string
}

func (e *chatParseError) Error() string { return e.message }

func parseChatRequest(body []byte) (chatRequest, error) {
	var fields map[string]json.RawMessage
	decoder := json.NewDecoder(bytes.NewReader(body))
	if err := decoder.Decode(&fields); err != nil {
		return chatRequest{}, &chatParseError{status: http.StatusBadRequest, code: "invalid_json", message: "request body must be valid JSON: " + err.Error()}
	}
	allowed := map[string]struct{}{
		"model": {}, "messages": {}, "max_tokens": {}, "stream": {},
	}
	for key := range fields {
		if _, ok := allowed[key]; ok {
			continue
		}
		return chatRequest{}, &chatParseError{
			status:  http.StatusBadRequest,
			code:    "unsupported_parameter",
			message: fmt.Sprintf("parameter %q is not supported by the v1.0 Gateway and the bridge inference job; use the documented subset (model, messages, max_tokens, stream)", key),
			param:   key,
		}
	}

	var request chatRequest
	rawModel, ok := fields["model"]
	if !ok {
		return chatRequest{}, &chatParseError{status: http.StatusBadRequest, code: "invalid_request", message: "model is required", param: "model"}
	}
	if err := json.Unmarshal(rawModel, &request.Model); err != nil || strings.TrimSpace(request.Model) == "" {
		return chatRequest{}, &chatParseError{status: http.StatusBadRequest, code: "invalid_request", message: "model is required and must be a non-empty string", param: "model"}
	}
	rawMessages, ok := fields["messages"]
	if !ok {
		return chatRequest{}, &chatParseError{status: http.StatusBadRequest, code: "invalid_request", message: "messages is required", param: "messages"}
	}
	if err := json.Unmarshal(rawMessages, &request.Messages); err != nil || len(request.Messages) == 0 {
		return chatRequest{}, &chatParseError{status: http.StatusBadRequest, code: "invalid_request", message: "messages must be a non-empty array", param: "messages"}
	}
	if raw, ok := fields["max_tokens"]; ok {
		if err := json.Unmarshal(raw, &request.MaxTokens); err != nil || request.MaxTokens <= 0 {
			return chatRequest{}, &chatParseError{status: http.StatusBadRequest, code: "invalid_request", message: "max_tokens must be a positive integer", param: "max_tokens"}
		}
	} else {
		request.MaxTokens = DefaultMaxTokens
	}
	if raw, ok := fields["stream"]; ok {
		if err := json.Unmarshal(raw, &request.Stream); err != nil {
			return chatRequest{}, &chatParseError{status: http.StatusBadRequest, code: "invalid_request", message: "stream must be a boolean", param: "stream"}
		}
	}

	for index, message := range request.Messages {
		if message.Role != "system" && message.Role != "user" && message.Role != "assistant" && message.Role != "tool" {
			return chatRequest{}, &chatParseError{
				status:  http.StatusBadRequest,
				code:    "invalid_request",
				message: fmt.Sprintf("messages[%d].role must be one of system, user, assistant, tool", index),
				param:   "messages",
			}
		}
		if _, err := decodeContent(message.Content); err != nil {
			return chatRequest{}, &chatParseError{
				status:  http.StatusBadRequest,
				code:    "invalid_request",
				message: fmt.Sprintf("messages[%d].content: %v", index, err),
				param:   "messages",
			}
		}
	}
	return request, nil
}

// decodeContent flattens a string or text-part content array into one string.
// Non-text parts (images, audio) are rejected because the bridge job carries
// text messages only.
func decodeContent(raw json.RawMessage) (string, error) {
	trimmed := bytes.TrimSpace(raw)
	if len(trimmed) == 0 || string(trimmed) == "null" {
		return "", errors.New("content is required")
	}
	if trimmed[0] == '"' {
		var content string
		if err := json.Unmarshal(trimmed, &content); err != nil {
			return "", fmt.Errorf("content must be a string or array of text parts: %w", err)
		}
		if strings.TrimSpace(content) == "" {
			return "", errors.New("content must not be empty")
		}
		return content, nil
	}
	if trimmed[0] == '[' {
		var parts []struct {
			Type    string `json:"type"`
			Text    string `json:"text"`
			Content string `json:"content"`
		}
		if err := json.Unmarshal(trimmed, &parts); err != nil {
			return "", fmt.Errorf("content must be a string or array of text parts: %w", err)
		}
		var builder strings.Builder
		for index, part := range parts {
			kind := part.Type
			if kind == "" {
				kind = "text"
			}
			if kind != "text" {
				return "", fmt.Errorf("content part %d has type %q; only text parts are supported", index, kind)
			}
			text := part.Text
			if text == "" {
				text = part.Content
			}
			builder.WriteString(text)
		}
		if strings.TrimSpace(builder.String()) == "" {
			return "", errors.New("content must not be empty")
		}
		return builder.String(), nil
	}
	return "", errors.New("content must be a string or an array of text parts")
}

func (s *Server) getModel(modelID string) (*Model, bool) {
	s.mu.RLock()
	defer s.mu.RUnlock()
	model, ok := s.models[modelID]
	if !ok {
		return nil, false
	}
	clone := *model
	return &clone, true
}

// placementForModel plans replicas over the healthy workers that can host the
// full model. BuildPlan is deterministic: the same model and worker set yield
// the same plan_id and layout.
func (s *Server) placementForModel(model *Model) (placement.Plan, error) {
	s.mu.RLock()
	candidates := make([]placement.Candidate, 0, len(s.nodes))
	for _, node := range s.nodes {
		candidates = append(candidates, placement.Candidate{
			NodeID:        node.NodeID,
			MaxLayers:     node.MaxLayers,
			MaxModelBytes: node.MaxModelBytes,
			Transport:     node.Transport,
			Healthy:       node.Healthy,
		})
	}
	s.mu.RUnlock()

	return placement.BuildPlan(placement.BuildOptions{
		ModelDigest: model.ModelDigest,
		TotalLayers: model.TotalLayers,
		WeightBytes: model.WeightBytes,
		Mode:        placement.ModeReplicas,
		Candidates:  candidates,
	})
}

// selectExecutionNode returns the first plan node that is healthy and can host
// the full model, probing it on demand. Selection happens before any request
// bytes are written, so choosing a replica here is not a retry.
func (s *Server) selectExecutionNode(plan placement.Plan) *Node {
	for _, shard := range plan.Nodes {
		node := s.probeNode(shard.NodeID)
		if node == nil || !node.Healthy {
			continue
		}
		if node.MaxLayers < plan.TotalLayers {
			continue
		}
		if node.MaxModelBytes > 0 && node.MaxModelBytes < shard.WeightBytes {
			continue
		}
		clone := *node
		return &clone
	}
	return nil
}

// probeNode refreshes one worker's health and returns its current record.
func (s *Server) probeNode(nodeID string) *Node {
	s.mu.RLock()
	node, ok := s.nodes[nodeID]
	s.mu.RUnlock()
	if !ok {
		return nil
	}
	ctx, cancel := context.WithTimeout(context.Background(), 2*time.Second)
	defer cancel()
	s.probeNodeContext(ctx, node)
	s.mu.RLock()
	current := s.nodes[nodeID]
	s.mu.RUnlock()
	if current == nil {
		return nil
	}
	clone := *current
	return &clone
}

func (s *Server) probeNodeContext(ctx context.Context, node *Node) bool {
	url := strings.TrimRight(node.URL, "/") + "/health"
	request, err := http.NewRequestWithContext(ctx, http.MethodGet, url, nil)
	if err != nil {
		s.markUnhealthy(node, err.Error())
		return false
	}
	response, err := s.client.Do(request)
	if err != nil {
		s.markUnhealthy(node, err.Error())
		return false
	}
	defer response.Body.Close()
	_, _ = io.Copy(io.Discard, io.LimitReader(response.Body, 4096))
	if response.StatusCode == http.StatusOK {
		s.markHealthy(node)
		return true
	}
	s.markUnhealthy(node, fmt.Sprintf("health probe returned HTTP %d", response.StatusCode))
	return false
}

func (s *Server) markHealthy(node *Node) {
	s.mu.Lock()
	defer s.mu.Unlock()
	stored, ok := s.nodes[node.NodeID]
	if !ok {
		return
	}
	stored.Healthy = true
	stored.LastChecked = time.Now().UTC()
	stored.LastError = ""
}

func (s *Server) markUnhealthy(node *Node, reason string) {
	s.mu.Lock()
	defer s.mu.Unlock()
	stored, ok := s.nodes[node.NodeID]
	if !ok {
		return
	}
	stored.Healthy = false
	stored.LastChecked = time.Now().UTC()
	stored.LastError = reason
}

// probeAll refreshes every worker and returns the number healthy.
func (s *Server) probeAll(ctx context.Context) int {
	s.mu.RLock()
	nodes := make([]*Node, 0, len(s.nodes))
	for _, node := range s.nodes {
		nodes = append(nodes, node)
	}
	s.mu.RUnlock()

	healthy := 0
	var wg sync.WaitGroup
	sem := make(chan struct{}, 16)
	for _, node := range nodes {
		wg.Add(1)
		go func(node *Node) {
			defer wg.Done()
			select {
			case sem <- struct{}{}:
				defer func() { <-sem }()
			case <-ctx.Done():
				return
			}
			if s.probeNodeContext(ctx, node) {
				healthy++
			}
		}(node)
	}
	wg.Wait()
	return healthy
}

func (s *Server) probeLoop(ctx context.Context) {
	ticker := time.NewTicker(5 * time.Second)
	defer ticker.Stop()
	for {
		select {
		case <-ctx.Done():
			return
		case <-ticker.C:
			probeCtx, cancel := context.WithTimeout(ctx, 5*time.Second)
			s.probeAll(probeCtx)
			cancel()
		}
	}
}

func (s *Server) buildJob(info *requestInfo, req chatRequest, model *Model, plan placement.Plan) InferenceJob {
	messages := make([]InferenceMessage, 0, len(req.Messages))
	for _, message := range req.Messages {
		content, _ := decodeContent(message.Content)
		messages = append(messages, InferenceMessage{Role: message.Role, Content: content})
	}
	identity := strings.Join([]string{
		info.RequestID, model.ModelID, plan.PlanID, fmt.Sprint(messages), fmt.Sprint(req.MaxTokens), fmt.Sprint(req.Stream),
	}, "\x00")
	sum := sha256.Sum256([]byte(identity))
	timeoutMS := int(s.cfg.RequestTimeout / time.Millisecond)
	if timeoutMS <= 0 {
		timeoutMS = DefaultTimeoutMS
	}
	return InferenceJob{
		Schema:      "mohawk.inference_job",
		JobID:       "job_" + hex.EncodeToString(sum[:])[:32],
		PlanID:      plan.PlanID,
		ModelDigest: model.ModelDigest,
		CreatedAt:   time.Now().UTC(),
		Messages:    messages,
		MaxTokens:   req.MaxTokens,
		Stream:      req.Stream,
		TimeoutMS:   timeoutMS,
		Priority:    0,
	}
}

func (s *Server) buildCompletion(req chatRequest, requestID string, worker Completion) ChatCompletion {
	content := ""
	finish := "stop"
	if len(worker.Choices) > 0 {
		content = worker.Choices[0].Message.Content
		if worker.Choices[0].FinishReason != "" {
			finish = worker.Choices[0].FinishReason
		}
	}
	usage := worker.Usage
	if usage.TotalTokens == 0 {
		usage = estimateUsage(req, content)
	}
	return ChatCompletion{
		ID:      "chatcmpl-" + requestID[:min(24, len(requestID))],
		Object:  "chat.completion",
		Created: time.Now().Unix(),
		Model:   req.Model,
		Choices: []Choice{{
			Index:        0,
			Message:      Message{Role: "assistant", Content: content},
			FinishReason: finish,
		}},
		Usage: usage,
	}
}

// estimateUsage produces a documented token estimate when the worker does not
// report counts. It is a character heuristic, not a tokenizer.
func estimateUsage(req chatRequest, content string) Usage {
	prompt := 0
	for _, message := range req.Messages {
		text, _ := decodeContent(message.Content)
		prompt += estimateTokens(text) + 4 // role/structural overhead
	}
	completion := estimateTokens(content)
	return Usage{
		PromptTokens:     prompt,
		CompletionTokens: completion,
		TotalTokens:      prompt + completion,
	}
}

func estimateTokens(text string) int {
	if text == "" {
		return 0
	}
	return len(text)/4 + 1
}

// capacityProblem returns "worker_unavailable" when no workers are registered,
// "model_not_placeable" when workers exist but none can host the full model,
// and "" when at least one node has both capacity fields. v1.0 executes only
// full-model replicas; sharded execution is not claimed.
func (s *Server) capacityProblem(model *Model) string {
	s.mu.RLock()
	defer s.mu.RUnlock()
	if len(s.nodes) == 0 {
		return "worker_unavailable"
	}
	for _, node := range s.nodes {
		if node.MaxLayers < model.TotalLayers {
			continue
		}
		if node.MaxModelBytes > 0 && node.MaxModelBytes < model.WeightBytes {
			continue
		}
		return ""
	}
	return "model_not_placeable"
}

func (s *Server) capacityMessage(model *Model, problem string) string {
	if problem == "worker_unavailable" {
		return "no workers are registered; register one with POST /api/nodes"
	}
	return fmt.Sprintf("model %q needs %d layers and %d bytes; no registered worker advertises both max_layers and max_model_bytes (sharded execution is not implemented in v1.0)",
		model.ModelID, model.TotalLayers, model.WeightBytes)
}

func (s *Server) mapWorkerError(workerErr *WorkerError) (int, string, string) {
	switch workerErr.Code {
	case "worker_unavailable":
		return http.StatusServiceUnavailable, "worker_unavailable",
			"no worker could serve the request: " + workerErr.Message
	case "upstream_timeout":
		return http.StatusGatewayTimeout, "upstream_timeout",
			"worker did not respond before the gateway timeout: " + workerErr.Message
	default:
		return http.StatusBadGateway, "upstream_error",
			"worker failed: " + workerErr.Message
	}
}

// --- operator endpoints --------------------------------------------------

func (s *Server) handleNodes(w http.ResponseWriter, r *http.Request) {
	switch r.Method {
	case http.MethodGet:
		s.mu.RLock()
		nodes := make([]*Node, 0, len(s.nodes))
		for _, node := range s.nodes {
			clone := *node
			nodes = append(nodes, &clone)
		}
		s.mu.RUnlock()
		sort.Slice(nodes, func(i, j int) bool { return nodes[i].NodeID < nodes[j].NodeID })
		writeJSON(w, http.StatusOK, map[string]any{"nodes": nodes, "count": len(nodes)})
	case http.MethodPost:
		body, err := readLimitedBody(r, MaxBodyBytes)
		if err != nil {
			writeOpenAIError(w, http.StatusBadRequest, "invalid_request", err.Error(), "")
			return
		}
		var input nodeInput
		if err := decodeJSON(body, &input); err != nil {
			writeOpenAIError(w, http.StatusBadRequest, "invalid_request", "invalid node manifest: "+err.Error(), "")
			return
		}
		node, err := input.node()
		if err != nil {
			writeOpenAIError(w, http.StatusBadRequest, "invalid_request", err.Error(), "")
			return
		}
		s.mu.Lock()
		if _, exists := s.nodes[node.NodeID]; exists {
			s.mu.Unlock()
			writeOpenAIError(w, http.StatusConflict, "duplicate_node", "node "+node.NodeID+" is already registered", "node_id")
			return
		}
		s.nodes[node.NodeID] = node
		s.mu.Unlock()
		writeJSON(w, http.StatusCreated, node)
	default:
		methodNotAllowed(w, http.MethodGet+", "+http.MethodPost)
	}
}

func (s *Server) handleNodeByID(w http.ResponseWriter, r *http.Request) {
	nodeID := strings.TrimPrefix(r.URL.Path, "/api/nodes/")
	if nodeID == "" || strings.Contains(nodeID, "/") {
		writeOpenAIError(w, http.StatusNotFound, "not_found", "unknown endpoint", "")
		return
	}
	switch r.Method {
	case http.MethodGet:
		s.mu.RLock()
		node, ok := s.nodes[nodeID]
		s.mu.RUnlock()
		if !ok {
			writeOpenAIError(w, http.StatusNotFound, "not_found", "node not found: "+nodeID, "node_id")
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
			writeOpenAIError(w, http.StatusNotFound, "not_found", "node not found: "+nodeID, "node_id")
			return
		}
		w.WriteHeader(http.StatusNoContent)
	default:
		methodNotAllowed(w, http.MethodGet+", "+http.MethodDelete)
	}
}

func (s *Server) handleAdminModels(w http.ResponseWriter, r *http.Request) {
	switch r.Method {
	case http.MethodGet:
		s.mu.RLock()
		models := make([]*Model, 0, len(s.models))
		for _, model := range s.models {
			clone := *model
			models = append(models, &clone)
		}
		s.mu.RUnlock()
		sort.Slice(models, func(i, j int) bool { return models[i].ModelID < models[j].ModelID })
		writeJSON(w, http.StatusOK, map[string]any{"models": models, "count": len(models)})
	case http.MethodPost:
		body, err := readLimitedBody(r, MaxBodyBytes)
		if err != nil {
			writeOpenAIError(w, http.StatusBadRequest, "invalid_request", err.Error(), "")
			return
		}
		var input modelInput
		if err := decodeJSON(body, &input); err != nil {
			writeOpenAIError(w, http.StatusBadRequest, "invalid_request", "invalid model: "+err.Error(), "")
			return
		}
		model, err := input.model()
		if err != nil {
			writeOpenAIError(w, http.StatusBadRequest, "invalid_request", err.Error(), "")
			return
		}
		s.mu.Lock()
		if _, exists := s.models[model.ModelID]; exists {
			s.mu.Unlock()
			writeOpenAIError(w, http.StatusConflict, "duplicate_model", "model "+model.ModelID+" is already registered", "model_id")
			return
		}
		s.models[model.ModelID] = model
		s.mu.Unlock()
		writeJSON(w, http.StatusCreated, model)
	default:
		methodNotAllowed(w, http.MethodGet+", "+http.MethodPost)
	}
}

func (s *Server) handleModelByID(w http.ResponseWriter, r *http.Request) {
	modelID := strings.TrimPrefix(r.URL.Path, "/api/models/")
	if modelID == "" || strings.Contains(modelID, "/") {
		writeOpenAIError(w, http.StatusNotFound, "not_found", "unknown endpoint", "")
		return
	}
	switch r.Method {
	case http.MethodGet:
		s.mu.RLock()
		model, ok := s.models[modelID]
		s.mu.RUnlock()
		if !ok {
			writeOpenAIError(w, http.StatusNotFound, "not_found", "model not found: "+modelID, "model_id")
			return
		}
		clone := *model
		writeJSON(w, http.StatusOK, clone)
	case http.MethodDelete:
		s.mu.Lock()
		_, ok := s.models[modelID]
		if ok {
			delete(s.models, modelID)
		}
		s.mu.Unlock()
		if !ok {
			writeOpenAIError(w, http.StatusNotFound, "not_found", "model not found: "+modelID, "model_id")
			return
		}
		w.WriteHeader(http.StatusNoContent)
	default:
		methodNotAllowed(w, http.MethodGet+", "+http.MethodDelete)
	}
}

func (s *Server) handleOpenAIModels(w http.ResponseWriter, r *http.Request) {
	if r.Method != http.MethodGet {
		methodNotAllowed(w, http.MethodGet)
		return
	}
	s.mu.RLock()
	models := make([]*Model, 0, len(s.models))
	for _, model := range s.models {
		clone := *model
		models = append(models, &clone)
	}
	s.mu.RUnlock()
	sort.Slice(models, func(i, j int) bool { return models[i].ModelID < models[j].ModelID })
	data := make([]any, 0, len(models))
	for _, model := range models {
		created := model.CreatedAt.Unix()
		if created <= 0 {
			// A zero CreatedAt (e.g. a model loaded from a models.json without
			// created_at) is not a valid Unix timestamp; emit the load time so
			// clients with strict timestamp parsing (e.g. the Rust SDK) accept it.
			created = time.Now().Unix()
		}
		data = append(data, map[string]any{
			"id":       model.ModelID,
			"object":   "model",
			"created":  created,
			"owned_by": "mohawk",
		})
	}
	writeJSON(w, http.StatusOK, map[string]any{"object": "list", "data": data})
}

func (s *Server) handleAudit(w http.ResponseWriter, r *http.Request) {
	if r.Method != http.MethodGet {
		methodNotAllowed(w, http.MethodGet)
		return
	}
	limit := 50
	if raw := r.URL.Query().Get("limit"); raw != "" {
		parsed, err := strconv.Atoi(raw)
		if err != nil || parsed <= 0 {
			writeOpenAIError(w, http.StatusBadRequest, "invalid_request", "limit must be a positive integer", "limit")
			return
		}
		if parsed > 1000 {
			parsed = 1000
		}
		limit = parsed
	}
	entries := s.audit.list(limit)
	writeJSON(w, http.StatusOK, map[string]any{"entries": entries, "count": len(entries)})
}

// auditLimit parses the shared ?limit=<n> contract used by /api/audit and
// /api/jobs: default 50, capped at 1000, non-positive or non-integer is a
// 400 invalid_request. It writes the error itself and returns ok=false.
func auditLimit(w http.ResponseWriter, r *http.Request) (int, bool) {
	limit := 50
	if raw := r.URL.Query().Get("limit"); raw != "" {
		parsed, err := strconv.Atoi(raw)
		if err != nil || parsed <= 0 {
			writeOpenAIError(w, http.StatusBadRequest, "invalid_request", "limit must be a positive integer", "limit")
			return 0, false
		}
		if parsed > 1000 {
			parsed = 1000
		}
		limit = parsed
	}
	return limit, true
}

// jobRecord is the client-facing shape of GET /api/jobs. v1.0 has no job
// queue: a chat completion runs to completion in a single attempt, so this is
// derived from the audit ring and contains completed attempts only. There is no
// in-flight or queued job list to report, and throughput is not measured.
type jobRecord struct {
	JobID           string   `json:"job_id"`
	ModelID         string   `json:"model_id"`
	NodeID          string   `json:"node_id"`
	Status          string   `json:"status"` // completed | failed
	CreatedAt       string   `json:"created_at"`
	StartedAt       *string  `json:"started_at"` // null: v1.0 records completion only
	DurationMS      int64    `json:"duration_ms"`
	TokensPerSecond *float64 `json:"tokens_per_second"` // null: not measured
	Error           string   `json:"error"`
	HTTPStatus      int      `json:"http_status"`
	WorkerOutcome   string   `json:"worker_outcome"`
}

// handleJobs returns recent completed inference attempts, newest first, derived
// from the audit ring. It is empty (200 with []) before any chat completion, and
// never 404s: the route exists and an empty ring is a valid answer. Requests
// that never reached a worker (e.g. unknown model) are not jobs and are
// excluded.
func (s *Server) handleJobs(w http.ResponseWriter, r *http.Request) {
	if r.Method != http.MethodGet {
		methodNotAllowed(w, http.MethodGet)
		return
	}
	limit, ok := auditLimit(w, r)
	if !ok {
		return
	}
	entries := s.audit.list(limit)
	jobs := make([]jobRecord, 0, len(entries))
	for index := len(entries) - 1; index >= 0; index-- {
		entry := entries[index]
		if entry.Method != http.MethodPost || entry.Path != "/v1/chat/completions" || entry.WorkerOutcome == "" {
			continue
		}
		job := jobRecord{
			JobID:         entry.RequestID,
			ModelID:       entry.Model,
			NodeID:        entry.NodeID,
			Status:        "completed",
			CreatedAt:     entry.Timestamp.Format(time.RFC3339),
			DurationMS:    entry.DurationMS,
			Error:         entry.ErrorCode,
			HTTPStatus:    entry.Status,
			WorkerOutcome: entry.WorkerOutcome,
		}
		if entry.Status >= 400 || (entry.WorkerOutcome != "" && entry.WorkerOutcome != "success") {
			job.Status = "failed"
		}
		jobs = append(jobs, job)
	}
	writeJSON(w, http.StatusOK, map[string]any{
		"jobs":           jobs,
		"count":          len(jobs),
		"source":         "audit",
		"completed_only": true,
		"limit":          limit,
		"note":           "v1.0 Gateway has no job queue: each request runs to completion in one attempt, so this returns recent completed inference attempts from the audit ring. There is no in-flight or queued job list, and tokens_per_second is not measured.",
	})
}

// extractCoordinatorRound pulls the latest round out of a coordinator status
// document when the coordinator exposes one. v1.0 federationd returns only
// {"status":"ok"}, so this normally reports false; the Gateway never invents a
// round to fill the field.
func extractCoordinatorRound(status map[string]any) (any, bool) {
	for _, key := range []string{"round", "current_round", "latest_round"} {
		if candidate, ok := status[key].(map[string]any); ok && candidate != nil {
			return candidate, true
		}
	}
	if coordinator, ok := status["coordinator_status"].(map[string]any); ok {
		for _, key := range []string{"round", "current_round", "latest_round"} {
			if candidate, ok := coordinator[key].(map[string]any); ok && candidate != nil {
				return candidate, true
			}
		}
		if rounds, ok := coordinator["rounds"].([]any); ok && len(rounds) > 0 {
			if last, ok := rounds[len(rounds)-1].(map[string]any); ok {
				return last, true
			}
		}
	}
	if rounds, ok := status["rounds"].([]any); ok && len(rounds) > 0 {
		if last, ok := rounds[len(rounds)-1].(map[string]any); ok {
			return last, true
		}
	}
	return nil, false
}

// handleFederationRoundLatest reports the latest FL round without owning FL
// state: it proxies the coordinator/control-plane status and passes through a
// round only when the coordinator provides one. When it does not (the v1.0
// coordinator exposes no round listing), the response is 200 with "round": null
// and an explicit reason. A missing/unreachable coordinator is a 503
// federation_unavailable, never a fabricated round.
func (s *Server) handleFederationRoundLatest(w http.ResponseWriter, r *http.Request) {
	if r.Method != http.MethodGet {
		methodNotAllowed(w, http.MethodGet)
		return
	}
	if s.cfg.ControlPlaneURL == "" && s.cfg.FederationURL == "" {
		writeJSON(w, http.StatusOK, map[string]any{
			"enabled": false,
			"state":   "disabled",
			"reason":  "no federation endpoint configured; set GATEWAY_CONTROL_PLANE_URL or GATEWAY_FEDERATION_URL",
			"round":   nil,
			"source":  "gateway",
		})
		return
	}
	base := s.cfg.ControlPlaneURL
	path := "/api/federation/status"
	if base == "" {
		base = s.cfg.FederationURL
		path = "/v1/federation/status"
	}
	base = strings.TrimRight(base, "/")
	ctx, cancel := context.WithTimeout(r.Context(), 3*time.Second)
	defer cancel()
	body, statusCode, err := s.probeJSON(ctx, base+path, nil)
	if err != nil {
		writeFederationUnavailable(w, err)
		return
	}
	if statusCode != http.StatusOK {
		writeFederationUnavailable(w, fmt.Errorf("coordinator returned HTTP %d", statusCode))
		return
	}
	var status map[string]any
	if err := json.Unmarshal(body, &status); err != nil {
		writeFederationUnavailable(w, fmt.Errorf("decode coordinator status: %w", err))
		return
	}
	round, hasRound := extractCoordinatorRound(status)
	reason := ""
	if !hasRound {
		reason = "the v1.0 coordinator exposes no round listing (GET /v1/federation/status returns status only); no round detail is available, and none is fabricated"
	}
	writeJSON(w, http.StatusOK, map[string]any{
		"enabled":     true,
		"state":       "available",
		"coordinator": base,
		"healthy":     true,
		"round":       round,
		"reason":      reason,
		"source":      "coordinator /v1/federation/status (proxied)",
	})
}

type placementCandidate struct {
	NodeID        string `json:"node_id"`
	MaxLayers     int    `json:"max_layers"`
	MaxModelBytes int64  `json:"max_model_bytes"`
	Transport     string `json:"transport"`
	Healthy       *bool  `json:"healthy,omitempty"`
}

type placementPlanRequest struct {
	ModelID     string               `json:"model_id"`
	ModelDigest string               `json:"model_digest"`
	TotalLayers *int                 `json:"total_layers"`
	WeightBytes int64                `json:"weight_bytes"`
	Mode        string               `json:"mode"`
	Nodes       []placementCandidate `json:"nodes,omitempty"`
}

func (s *Server) handlePlacementPlan(w http.ResponseWriter, r *http.Request) {
	if r.Method != http.MethodPost {
		methodNotAllowed(w, http.MethodPost)
		return
	}
	body, err := readLimitedBody(r, MaxBodyBytes)
	if err != nil {
		writeOpenAIError(w, http.StatusBadRequest, "invalid_request", err.Error(), "")
		return
	}
	var request placementPlanRequest
	if err := decodeJSON(body, &request); err != nil {
		writeOpenAIError(w, http.StatusBadRequest, "invalid_request", "invalid placement request: "+err.Error(), "")
		return
	}
	mode := placement.Mode(request.Mode)
	if mode == "" {
		mode = placement.ModeReplicas
	}

	digest := request.ModelDigest
	totalLayers := 0
	weightBytes := request.WeightBytes
	if request.ModelID != "" {
		model, ok := s.getModel(request.ModelID)
		if !ok {
			writeOpenAIError(w, http.StatusNotFound, "model_not_found", "model not found: "+request.ModelID, "model_id")
			return
		}
		digest = model.ModelDigest
		totalLayers = model.TotalLayers
		weightBytes = model.WeightBytes
	}
	if totalLayers == 0 && request.TotalLayers != nil {
		totalLayers = *request.TotalLayers
	}
	if totalLayers <= 0 {
		writeOpenAIError(w, http.StatusBadRequest, "invalid_request", "total_layers is required (or supply model_id)", "total_layers")
		return
	}

	candidates := request.Nodes
	if len(candidates) == 0 {
		s.mu.RLock()
		for _, node := range s.nodes {
			healthy := node.Healthy
			candidates = append(candidates, placementCandidate{
				NodeID:        node.NodeID,
				MaxLayers:     node.MaxLayers,
				MaxModelBytes: node.MaxModelBytes,
				Transport:     node.Transport,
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
		ModelDigest: digest,
		TotalLayers: totalLayers,
		WeightBytes: weightBytes,
		Mode:        mode,
		Candidates:  converted,
	})
	if err != nil {
		code, message := placement.ErrorMessage(err)
		s.metrics.inc("mohawk_gateway_placement_plans_total", map[string]string{"result": "error"})
		writeOpenAIError(w, http.StatusUnprocessableEntity, code, message, "")
		return
	}
	s.metrics.inc("mohawk_gateway_placement_plans_total", map[string]string{"result": "ok"})
	writeJSON(w, http.StatusOK, map[string]any{
		"plan":       plan,
		"executable": mode == placement.ModeReplicas,
		"mode":       string(mode),
		"plan_id":    plan.PlanID,
	})
}

func (s *Server) handlePlacementValidate(w http.ResponseWriter, r *http.Request) {
	if r.Method != http.MethodPost {
		methodNotAllowed(w, http.MethodPost)
		return
	}
	body, err := readLimitedBody(r, MaxBodyBytes)
	if err != nil {
		writeOpenAIError(w, http.StatusBadRequest, "invalid_request", err.Error(), "")
		return
	}
	var document placement.ValidatePlanInput
	if err := decodeJSON(body, &document); err != nil {
		writeOpenAIError(w, http.StatusBadRequest, "invalid_request", "invalid placement plan: "+err.Error(), "")
		return
	}
	problems := placement.ValidatePlanDocument(document)
	if len(problems) > 0 {
		writeJSON(w, http.StatusUnprocessableEntity, map[string]any{"valid": false, "errors": problems})
		return
	}
	writeJSON(w, http.StatusOK, map[string]any{"valid": true, "errors": []string{}})
}

// --- federation / plugin status -----------------------------------------

func (s *Server) handleFederationStatus(w http.ResponseWriter, r *http.Request) {
	if r.Method != http.MethodGet {
		methodNotAllowed(w, http.MethodGet)
		return
	}
	ctx, cancel := context.WithTimeout(r.Context(), 3*time.Second)
	defer cancel()
	if s.cfg.ControlPlaneURL != "" {
		body, statusCode, err := s.probeJSON(ctx, strings.TrimRight(s.cfg.ControlPlaneURL, "/")+"/api/federation/status", nil)
		if err != nil {
			writeFederationUnavailable(w, err)
			return
		}
		if statusCode != http.StatusOK {
			writeFederationUnavailable(w, fmt.Errorf("control plane returned HTTP %d", statusCode))
			return
		}
		w.Header().Set("Content-Type", "application/json")
		w.WriteHeader(http.StatusOK)
		_, _ = w.Write(body)
		return
	}
	if s.cfg.FederationURL != "" {
		body, statusCode, err := s.probeJSON(ctx, strings.TrimRight(s.cfg.FederationURL, "/")+"/v1/federation/status", nil)
		if err != nil {
			writeFederationUnavailable(w, err)
			return
		}
		if statusCode != http.StatusOK {
			writeFederationUnavailable(w, fmt.Errorf("federationd returned HTTP %d", statusCode))
			return
		}
		var coordinatorStatus map[string]any
		_ = json.Unmarshal(body, &coordinatorStatus)
		writeJSON(w, http.StatusOK, map[string]any{
			"enabled":            true,
			"state":              "available",
			"coordinator":        s.cfg.FederationURL,
			"healthy":            true,
			"coordinator_status": coordinatorStatus,
		})
		return
	}
	writeJSON(w, http.StatusOK, map[string]any{
		"enabled": false,
		"state":   "disabled",
		"reason":  "no federation endpoint configured; set GATEWAY_CONTROL_PLANE_URL or GATEWAY_FEDERATION_URL",
	})
}

func (s *Server) handleFederationMetrics(w http.ResponseWriter, r *http.Request) {
	if r.Method != http.MethodGet {
		methodNotAllowed(w, http.MethodGet)
		return
	}
	ctx, cancel := context.WithTimeout(r.Context(), 3*time.Second)
	defer cancel()
	if s.cfg.ControlPlaneURL != "" {
		body, statusCode, err := s.probeJSON(ctx, strings.TrimRight(s.cfg.ControlPlaneURL, "/")+"/api/federation/metrics", nil)
		if err != nil {
			writeFederationUnavailable(w, err)
			return
		}
		if statusCode != http.StatusOK {
			writeFederationUnavailable(w, fmt.Errorf("control plane returned HTTP %d", statusCode))
			return
		}
		w.Header().Set("Content-Type", "application/json")
		w.WriteHeader(http.StatusOK)
		_, _ = w.Write(body)
		return
	}
	if s.cfg.FederationURL != "" {
		body, statusCode, err := s.probeJSON(ctx, strings.TrimRight(s.cfg.FederationURL, "/")+"/v1/federation/metrics", nil)
		if err != nil {
			writeFederationUnavailable(w, err)
			return
		}
		if statusCode != http.StatusOK {
			writeFederationUnavailable(w, fmt.Errorf("federationd returned HTTP %d", statusCode))
			return
		}
		var metrics map[string]int
		if err := json.Unmarshal(body, &metrics); err != nil {
			writeFederationUnavailable(w, fmt.Errorf("decode federation metrics: %w", err))
			return
		}
		writeJSON(w, http.StatusOK, map[string]any{"enabled": true, "metrics": metrics})
		return
	}
	writeJSON(w, http.StatusOK, map[string]any{"enabled": false, "metrics": map[string]int{}})
}

func (s *Server) handlePluginStatus(w http.ResponseWriter, r *http.Request) {
	if r.Method != http.MethodGet {
		methodNotAllowed(w, http.MethodGet)
		return
	}
	if s.cfg.ControlPlaneURL != "" {
		body, statusCode, err := s.probeJSON(r.Context(), strings.TrimRight(s.cfg.ControlPlaneURL, "/")+"/api/plugin/status", nil)
		if err != nil || statusCode != http.StatusOK {
			writeJSON(w, http.StatusOK, map[string]any{
				"configured": false,
				"transport":  DefaultTransport,
				"required":   false,
				"note":       "control plane unavailable; plugin remains optional and not required: " + err.Error(),
			})
			return
		}
		w.Header().Set("Content-Type", "application/json")
		w.WriteHeader(http.StatusOK)
		_, _ = w.Write(body)
		return
	}
	writeJSON(w, http.StatusOK, map[string]any{
		"configured": false,
		"transport":  DefaultTransport,
		"required":   false,
		"note":       PluginNote,
	})
}

// probeJSON performs a GET and returns the raw body and status code. Transport
// failures are returned as an error; HTTP error statuses are returned to the
// caller so it can decide between 502/503.
func (s *Server) probeJSON(ctx context.Context, target string, _ []byte) ([]byte, int, error) {
	request, err := http.NewRequestWithContext(ctx, http.MethodGet, target, nil)
	if err != nil {
		return nil, 0, err
	}
	request.Header.Set("Accept", "application/json")
	if s.cfg.FederationToken != "" {
		request.Header.Set("Authorization", "Bearer "+s.cfg.FederationToken)
	}
	response, err := s.client.Do(request)
	if err != nil {
		return nil, 0, err
	}
	defer response.Body.Close()
	raw, err := io.ReadAll(io.LimitReader(response.Body, 1<<20))
	if err != nil {
		return nil, response.StatusCode, err
	}
	return raw, response.StatusCode, nil
}

func writeFederationUnavailable(w http.ResponseWriter, err error) {
	w.Header().Set("Retry-After", "2")
	writeOpenAIError(w, http.StatusServiceUnavailable, "federation_unavailable",
		"federation coordinator is unavailable: "+err.Error(), "")
}

// --- helpers -------------------------------------------------------------

func sha256Hex(value string) string {
	sum := sha256.Sum256([]byte(value))
	return hex.EncodeToString(sum[:])
}

func min(a, b int) int {
	if a < b {
		return a
	}
	return b
}
