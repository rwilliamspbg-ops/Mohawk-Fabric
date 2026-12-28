// Command federationd serves the in-memory FL Beta coordinator API described
// in docs/PHASE3_FL_CONTRACT.md. It binds FL_ADDR (default
// 127.0.0.1:8081), prints "listening on <addr>" to stdout, and serves the
// round lifecycle endpoints with JSON errors. All state is in memory; there
// is no persistence.
package main

import (
	"bytes"
	"context"
	"crypto/subtle"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"log"
	"math"
	"net"
	"net/http"
	"os"
	"os/signal"
	"strconv"
	"strings"
	"sync"
	"syscall"
	"time"

	"mohawk-fabric/control-plane/internal/federation"
)

const (
	defaultAddr   = "127.0.0.1:8081"
	maxBodyBytes  = 1 << 20 // 1 MiB is far more than any beta update vector needs.
	shutdownGrace = 5 * time.Second
)

// updateRequestBody is the strict shape of POST .../updates. Only the three
// documented keys are accepted; the coordinator has no data field.
type updateRequestBody struct {
	ClientID string            `json:"client_id"`
	Vector   jsonFloat64Vector `json:"vector"`
	Digest   string            `json:"digest"`
}

// UnmarshalJSON enforces the exact update payload shape: client_id, vector
// and digest only. Extra keys (for example a stray local-data key) are
// rejected with 400 rather than silently ignored.
func (r *updateRequestBody) UnmarshalJSON(data []byte) error {
	trimmed := bytes.TrimSpace(data)
	if len(trimmed) == 0 || trimmed[0] != '{' {
		return errors.New("update body must be a JSON object")
	}
	var fields map[string]json.RawMessage
	if err := json.Unmarshal(trimmed, &fields); err != nil {
		return fmt.Errorf("invalid update body: %w", err)
	}
	allowed := map[string]struct{}{
		"client_id": {},
		"vector":    {},
		"digest":    {},
	}
	for key := range fields {
		if _, ok := allowed[key]; !ok {
			return fmt.Errorf("unexpected field %q (allowed fields: client_id, vector, digest)", key)
		}
	}
	type plain updateRequestBody
	var decoded plain
	if err := json.Unmarshal(trimmed, &decoded); err != nil {
		return fmt.Errorf("invalid update body: %w", err)
	}
	*r = updateRequestBody(decoded)
	return nil
}

// jsonFloat64Vector parses a JSON array of float64 values. It also accepts the
// non-standard JSON constants Infinity/-Infinity/NaN (some encoders, notably
// Python's json module, emit them bare) by mapping them to the corresponding
// float64 sentinels, and maps out-of-range numeric literals such as 1e400 to
// infinity. The coordinator is what rejects non-finite values with 422 and
// fails the round; the decoder must not turn them into a generic 400.
type jsonFloat64Vector []float64

func (v *jsonFloat64Vector) UnmarshalJSON(data []byte) error {
	trimmed := bytes.TrimSpace(data)
	if len(trimmed) == 0 || trimmed[0] != '[' {
		return errors.New("vector must be a JSON array")
	}
	var raws []json.RawMessage
	if err := json.Unmarshal(trimmed, &raws); err != nil {
		return fmt.Errorf("vector must be a JSON array of numbers: %w", err)
	}
	values := make(jsonFloat64Vector, len(raws))
	for i, raw := range raws {
		value, err := parseJSONNumber(raw)
		if err != nil {
			return fmt.Errorf("vector[%d]: %w", i, err)
		}
		values[i] = value
	}
	*v = values
	return nil
}

