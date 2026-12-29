// Package gateway implements the Mohawk Fabric Gateway: an OpenAI-compatible
// edge that authenticates API keys, plans placement deterministically, routes
// each request to one worker, and records an append-only audit trail.
//
// The Gateway never retries an in-flight request. A request that reaches a
// worker and then fails (or times out) produces a clear 502/504/503; only the
// choice of worker happens before any request bytes are written, so switching
// to a healthy replica is selection, not a silent retry.
package gateway

import (
	"bytes"
	"crypto/sha256"
	"crypto/tls"
	"encoding/hex"
	"encoding/json"
	"fmt"
	"io"
	"log"
	"sort"
	"strings"
	"sync"
	"time"
)

// Product/version constants. Keep them in one place so /version and the docs
// cannot drift.
const (
	ProductName      = "Mohawk Fabric Gateway"
	Version          = "1.0.0"
	ContractVer      = "1.0.0"
	DefaultTransport = "ggml-rpc"
	PluginNote       = "the optional AF_XDP plugin is not required; the core runs without it"
	DefaultTimeoutMS = 30000
	DefaultMaxTokens = 256
	MaxBodyBytes     = 1 << 20 // 1 MiB, well above any chat completion
)

// Config is the Gateway configuration. Values come from the environment in
// cmd/gateway; tests construct the struct directly.
type Config struct {
	Addr            string        // listen address (main binds it; the handler does not)
	APIKeys         []string      // client API keys (X-API-Key or Authorization: Bearer)
	AdminKey        string        // optional operator key for /api/* reads and writes
	NodesFile       string        // optional JSON array of node registrations
	ModelsFile      string        // optional JSON array of model registrations
	AuditLog        string        // optional JSONL append path (in-memory ring is always kept)
	ControlPlaneURL string        // optional; proxies /api/federation/status and /api/plugin/status
	FederationURL   string        // optional; direct federationd status/metrics proxy
	FederationToken string        // bearer token for federationd
	WorkerToken     string        // bearer token sent to inference workers
	ControlPlaneTLS *tls.Config   // optional mTLS client config for the control plane (https)
	RequestTimeout  time.Duration // per-inference timeout
	ProbeInterval   time.Duration // worker health probe interval
	Logger          *log.Logger
}

// Node is a registered inference worker. URL is the Gateway extension the
// bridge manifest does not carry; capabilities come from the bridge
// mohawk.node_manifest document.
type Node struct {
	NodeID        string    `json:"node_id"`
	URL           string    `json:"url"`
	Transport     string    `json:"transport"`
	MaxLayers     int       `json:"max_layers"`
	MaxModelBytes int64     `json:"max_model_bytes"`
	CPUCores      int       `json:"cpu_cores"`
	RamBytes      int64     `json:"ram_bytes"`
	Healthy       bool      `json:"healthy"`
	LastChecked   time.Time `json:"last_checked"`
	LastError     string    `json:"last_error,omitempty"`
}

// Model is a registered model that the Gateway can place and serve. A model is
// served only by a worker that can host the full model (see docs/API.md).
type Model struct {
	ModelID     string    `json:"model_id"`
	ModelDigest string    `json:"model_digest"`
	TotalLayers int       `json:"total_layers"`
	WeightBytes int64     `json:"weight_bytes"`
	CreatedAt   time.Time `json:"created_at"`
}

// InferenceMessage is the bridge message shape (role/content strings).
type InferenceMessage struct {
	Role    string `json:"role"`
	Content string `json:"content"`
}

// InferenceJob is the bridge mohawk.inference_job document. The field set is
// closed: the Gateway forwards only these keys, matching
// bridge/bridge_contract.schema.json.
type InferenceJob struct {
	Schema      string             `json:"schema"`
	JobID       string             `json:"job_id"`
	PlanID      string             `json:"plan_id"`
	ModelDigest string             `json:"model_digest"`
	CreatedAt   time.Time          `json:"created_at"`
	Messages    []InferenceMessage `json:"messages"`
	MaxTokens   int                `json:"max_tokens"`
	Stream      bool               `json:"stream"`
	TimeoutMS   int                `json:"timeout_ms"`
	Priority    int                `json:"priority"`
}

// ChatMessage accepts a string or a list of text parts (OpenAI content parts).
type ChatMessage struct {
	Role    string          `json:"role"`
	Content json.RawMessage `json:"content"`
}

// chatRequest is the validated subset of an OpenAI chat completion request.
type chatRequest struct {
	Model     string        `json:"model"`
	Messages  []ChatMessage `json:"messages"`
	MaxTokens int           `json:"max_tokens,omitempty"`
	Stream    bool          `json:"stream,omitempty"`
}

