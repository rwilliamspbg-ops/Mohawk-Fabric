package gateway

import (
	"bytes"
	"context"
	"encoding/json"
	"fmt"
	"io"
	"net/http"
	"strings"
	"time"
)

const (
	workerPath   = "/v1/inference"
	maxErrorBody = 4096
)

// WorkerClient sends inference jobs to one registered worker. It performs
// exactly one attempt per call; retrying is the client's decision, never the
// Gateway's.
type WorkerClient struct {
	http  *http.Client
	token string
}

// NewWorkerClient builds a client with the given per-request timeout and an
// optional bearer token sent to workers.
func NewWorkerClient(timeout time.Duration, token string) *WorkerClient {
	if timeout <= 0 {
		timeout = DefaultTimeoutMS * time.Millisecond
	}
	return &WorkerClient{
		http: &http.Client{
			Timeout:   timeout,
			Transport: &http.Transport{MaxIdleConns: 64, MaxIdleConnsPerHost: 8},
		},
		token: token,
	}
}

// infer posts one job to one node. On failure it returns a *WorkerError; the
// caller maps it to a clear HTTP status and must not retry automatically.
func (c *WorkerClient) infer(ctx context.Context, node Node, job InferenceJob) (*WorkerResult, *WorkerError) {
	body, err := json.Marshal(job)
	if err != nil {
		return nil, &WorkerError{Code: "upstream_error", Message: "encode inference job: " + err.Error(), InFlight: true}
	}
	url := strings.TrimRight(node.URL, "/") + workerPath
	request, err := http.NewRequestWithContext(ctx, http.MethodPost, url, bytes.NewReader(body))
	if err != nil {
		return nil, &WorkerError{Code: "worker_unavailable", Message: "build worker request: " + err.Error(), Retryable: true}
	}
	request.Header.Set("Content-Type", "application/json")
	request.Header.Set("Accept", "application/json, text/event-stream")
	if c.token != "" {
		request.Header.Set("Authorization", "Bearer "+c.token)
	}

	response, err := c.http.Do(request)
	if err != nil {
		if ctx.Err() != nil {
			return nil, &WorkerError{Code: "upstream_timeout", Message: "worker request exceeded the gateway timeout: " + err.Error(), InFlight: true}
		}
		return nil, &WorkerError{Code: "worker_unavailable", Message: "worker is unreachable: " + err.Error(), InFlight: true, Retryable: true}
	}
	// Streamed responses are handed to the caller, which owns and closes the
	// body. Everything else is read fully here and closed on the way out.
	streamingResponse := job.Stream && strings.Contains(response.Header.Get("Content-Type"), "text/event-stream")
	if !streamingResponse {
		defer response.Body.Close()
	}

	if response.StatusCode != http.StatusOK {
		snippet := readSnippet(response.Body, maxErrorBody)
		return nil, &WorkerError{
			Code:      "upstream_error",
			Message:   fmt.Sprintf("worker returned HTTP %d: %s", response.StatusCode, snippet),
			Status:    response.StatusCode,
			InFlight:  true,
			Retryable: response.StatusCode == http.StatusTooManyRequests || response.StatusCode >= 500,
		}
	}

	if job.Stream {
		if strings.Contains(response.Header.Get("Content-Type"), "text/event-stream") {
			return &WorkerResult{Stream: true, streamReader: response.Body}, nil
		}
		// Some workers return a single JSON completion even when asked to
		// stream. Re-emit it as SSE so the client sees one consistent shape.
		raw, readErr := io.ReadAll(response.Body)
		if readErr != nil {
			return nil, &WorkerError{Code: "upstream_error", Message: "read worker stream: " + readErr.Error(), InFlight: true}
		}
		completion, parseErr := parseCompletion(raw)
		if parseErr != nil {
			return nil, &WorkerError{Code: "upstream_error", Message: parseErr.Error(), InFlight: true}
		}
		return &WorkerResult{Stream: true, Completion: completion}, nil
	}

	raw, err := io.ReadAll(response.Body)
	if err != nil {
		return nil, &WorkerError{Code: "upstream_error", Message: "read worker response: " + err.Error(), InFlight: true}
	}
	completion, parseErr := parseCompletion(raw)
	if parseErr != nil {
		return nil, &WorkerError{Code: "upstream_error", Message: parseErr.Error(), InFlight: true}
	}
	return &WorkerResult{Completion: completion}, nil
}

// parseCompletion validates a worker completion and normalizes the assistant
// message. A worker returning an OpenAI error object with 200 is rejected.
func parseCompletion(raw []byte) (Completion, error) {
	var probe map[string]json.RawMessage
	if err := json.Unmarshal(raw, &probe); err != nil {
		return Completion{}, fmt.Errorf("worker returned invalid JSON: %w", err)
	}
	if _, ok := probe["error"]; ok {
		return Completion{}, fmt.Errorf("worker returned an error payload: %s", string(probe["error"]))
	}
	var completion Completion
	if err := json.Unmarshal(raw, &completion); err != nil {
		return Completion{}, fmt.Errorf("worker returned invalid completion JSON: %w", err)
	}
	if len(completion.Choices) == 0 {
		return Completion{}, fmt.Errorf("worker returned no choices")
	}
	if completion.Choices[0].Message.Role == "" {
		completion.Choices[0].Message.Role = "assistant"
	}
	if completion.Choices[0].FinishReason == "" {
		completion.Choices[0].FinishReason = "stop"
	}
	if completion.Object == "" {
		completion.Object = "chat.completion"
	}
	if completion.ID == "" {
		completion.ID = "worker"
	}
	return completion, nil
}

// completionToSSE renders a completion as a minimal OpenAI-compatible SSE
// stream (one content chunk, then a finish chunk, then [DONE]). It is used when
// a worker answers a streaming request with JSON.
func completionToSSE(completion Completion) string {
	var builder strings.Builder
	content := ""
	finish := "stop"
	if len(completion.Choices) > 0 {
		content = completion.Choices[0].Message.Content
		if completion.Choices[0].FinishReason != "" {
			finish = completion.Choices[0].FinishReason
		}
	}
	writeChunk := func(payload any) {
		encoded, err := json.Marshal(payload)
		if err != nil {
			return
		}
		builder.WriteString("data: ")
		builder.Write(encoded)
		builder.WriteString("\n\n")
	}
	writeChunk(map[string]any{
		"id":      completion.ID,
		"object":  "chat.completion.chunk",
		"created": nowUnix(),
		"model":   completion.Model,
		"choices": []any{map[string]any{
			"index":         0,
			"delta":         map[string]any{"role": "assistant", "content": content},
			"finish_reason": "",
		}},
	})
	writeChunk(map[string]any{
		"id":      completion.ID,
		"object":  "chat.completion.chunk",
		"created": nowUnix(),
		"model":   completion.Model,
		"choices": []any{map[string]any{
			"index":         0,
			"delta":         map[string]any{},
			"finish_reason": finish,
		}},
	})
	builder.WriteString("data: [DONE]\n\n")
	return builder.String()
}

func nowUnix() int64 { return time.Now().Unix() }

// readSnippet reads a bounded error snippet from a worker body.
func readSnippet(body io.ReadCloser, limit int64) string {
	data, err := io.ReadAll(io.LimitReader(body, limit))
	if err != nil {
		return "<unreadable body>"
	}
	snippet := strings.TrimSpace(string(data))
	if len(snippet) > 200 {
		snippet = snippet[:200] + "..."
	}
	if snippet == "" {
		return "<empty body>"
	}
	return snippet
}