// parseJSONNumber decodes one vector element. Marker objects emitted by
// sanitizeNonFinite represent non-standard constants; plain JSON numbers are
// parsed with strconv so out-of-range literals become ±Inf instead of a
// decode error.
func parseJSONNumber(raw json.RawMessage) (float64, error) {
	text := strings.TrimSpace(string(raw))
	if text == "" {
		return 0, errors.New("empty value")
	}
	if text[0] == '{' {
		var marker struct {
			NonFinite string `json:"__nonfinite__"`
		}
		if err := json.Unmarshal(raw, &marker); err != nil {
			return 0, fmt.Errorf("invalid number: %w", err)
		}
		switch marker.NonFinite {
		case "Infinity":
			return math.Inf(1), nil
		case "-Infinity":
			return math.Inf(-1), nil
		case "NaN":
			return math.NaN(), nil
		default:
			return 0, fmt.Errorf("invalid number %q", text)
		}
	}

	decoder := json.NewDecoder(strings.NewReader(text))
	decoder.UseNumber()
	var value any
	if err := decoder.Decode(&value); err != nil {
		return 0, fmt.Errorf("invalid number %q: %w", text, err)
	}
	number, ok := value.(json.Number)
	if !ok {
		return 0, fmt.Errorf("invalid number %q", text)
	}
	parsed, err := strconv.ParseFloat(string(number), 64)
	if err != nil {
		var numErr *strconv.NumError
		if errors.As(err, &numErr) && numErr.Err == strconv.ErrRange {
			// 1e400 and friends are valid JSON numbers but not representable
			// as float64; treat them as the signed infinity they imply so the
			// coordinator returns 422 (and fails the round) rather than 400.
			if strings.HasPrefix(string(number), "-") {
				return math.Inf(-1), nil
			}
			return math.Inf(1), nil
		}
		return 0, fmt.Errorf("invalid number %q: %w", text, err)
	}
	return parsed, nil
}

// sanitizeNonFinite rewrites bare Infinity/-Infinity/NaN tokens (outside JSON
// strings) into marker objects so encoding/json can parse bodies emitted by
// encoders that allow NaN/Infinity. Normal JSON is returned byte-for-byte
// equivalent: every non-token byte is copied unchanged.
func sanitizeNonFinite(body []byte) []byte {
	if !bytes.Contains(body, []byte("Infinity")) && !bytes.Contains(body, []byte("NaN")) {
		return body
	}
	type token struct {
		literal     string
		replacement string
	}
	tokens := []token{
		{literal: "-Infinity", replacement: `{"__nonfinite__":"-Infinity"}`},
		{literal: "Infinity", replacement: `{"__nonfinite__":"Infinity"}`},
		{literal: "NaN", replacement: `{"__nonfinite__":"NaN"}`},
	}
	var out strings.Builder
	out.Grow(len(body) + 32)
	inString := false
	escaped := false
	for i := 0; i < len(body); i++ {
		char := body[i]
		if inString {
			out.WriteByte(char)
			if escaped {
				escaped = false
			} else if char == '\\' {
				escaped = true
			} else if char == '"' {
				inString = false
			}
			continue
		}
		if char == '"' {
			inString = true
			out.WriteByte(char)
			continue
		}
		matched := false
		for _, candidate := range tokens {
			if bytes.HasPrefix(body[i:], []byte(candidate.literal)) {
				out.WriteString(candidate.replacement)
				i += len(candidate.literal) - 1
				matched = true
				break
			}
		}
		if matched {
			continue
		}
		out.WriteByte(char)
	}
	return []byte(out.String())
}

type errorResponse struct {
	Error   string `json:"error"`
	Message string `json:"message"`
}

type statusResponse struct {
	Status string `json:"status"`
}

type startRoundResponse struct {
	Schema       string                   `json:"schema"`
	RoundID      string                   `json:"round_id"`
	CreatedAt    time.Time                `json:"created_at"`
	Strategy     federation.Strategy      `json:"strategy"`
	Status       federation.Status        `json:"status"`
	Participants []federation.Participant `json:"participants"`
	Dimension    int                      `json:"dimension"`
	F            int                      `json:"f"`
	M            int                      `json:"m"`
	BaseModel    string                   `json:"base_model"`
	AdapterShape json.RawMessage          `json:"adapter_shape"`
	AdapterA     json.RawMessage          `json:"adapter_a,omitempty"`
}