// ChatCompletion is the non-streaming response shape.
type ChatCompletion struct {
	ID      string   `json:"id"`
	Object  string   `json:"object"`
	Created int64    `json:"created"`
	Model   string   `json:"model"`
	Choices []Choice `json:"choices"`
	Usage   Usage    `json:"usage"`
}

// Choice is one completion choice.
type Choice struct {
	Index        int     `json:"index"`
	Message      Message `json:"message"`
	FinishReason string  `json:"finish_reason"`
}

// Message is an assistant message.
type Message struct {
	Role    string `json:"role"`
	Content string `json:"content"`
}

// Usage reports token counts. When the worker does not supply counts the
// Gateway estimates them (see docs/API.md); estimates are documented as
// estimates, not tokenizer-accurate counts.
type Usage struct {
	PromptTokens     int `json:"prompt_tokens"`
	CompletionTokens int `json:"completion_tokens"`
	TotalTokens      int `json:"total_tokens"`
}

// WorkerResult is a successful worker inference response.
type WorkerResult struct {
	Completion   Completion
	Stream       bool
	streamReader io.ReadCloser
}

// body returns the client-facing body for a successful call: the worker's SSE
// stream, or a synthesized SSE stream when the worker returned JSON for a
// streaming request.
func (r *WorkerResult) body() io.ReadCloser {
	if r.streamReader != nil {
		return r.streamReader
	}
	return io.NopCloser(strings.NewReader(completionToSSE(r.Completion)))
}

// Completion is the worker's OpenAI-shaped completion.
type Completion struct {
	ID      string   `json:"id"`
	Object  string   `json:"object"`
	Created int64    `json:"created"`
	Model   string   `json:"model"`
	Choices []Choice `json:"choices"`
	Usage   Usage    `json:"usage"`
}

// WorkerError classifies a failed inference call. InFlight is true when the
// request was already written to the worker: the Gateway must not retry it.
type WorkerError struct {
	Code      string // worker_unavailable | upstream_error | upstream_timeout
	Message   string
	Status    int // worker HTTP status when known
	InFlight  bool
	Retryable bool // whether a client-side retry could succeed later
}

func (e *WorkerError) Error() string { return e.Code + ": " + e.Message }

// auditEntry is one append-only audit record. It never contains the API key,
// the request body, or message content.
type auditEntry struct {
	Timestamp     time.Time `json:"timestamp"`
	RequestID     string    `json:"request_id"`
	Method        string    `json:"method"`
	Path          string    `json:"path"`
	Status        int       `json:"status"`
	DurationMS    int64     `json:"duration_ms"`
	ClientIP      string    `json:"client_ip"`
	APIKeyID      string    `json:"api_key_id,omitempty"`
	Model         string    `json:"model,omitempty"`
	NodeID        string    `json:"node_id,omitempty"`
	PlanID        string    `json:"plan_id,omitempty"`
	ErrorCode     string    `json:"error_code,omitempty"`
	WorkerOutcome string    `json:"worker_outcome,omitempty"`
}

// apiKeyID returns a stable, non-reversible identifier for an API key so audit
// entries can correlate a caller without storing the key.
func apiKeyID(key string) string {
	sum := sha256.Sum256([]byte(key))
	return hex.EncodeToString(sum[:])[:16]
}

// Prometheus bucket boundaries (seconds) for request duration.
var requestBuckets = []float64{0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1, 2.5, 5, 10, 30, 60}

type counterEntry struct {
	name   string
	labels map[string]string
}

// Metrics is a dependency-free Prometheus text exporter. Counters and one
// request-duration histogram are exposed; label keys and metric names are
// sorted so output is stable and easy to assert on in tests.
type Metrics struct {
	mu              sync.Mutex
	counters        map[string]float64           // labelKey -> value
	labels          map[string]map[string]string // labelKey -> labels
	observations    map[string][]float64         // labelKey -> seconds
	histogramLabels map[string]map[string]string
}

// NewMetrics builds an exporter.
func NewMetrics() *Metrics {
	return &Metrics{
		counters:        map[string]float64{},
		labels:          map[string]map[string]string{},
		observations:    map[string][]float64{},
		histogramLabels: map[string]map[string]string{},
	}
}

// inc increments a named counter with labels.
func (m *Metrics) inc(name string, labels map[string]string) {
	key := labelKey(name, labels)
	m.mu.Lock()
	defer m.mu.Unlock()
	m.counters[key]++
	if _, ok := m.labels[key]; !ok {
		m.labels[key] = cloneLabels(labels)
	}
}

