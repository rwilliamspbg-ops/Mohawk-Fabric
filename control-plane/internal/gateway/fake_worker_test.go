package gateway

import (
	"encoding/json"
	"io"
	"log"
	"net/http"
	"net/http/httptest"
	"sync"
	"testing"
	"time"
)

func testLogger(t *testing.T) *log.Logger {
	t.Helper()
	return log.New(io.Discard, "", 0)
}

// fakeWorker is a deterministic inference HTTP worker. It records every job it
// receives so tests can assert the exact bridge inference_job document, and it
// can be told to fail on the next request (HTTP error or mid-flight close)
// without the Gateway retrying.
type fakeWorker struct {
	server *httptest.Server

	mu         sync.Mutex
	jobs       []InferenceJob
	hits       int
	failStatus int
	// failAfterHeaders sends a 200 header, then closes the connection, which
	// simulates a worker dying after the request was written.
	failAfterHeaders bool
	delay            time.Duration
	content          string
	stream           bool
	streamChunks     int
	health           bool
}

func newFakeWorker(t *testing.T, content string) *fakeWorker {
	t.Helper()
	worker := &fakeWorker{content: content, health: true}
	worker.server = httptest.NewServer(http.HandlerFunc(worker.handle))
	t.Cleanup(worker.server.Close)
	return worker
}

func (w *fakeWorker) handle(response http.ResponseWriter, request *http.Request) {
	switch request.URL.Path {
	case "/health":
		if !w.health {
			response.WriteHeader(http.StatusServiceUnavailable)
			_, _ = response.Write([]byte(`{"status":"unhealthy"}`))
			return
		}
		_, _ = response.Write([]byte(`{"status":"ok"}`))
		return
	case "/v1/inference":
	default:
		response.WriteHeader(http.StatusNotFound)
		_, _ = response.Write([]byte(`{"error":"unknown worker endpoint"}`))
		return
	}
	if request.Method != http.MethodPost {
		response.WriteHeader(http.StatusMethodNotAllowed)
		return
	}

	w.mu.Lock()
	w.hits++
	var job InferenceJob
	decodeErr := json.NewDecoder(request.Body).Decode(&job)
	if decodeErr == nil {
		w.jobs = append(w.jobs, job)
	}
	failStatus, failHeaders, delay := w.failStatus, w.failAfterHeaders, w.delay
	content, stream, chunks := w.content, w.stream, w.streamChunks
	w.mu.Unlock()

	if decodeErr != nil {
		response.WriteHeader(http.StatusBadRequest)
		_, _ = response.Write([]byte(`{"error":"invalid job"}`))
		return
	}
	if failStatus != 0 {
		response.WriteHeader(failStatus)
		_, _ = response.Write([]byte(`{"error":{"message":"worker injected failure","type":"upstream_error","code":"injected"}}`))
		return
	}
	if failHeaders {
		response.WriteHeader(http.StatusOK)
		if flusher, ok := response.(http.Flusher); ok {
			flusher.Flush()
		}
		if delay > 0 {
			time.Sleep(delay)
		}
		if hijacker, ok := response.(http.Hijacker); ok {
			connection, _, err := hijacker.Hijack()
			if err == nil {
				_ = connection.Close()
			}
			return
		}
		// Without hijack support, just close the response.
		return
	}
	if delay > 0 {
		time.Sleep(delay)
	}
	if stream {
		w.writeSSE(response, content, chunks)
		return
	}
	writeJSON(response, http.StatusOK, Completion{
		ID:      "worker-completion",
		Object:  "chat.completion",
		Created: time.Now().Unix(),
		Model:   "fake",
		Choices: []Choice{{
			Index:        0,
			Message:      Message{Role: "assistant", Content: content},
			FinishReason: "stop",
		}},
		Usage: Usage{PromptTokens: 3, CompletionTokens: 2, TotalTokens: 5},
	})
}

func (w *fakeWorker) writeSSE(response http.ResponseWriter, content string, chunks int) {
	response.Header().Set("Content-Type", "text/event-stream")
	response.WriteHeader(http.StatusOK)
	if flusher, ok := response.(http.Flusher); ok {
		flusher.Flush()
	}
	if chunks <= 0 {
		chunks = 1
	}
	step := len(content) / chunks
	if step < 1 {
		step = len(content)
	}
	for index := 0; index < chunks; index++ {
		start := index * step
		end := start + step
		if index == chunks-1 {
			end = len(content)
		}
		if start >= end {
			continue
		}
		payload := map[string]any{
			"id":      "worker-stream",
			"object":  "chat.completion.chunk",
			"created": time.Now().Unix(),
			"model":   "fake",
			"choices": []any{map[string]any{
				"index": 0,
				"delta": map[string]any{"content": content[start:end]},
			}},
		}
		encoded, _ := json.Marshal(payload)
		_, _ = response.Write([]byte("data: "))
		_, _ = response.Write(encoded)
		_, _ = response.Write([]byte("\n\n"))
		if flusher, ok := response.(http.Flusher); ok {
			flusher.Flush()
		}
	}
	_, _ = response.Write([]byte("data: [DONE]\n\n"))
	if flusher, ok := response.(http.Flusher); ok {
		flusher.Flush()
	}
}

func (w *fakeWorker) jobCount() int {
	w.mu.Lock()
	defer w.mu.Unlock()
	return len(w.jobs)
}

func (w *fakeWorker) hitCount() int {
	w.mu.Lock()
	defer w.mu.Unlock()
	return w.hits
}

func (w *fakeWorker) lastJob() (InferenceJob, bool) {
	w.mu.Lock()
	defer w.mu.Unlock()
	if len(w.jobs) == 0 {
		return InferenceJob{}, false
	}
	return w.jobs[len(w.jobs)-1], true
}

func (w *fakeWorker) setFailStatus(status int) {
	w.mu.Lock()
	w.failStatus = status
	w.mu.Unlock()
}

func (w *fakeWorker) setFailAfterHeaders(enabled bool, delay time.Duration) {
	w.mu.Lock()
	w.failAfterHeaders = enabled
	w.delay = delay
	w.mu.Unlock()
}

func (w *fakeWorker) setContent(content string) {
	w.mu.Lock()
	w.content = content
	w.mu.Unlock()
}

func (w *fakeWorker) setStream(enabled bool, chunks int) {
	w.mu.Lock()
	w.stream = enabled
	w.streamChunks = chunks
	w.mu.Unlock()
}

func (w *fakeWorker) URL() string { return w.server.URL }

func newTestGateway(t *testing.T, nodes []Node, models []Model, mutate ...func(*Config)) (*Server, http.Handler) {
	t.Helper()
	cfg := Config{
		APIKeys:        []string{"test-api-key-0123456789"},
		AdminKey:       "test-admin-key-0123456789",
		RequestTimeout: 3 * time.Second,
		Logger:         testLogger(t),
	}
	for _, mutate := range mutate {
		mutate(&cfg)
	}
	server, err := NewServer(cfg)
	if err != nil {
		t.Fatalf("NewServer: %v", err)
	}
	for _, node := range nodes {
		server.mu.Lock()
		server.nodes[node.NodeID] = &node
		server.mu.Unlock()
	}
	for _, model := range models {
		copy := model
		server.mu.Lock()
		server.models[model.ModelID] = &copy
		server.mu.Unlock()
	}
	// Probe synchronously so the first request does not depend on the ticker.
	server.probeAll(t.Context())
	t.Cleanup(func() { _ = server.Close() })
	return server, server
}