// createRoundRequestBody is the HTTP decoding shape for POST
// /v1/federation/rounds. dimension/f/m are decoded as floats so integral
// JSON numbers such as 2.0 (which Python emits for a float-valued int) are
// accepted; the coordinator still sees plain ints and rejects non-integral
// or out-of-range values with 400. Unknown keys are ignored, matching the
// permissive create contract.
type createRoundRequestBody struct {
	RoundID      string          `json:"round_id"`
	Participants []string        `json:"participants"`
	Strategy     string          `json:"strategy"`
	BaseModel    string          `json:"base_model"`
	Dimension    *float64        `json:"dimension"`
	F            *float64        `json:"f"`
	M            *float64        `json:"m"`
	AdapterShape json.RawMessage `json:"adapter_shape"`
	// AdapterA is the optional shared LoRA A matrix (real path); the 2D
	// harness omits it and the round/artifact then omit it too.
	AdapterA json.RawMessage `json:"adapter_a"`
}

func integralFloat(value float64) (int, bool) {
	if math.IsNaN(value) || math.IsInf(value, 0) || value != math.Trunc(value) {
		return 0, false
	}
	if value < math.MinInt32 || value > math.MaxInt32 {
		return 0, false
	}
	return int(value), true
}

func (r *createRoundRequestBody) startRoundRequest() (federation.StartRoundRequest, error) {
	dimension := 0
	if r.Dimension != nil {
		parsed, ok := integralFloat(*r.Dimension)
		if !ok {
			return federation.StartRoundRequest{}, fmt.Errorf("dimension must be an integer, got %v", *r.Dimension)
		}
		dimension = parsed
	}
	f := 0
	if r.F != nil {
		parsed, ok := integralFloat(*r.F)
		if !ok {
			return federation.StartRoundRequest{}, fmt.Errorf("f must be a non-negative integer, got %v", *r.F)
		}
		f = parsed
	}
	m := 0
	if r.M != nil {
		parsed, ok := integralFloat(*r.M)
		if !ok {
			return federation.StartRoundRequest{}, fmt.Errorf("m must be a non-negative integer, got %v", *r.M)
		}
		m = parsed
	}
	return federation.StartRoundRequest{
		RoundID:      r.RoundID,
		Participants: r.Participants,
		Strategy:     r.Strategy,
		BaseModel:    r.BaseModel,
		Dimension:    dimension,
		F:            f,
		M:            m,
		AdapterShape: r.AdapterShape,
		AdapterA:     r.AdapterA,
	}, nil
}

// serverConfig is the HTTP/server configuration. zero values mean: no auth,
// no persistence, no TLS, stderr logging, verbose "listening on" output.
type serverConfig struct {
	addr        string
	stateDir    string
	authToken   string
	artifactKey []byte
	tlsCert     string
	tlsKey      string
	metrics     *metrics
	logger      *log.Logger
	verbose     bool
}

type server struct {
	coordinator *federation.Coordinator
	authToken   string
	metrics     *metrics
	logger      *log.Logger
}

// newServer builds the default (no auth, in-memory, no TLS, logging to stderr)
// handler used by the existing tests and by any caller that does not configure
// a serverConfig.
func newServer(coordinator *federation.Coordinator) http.Handler {
	return newServerWithConfig(coordinator, serverConfig{
		metrics: newMetrics(),
		logger:  log.New(os.Stderr, "", log.LstdFlags),
	})
}

// newServerWithConfig wires the routes, request logging, optional bearer auth,
// and metrics counters. /health is always public; every /v1/federation/* route
// requires the bearer token when cfg.authToken is non-empty.
func newServerWithConfig(coordinator *federation.Coordinator, cfg serverConfig) http.Handler {
	metrics := cfg.metrics
	if metrics == nil {
		metrics = newMetrics()
	}
	logger := cfg.logger
	if logger == nil {
		logger = log.New(os.Stderr, "", log.LstdFlags)
	}
	s := &server{
		coordinator: coordinator,
		authToken:   cfg.authToken,
		metrics:     metrics,
		logger:      logger,
	}

	mux := http.NewServeMux()
	mux.HandleFunc("/health", s.handleHealth)
	mux.HandleFunc("/v1/federation/status", s.handleStatus)
	mux.HandleFunc("/v1/federation/rounds", s.handleCreateRound)
	mux.HandleFunc("/v1/federation/rounds/", s.handleRoundRoute)
	mux.HandleFunc("/v1/federation/metrics", s.handleMetrics)
	mux.HandleFunc("/", s.handleNotFound)

	var handler http.Handler = mux
	handler = s.withLogging(handler)
	handler = s.withAuth(handler)
	return handler
}