// observe records a histogram observation with labels (no le label).
func (m *Metrics) observe(name string, labels map[string]string, d time.Duration) {
	key := labelKey(name, labels)
	m.mu.Lock()
	defer m.mu.Unlock()
	if _, ok := m.histogramLabels[key]; !ok {
		m.histogramLabels[key] = cloneLabels(labels)
	}
	m.observations[key] = append(m.observations[key], d.Seconds())
}

// render writes the Prometheus text exposition format.
func (m *Metrics) render() []byte {
	m.mu.Lock()
	defer m.mu.Unlock()

	var out bytes.Buffer
	emit := func(format string, args ...any) {
		fmt.Fprintf(&out, format, args...)
	}

	// Counters: one HELP/TYPE per family, then every labelled series.
	counterFamilies := make(map[string]struct{})
	for key := range m.counters {
		counterFamilies[familyName(key)] = struct{}{}
	}
	for _, family := range sortedKeys(counterFamilies) {
		emit("# HELP %s Gateway counter.\n", family)
		emit("# TYPE %s counter\n", family)
	}
	keys := make([]string, 0, len(m.counters))
	for key := range m.counters {
		keys = append(keys, key)
	}
	sort.Strings(keys)
	for _, key := range keys {
		emit("%s %g\n", key, m.counters[key])
	}

	// Histograms: one family, cumulative buckets per label set.
	histogramFamilies := make(map[string]struct{})
	for key := range m.histogramLabels {
		histogramFamilies[familyName(key)] = struct{}{}
	}
	for _, family := range sortedKeys(histogramFamilies) {
		emit("# HELP %s Gateway request duration in seconds.\n", family)
		emit("# TYPE %s histogram\n", family)
	}
	hKeys := make([]string, 0, len(m.histogramLabels))
	for key := range m.histogramLabels {
		hKeys = append(hKeys, key)
	}
	sort.Strings(hKeys)
	for _, key := range hKeys {
		labels := m.histogramLabels[key]
		observations := m.observations[key]
		base := familyName(key)
		labelText := renderLabels(labels)
		for _, bucket := range requestBuckets {
			emit("%s_bucket{%s,le=\"%s\"} %d\n", base, labelText, formatBucket(bucket), countAtMost(observations, bucket))
		}
		emit("%s_bucket{%s,le=\"+Inf\"} %d\n", base, labelText, len(observations))
		emit("%s_sum{%s} %g\n", base, labelText, sumObservations(observations))
		emit("%s_count{%s} %d\n", base, labelText, len(observations))
	}
	return out.Bytes()
}

// familyName returns the metric name before the first '{'.
func familyName(key string) string {
	for i := 0; i < len(key); i++ {
		if key[i] == '{' {
			return key[:i]
		}
	}
	return key
}

func sortedKeys(set map[string]struct{}) []string {
	out := make([]string, 0, len(set))
	for key := range set {
		out = append(out, key)
	}
	sort.Strings(out)
	return out
}

// labelKey builds a stable, sorted-label key.
func labelKey(name string, labels map[string]string) string {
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

// renderLabels renders label values in sorted key order.
func renderLabels(labels map[string]string) string {
	keys := make([]string, 0, len(labels))
	for key := range labels {
		keys = append(keys, key)
	}
	sort.Strings(keys)
	out := ""
	for i, key := range keys {
		if i > 0 {
			out += ","
		}
		out += key + "=\"" + escapeLabel(labels[key]) + "\""
	}
	return out
}

func cloneLabels(labels map[string]string) map[string]string {
	cloned := make(map[string]string, len(labels))
	for key, value := range labels {
		cloned[key] = value
	}
	return cloned
}

func countAtMost(observations []float64, le float64) int {
	n := 0
	for _, observation := range observations {
		if observation <= le {
			n++
		}
	}
	return n
}

func sumObservations(observations []float64) float64 {
	total := 0.0
	for _, observation := range observations {
		total += observation
	}
	return total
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

// formatBucket renders a Prometheus bucket label.
func formatBucket(value float64) string {
	switch value {
	case 0.005:
		return "0.005"
	case 0.01:
		return "0.01"
	case 0.025:
		return "0.025"
	case 0.05:
		return "0.05"
	case 0.1:
		return "0.1"
	case 0.25:
		return "0.25"
	case 0.5:
		return "0.5"
	case 1:
		return "1"
	case 2.5:
		return "2.5"
	case 5:
		return "5"
	case 10:
		return "10"
	case 30:
		return "30"
	case 60:
		return "60"
	}
	return "+Inf"
}