// metrics holds the counters exposed by GET /v1/federation/metrics. It is
// mutex-protected because handlers run concurrently.
type metrics struct {
	mu              sync.Mutex
	requests        int
	roundsStarted   int
	roundsCompleted int
	roundsPublished int
	updatesAccepted int
	updatesRejected int
	publishes       int
	errors          int
}

func newMetrics() *metrics {
	return &metrics{}
}

func (m *metrics) recordRequest() {
	m.mu.Lock()
	m.requests++
	m.mu.Unlock()
}

func (m *metrics) recordError() {
	m.mu.Lock()
	m.errors++
	m.mu.Unlock()
}

func (m *metrics) snapshot() map[string]int {
	m.mu.Lock()
	defer m.mu.Unlock()
	return map[string]int{
		"requests":         m.requests,
		"rounds_started":   m.roundsStarted,
		"rounds_completed": m.roundsCompleted,
		"rounds_published": m.roundsPublished,
		"updates_accepted": m.updatesAccepted,
		"updates_rejected": m.updatesRejected,
		"publishes":        m.publishes,
		"errors":           m.errors,
	}
}

func (m *metrics) count(name string) {
	m.mu.Lock()
	defer m.mu.Unlock()
	switch name {
	case "rounds_started":
		m.roundsStarted++
	case "rounds_completed":
		m.roundsCompleted++
	case "rounds_published":
		m.roundsPublished++
	case "updates_accepted":
		m.updatesAccepted++
	case "updates_rejected":
		m.updatesRejected++
	case "publishes":
		m.publishes++
	}
}

// withLogging logs one line per request to stderr with method/path/status/
// duration/round id. It never logs bodies, query strings, or headers (so no
// tokens or update data leak).
func (s *server) withLogging(next http.Handler) http.Handler {
	return http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		s.metrics.recordRequest()
		start := time.Now()
		recorder := &statusRecorder{ResponseWriter: w}
		next.ServeHTTP(recorder, r)
		if recorder.status >= 400 {
			s.metrics.recordError()
		}
		s.logger.Printf("request method=%s path=%s status=%d duration=%s round_id=%s",
			r.Method, r.URL.Path, recorder.status, time.Since(start).Round(time.Microsecond), roundIDFromPath(r.URL.Path))
	})
}

type statusRecorder struct {
	http.ResponseWriter
	status int
}

func (r *statusRecorder) WriteHeader(status int) {
	if r.status != 0 {
		return
	}
	r.status = status
	r.ResponseWriter.WriteHeader(status)
}

func (r *statusRecorder) Write(body []byte) (int, error) {
	if r.status == 0 {
		r.status = http.StatusOK
	}
	return r.ResponseWriter.Write(body)
}

func roundIDFromPath(path string) string {
	const prefix = "/v1/federation/rounds/"
	if !strings.HasPrefix(path, prefix) {
		return "-"
	}
	rest := strings.TrimPrefix(path, prefix)
	if end := strings.IndexByte(rest, '/'); end >= 0 {
		rest = rest[:end]
	}
	if rest == "" {
		return "-"
	}
	return rest
}

// withAuth enforces the bearer token on /v1/federation/* (but not /health).
// Missing or wrong credentials are 401 {"error":"unauthorized",...}.
func (s *server) withAuth(next http.Handler) http.Handler {
	return http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if s.authToken == "" || r.URL.Path == "/health" || !isFederationPath(r.URL.Path) {
			next.ServeHTTP(w, r)
			return
		}
		token, ok := bearerToken(r)
		if !ok || subtle.ConstantTimeCompare([]byte(token), []byte(s.authToken)) != 1 {
			writeJSON(w, http.StatusUnauthorized, errorResponse{
				Error:   "unauthorized",
				Message: "missing or invalid bearer token",
			})
			return
		}
		next.ServeHTTP(w, r)
	})
}

func isFederationPath(path string) bool {
	return path == "/v1/federation" || strings.HasPrefix(path, "/v1/federation/")
}

// bearerToken extracts a single "Bearer <token>" credential. The scheme is
// case-insensitive per RFC 7235; the token itself is opaque.
func bearerToken(r *http.Request) (string, bool) {
	parts := strings.Fields(r.Header.Get("Authorization"))
	if len(parts) != 2 || !strings.EqualFold(parts[0], "Bearer") || parts[1] == "" {
		return "", false
	}
	return parts[1], true
}

func (s *server) handleHealth(w http.ResponseWriter, r *http.Request) {
	if r.Method != http.MethodGet {
		writeMethodNotAllowed(w, r, http.MethodGet)
		return
	}
	writeJSON(w, http.StatusOK, statusResponse{Status: "ok"})
}

func (s *server) handleMetrics(w http.ResponseWriter, r *http.Request) {
	if r.Method != http.MethodGet {
		writeMethodNotAllowed(w, r, http.MethodGet)
		return
	}
	writeJSON(w, http.StatusOK, s.metrics.snapshot())
}

func (s *server) handleNotFound(w http.ResponseWriter, r *http.Request) {
	writeJSON(w, http.StatusNotFound, errorResponse{Error: "not_found", Message: "unknown endpoint"})
}

func (s *server) handleStatus(w http.ResponseWriter, r *http.Request) {
	if r.Method != http.MethodGet {
		writeMethodNotAllowed(w, r, http.MethodGet)
		return
	}
	writeJSON(w, http.StatusOK, statusResponse{Status: "ok"})
}

func (s *server) handleCreateRound(w http.ResponseWriter, r *http.Request) {
	if r.Method != http.MethodPost {
		writeMethodNotAllowed(w, r, http.MethodPost)
		return
	}
	raw, err := readLimitedBody(r)
	if err != nil {
		writeAPIError(w, err)
		return
	}
	var createBody createRoundRequestBody
	if err := decodeJSONBytes(&createBody, raw); err != nil {
		writeAPIError(w, err)
		return
	}
	req, err := createBody.startRoundRequest()
	if err != nil {
		writeAPIError(w, &federation.APIError{
			Code:    federation.CodeInvalidRequest,
			Message: err.Error(),
			Status:  http.StatusBadRequest,
		})
		return
	}
	round, err := s.coordinator.StartRound(req)
	if err != nil {
		writeAPIError(w, err)
		return
	}
	s.metrics.count("rounds_started")
	writeJSON(w, http.StatusCreated, startRoundResponse{
		Schema:       federation.SchemaRound,
		RoundID:      round.RoundID,
		CreatedAt:    round.CreatedAt,
		Strategy:     round.Strategy,
		Status:       round.Status,
		Participants: round.Participants,
		Dimension:    round.Dimension,
		F:            round.F,
		M:            round.M,
		BaseModel:    round.BaseModel,
		AdapterShape: round.AdapterShape,
		AdapterA:     round.AdapterA,
	})
}

func (s *server) handleRoundRoute(w http.ResponseWriter, r *http.Request) {
	rest := strings.TrimPrefix(r.URL.Path, "/v1/federation/rounds/")
	parts := strings.Split(rest, "/")
	if len(parts) == 1 && parts[0] != "" {
		if r.Method != http.MethodGet {
			writeMethodNotAllowed(w, r, http.MethodGet)
			return
		}
		round, err := s.coordinator.GetRound(parts[0])
		if err != nil {
			writeAPIError(w, err)
			return
		}
		writeJSON(w, http.StatusOK, round)
		return
	}
	if len(parts) != 2 || parts[0] == "" || parts[1] == "" {
		writeJSON(w, http.StatusNotFound, errorResponse{Error: "not_found", Message: "unknown endpoint"})
		return
	}
	roundID, action := parts[0], parts[1]
	switch action {
	case "updates", "complete", "publish":
	default:
		writeJSON(w, http.StatusNotFound, errorResponse{Error: "not_found", Message: "unknown endpoint"})
		return
	}
	if r.Method != http.MethodPost {
		writeMethodNotAllowed(w, r, http.MethodPost)
		return
	}
	switch action {
	case "updates":
		s.handleSubmitUpdate(w, r, roundID)
	case "complete":
		round, err := s.coordinator.CompleteRound(roundID)
		if err != nil {
			writeAPIError(w, err)
			return
		}
		s.metrics.count("rounds_completed")
		writeJSON(w, http.StatusOK, federation.CompleteResponse{
			RoundID:   round.RoundID,
			Status:    round.Status,
			Strategy:  round.Strategy,
			Accepted:  round.Accepted,
			Selected:  append([]int(nil), round.Selected...),
			Aggregate: append([]float64(nil), round.Aggregate...),
			Digest:    round.Digest,
		})
	case "publish":
		artifact, err := s.coordinator.PublishRound(roundID)
		if err != nil {
			writeAPIError(w, err)
			return
		}
		s.metrics.count("publishes")
		s.metrics.count("rounds_published")
		writeJSON(w, http.StatusOK, artifact)
	}
}

func (s *server) handleSubmitUpdate(w http.ResponseWriter, r *http.Request, roundID string) {
	body, err := readLimitedBody(r)
	if err != nil {
		writeAPIError(w, err)
		return
	}
	body = sanitizeNonFinite(body)
	var req updateRequestBody
	if err := decodeJSONBytes(&req, body); err != nil {
		writeAPIError(w, err)
		return
	}
	result, err := s.coordinator.SubmitUpdate(roundID, federation.SubmitUpdateRequest{
		ClientID: req.ClientID,
		Vector:   []float64(req.Vector),
		Digest:   req.Digest,
	})
	if err != nil {
		s.metrics.count("updates_rejected")
		writeAPIError(w, err)
		return
	}
	s.metrics.count("updates_accepted")
	writeJSON(w, http.StatusAccepted, result)
}

func readLimitedBody(r *http.Request) ([]byte, error) {
	body, err := io.ReadAll(io.LimitReader(r.Body, maxBodyBytes+1))
	if err != nil {
		return nil, &federation.APIError{
			Code:    federation.CodeInvalidRequest,
			Message: "failed to read request body",
			Status:  http.StatusBadRequest,
		}
	}
	if len(body) > maxBodyBytes {
		return nil, &federation.APIError{
			Code:    federation.CodeInvalidRequest,
			Message: "request body too large",
			Status:  http.StatusBadRequest,
		}
	}
	return bytes.TrimSpace(body), nil
}

func decodeJSONBytes(dst any, body []byte) error {
	if len(body) == 0 {
		return &federation.APIError{
			Code:    federation.CodeInvalidRequest,
			Message: "request body is required",
			Status:  http.StatusBadRequest,
		}
	}
	decoder := json.NewDecoder(bytes.NewReader(body))
	if err := decoder.Decode(dst); err != nil {
		return &federation.APIError{
			Code:    federation.CodeInvalidRequest,
			Message: "invalid JSON body: " + err.Error(),
			Status:  http.StatusBadRequest,
		}
	}
	if err := decoder.Decode(&struct{}{}); !errors.Is(err, io.EOF) {
		return &federation.APIError{
			Code:    federation.CodeInvalidRequest,
			Message: "request body must contain a single JSON value",
			Status:  http.StatusBadRequest,
		}
	}
	return nil
}

func writeJSON(w http.ResponseWriter, status int, payload any) {
	w.Header().Set("Content-Type", "application/json")
	w.WriteHeader(status)
	_ = json.NewEncoder(w).Encode(payload)
}

func writeAPIError(w http.ResponseWriter, err error) {
	status := http.StatusInternalServerError
	code := "internal_error"
	message := err.Error()
	var apiErr *federation.APIError
	if errors.As(err, &apiErr) {
		status = apiErr.Status
		code = apiErr.Code
		message = apiErr.Message
	}
	writeJSON(w, status, errorResponse{Error: code, Message: message})
}

func writeMethodNotAllowed(w http.ResponseWriter, r *http.Request, allowed string) {
	w.Header().Set("Allow", allowed)
	writeJSON(w, http.StatusMethodNotAllowed, errorResponse{
		Error:   "method_not_allowed",
		Message: "method " + r.Method + " is not allowed; expected " + allowed,
	})
}

// loadConfig reads the FL_* environment. FL_ADDR defaults to
// 127.0.0.1:8081. FL_STATE_DIR enables durable JSON snapshots;
// FL_ARTIFACT_KEY enables HMAC artifact signing (empty means unsigned);
// FL_AUTH_TOKEN enables bearer auth on /v1/federation/* (empty means none);
// FL_TLS_CERT+FL_TLS_KEY together enable HTTPS.
func loadConfig() (serverConfig, error) {
	cfg := serverConfig{
		addr:        envOrDefault("FL_ADDR", defaultAddr),
		stateDir:    os.Getenv("FL_STATE_DIR"),
		authToken:   os.Getenv("FL_AUTH_TOKEN"),
		artifactKey: []byte(os.Getenv("FL_ARTIFACT_KEY")),
		tlsCert:     os.Getenv("FL_TLS_CERT"),
		tlsKey:      os.Getenv("FL_TLS_KEY"),
		metrics:     newMetrics(),
		logger:      log.New(os.Stderr, "", log.LstdFlags),
		verbose:     true,
	}
	if len(cfg.artifactKey) == 0 {
		cfg.artifactKey = nil
	}
	if (cfg.tlsCert == "") != (cfg.tlsKey == "") {
		return cfg, errors.New("FL_TLS_CERT and FL_TLS_KEY must be set together (or both unset) to enable TLS")
	}
	return cfg, nil
}

func envOrDefault(key, fallback string) string {
	if value := os.Getenv(key); value != "" {
		return value
	}
	return fallback
}

// serve builds the handler and serves until ctx is cancelled or the listener
// fails. It prints "listening on <addr>" to stdout and serves HTTPS via
// ServeTLS when both TLS certificate and key are configured.
func serve(ctx context.Context, cfg serverConfig, coordinator *federation.Coordinator) error {
	handler := newServerWithConfig(coordinator, cfg)
	listener, err := net.Listen("tcp", cfg.addr)
	if err != nil {
		return fmt.Errorf("listen on %s: %w", cfg.addr, err)
	}
	httpServer := &http.Server{
		Handler:           handler,
		ReadHeaderTimeout: 5 * time.Second,
		ReadTimeout:       15 * time.Second,
		WriteTimeout:      30 * time.Second,
		IdleTimeout:       60 * time.Second,
	}
	fmt.Printf("listening on %s\n", cfg.addr)

	serveErr := make(chan error, 1)
	go func() {
		var err error
		if cfg.tlsCert != "" && cfg.tlsKey != "" {
			err = httpServer.ServeTLS(listener, cfg.tlsCert, cfg.tlsKey)
		} else {
			err = httpServer.Serve(listener)
		}
		if err != nil && !errors.Is(err, http.ErrServerClosed) {
			serveErr <- err
		}
	}()

	select {
	case err := <-serveErr:
		return err
	case <-ctx.Done():
	}

	shutdownCtx, cancel := context.WithTimeout(context.Background(), shutdownGrace)
	defer cancel()
	if err := httpServer.Shutdown(shutdownCtx); err != nil {
		_ = httpServer.Close()
		return fmt.Errorf("shutdown: %w", err)
	}
	return nil
}

// run loads configuration and durable state, then serves until SIGINT/SIGTERM
// or a bind/serve error. Corrupt state is a hard startup error (non-zero exit)
// so a restart never silently drops published rounds.
func run() error {
	cfg, err := loadConfig()
	if err != nil {
		return err
	}
	coordinator, err := federation.NewCoordinatorWithOptions(federation.Options{
		StateDir:    cfg.stateDir,
		ArtifactKey: cfg.artifactKey,
	})
	if err != nil {
		return fmt.Errorf("loading federation state: %w", err)
	}
	ctx, stop := signal.NotifyContext(context.Background(), os.Interrupt, syscall.SIGTERM)
	defer stop()
	return serve(ctx, cfg, coordinator)
}

func main() {
	if err := run(); err != nil {
		fmt.Fprintf(os.Stderr, "federationd: %v\n", err)
		os.Exit(1)
	}
}
