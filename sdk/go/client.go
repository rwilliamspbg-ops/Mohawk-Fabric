package mohawk

import (
	"bufio"
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"net/http"
	"strconv"
	"strings"
	"time"
)

const defaultModel = "mock-model"

// Client is a thin Gateway client. It performs exactly one request per call:
// chat completions are never retried, so a 503 stays visible to the caller.
type Client struct {
	BaseURL    string
	APIKey     string
	Timeout    time.Duration
	HTTPClient *http.Client
	Model      string
}

// Option configures a Client.
type Option func(*Client)

// WithAPIKey sets the Bearer token sent as Authorization.
func WithAPIKey(key string) Option { return func(c *Client) { c.APIKey = key } }

// WithTimeout sets the per-request timeout.
func WithTimeout(timeout time.Duration) Option { return func(c *Client) { c.Timeout = timeout } }

// WithHTTPClient replaces the underlying HTTP client (for proxies/tests).
func WithHTTPClient(client *http.Client) Option { return func(c *Client) { c.HTTPClient = client } }

// WithModel sets the default model id.
func WithModel(model string) Option { return func(c *Client) { c.Model = model } }

// NewClient returns a Client for baseURL (for example http://127.0.0.1:8000).
func NewClient(baseURL string, opts ...Option) *Client {
	client := &Client{
		BaseURL:    strings.TrimRight(baseURL, "/"),
		Timeout:    30 * time.Second,
		HTTPClient: &http.Client{Timeout: 30 * time.Second},
		Model:      defaultModel,
	}
	for _, opt := range opts {
		opt(client)
	}
	return client
}

// TransportError means the Gateway could not be reached or the response was unusable.
type TransportError struct {
	Message string
}

func (e *TransportError) Error() string { return "transport: " + e.Message }

// APIError is a non-2xx Gateway response. It carries no retry metadata beyond
// an optional Retry-After hint; the caller decides what to do.
type APIError struct {
	Status     int
	Code       string
	Type       string
	Message    string
	Param      string
	Body       string
	Headers    http.Header
	RetryAfter time.Duration
}

func (e *APIError) Error() string {
	if e.Code != "" {
		return fmt.Sprintf("HTTP %d: %s (%s)", e.Status, e.Message, e.Code)
	}
	return fmt.Sprintf("HTTP %d: %s", e.Status, e.Message)
}

func (e *APIError) Exposed() bool {
	return e.Status == http.StatusNotFound || e.Status == http.StatusMethodNotAllowed
}

// ChatMessage is one role/content message.
type ChatMessage struct {
	Role    string `json:"role"`
	Content string `json:"content"`
}

// Usage reports token counts (may be zero if the Gateway omits them).
type Usage struct {
	PromptTokens     int `json:"prompt_tokens"`
	CompletionTokens int `json:"completion_tokens"`
	TotalTokens      int `json:"total_tokens"`
}

// Choice is one completion choice.
type Choice struct {
	Index        int         `json:"index"`
	Message      ChatMessage `json:"message"`
	FinishReason *string     `json:"finish_reason"`
}

// ChatCompletion is a non-streaming OpenAI-compatible response.
type ChatCompletion struct {
	ID      string   `json:"id"`
	Object  string   `json:"object"`
	Created int64    `json:"created"`
	Model   string   `json:"model"`
	Choices []Choice `json:"choices"`
	Usage   Usage    `json:"usage"`
}

// Text returns the first choice's content.
func (c ChatCompletion) Text() string {
	if len(c.Choices) == 0 {
		return ""
	}
	return c.Choices[0].Message.Content
}

type chatRequest struct {
	Model       string        `json:"model"`
	Messages    []ChatMessage `json:"messages"`
	MaxTokens   int           `json:"max_tokens"`
	Stream      bool          `json:"stream"`
	Temperature *float64      `json:"temperature,omitempty"`
	TopP        *float64      `json:"top_p,omitempty"`
	Stop        []string      `json:"stop,omitempty"`
}

// ChatOptions tunes a chat request.
type ChatOptions struct {
	Model       string
	MaxTokens   int
	Temperature *float64
	TopP        *float64
	Stop        []string
}

// validateMessages rejects empty or malformed inputs before any network call.
func validateMessages(messages []ChatMessage) error {
	if len(messages) == 0 {
		return &ContractError{Message: "messages: must contain at least one message"}
	}
	for i, message := range messages {
		switch message.Role {
		case "system", "user", "assistant", "tool":
		default:
			return &ContractError{Message: fmt.Sprintf("messages[%d].role: unsupported value %q", i, message.Role)}
		}
	}
	return nil
}

func (c *Client) request(ctx context.Context, method, path string, body any, out any) error {
	var reader io.Reader
	if body != nil {
		encoded, err := json.Marshal(body)
		if err != nil {
			return &TransportError{Message: fmt.Sprintf("encode request: %v", err)}
		}
		reader = bytes.NewReader(encoded)
	}
	req, err := http.NewRequestWithContext(ctx, method, c.BaseURL+path, reader)
	if err != nil {
		return &TransportError{Message: err.Error()}
	}
	req.Header.Set("Accept", "application/json")
	if body != nil {
		req.Header.Set("Content-Type", "application/json")
	}
	if c.APIKey != "" {
		req.Header.Set("Authorization", "Bearer "+c.APIKey)
	}
	resp, err := c.HTTPClient.Do(req)
	if err != nil {
		return &TransportError{Message: err.Error()}
	}
	defer resp.Body.Close()
	raw, err := io.ReadAll(resp.Body)
	if err != nil {
		return &TransportError{Message: err.Error()}
	}
	if resp.StatusCode >= 400 {
		apiErr := &APIError{
			Status:  resp.StatusCode,
			Body:    string(raw),
			Headers: resp.Header,
		}
		if retryAfter := resp.Header.Get("Retry-After"); retryAfter != "" {
			if seconds, err := strconv.Atoi(retryAfter); err == nil {
				apiErr.RetryAfter = time.Duration(seconds) * time.Second
			}
		}
		var payload struct {
			Error struct {
				Message string `json:"message"`
				Code    string `json:"code"`
				Type    string `json:"type"`
				Param   string `json:"param"`
			} `json:"error"`
		}
		if json.Unmarshal(raw, &payload) == nil {
			apiErr.Message = payload.Error.Message
			apiErr.Code = payload.Error.Code
			apiErr.Type = payload.Error.Type
			apiErr.Param = payload.Error.Param
			if apiErr.Message == "" {
				apiErr.Message = strings.TrimSpace(string(raw))
			}
		}
		return apiErr
	}
	if out != nil {
		if err := json.Unmarshal(raw, out); err != nil {
			return &TransportError{Message: fmt.Sprintf("decode response: %v", err)}
		}
	}
	return nil
}

// Health calls GET /health (liveness; public).
func (c *Client) Health(ctx context.Context) (map[string]any, error) {
	var out map[string]any
	err := c.request(ctx, http.MethodGet, "/health", nil, &out)
	return out, err
}

// Version calls GET /version.
func (c *Client) Version(ctx context.Context) (map[string]any, error) {
	var out map[string]any
	err := c.request(ctx, http.MethodGet, "/version", nil, &out)
	return out, err
}

// Model is one entry from GET /v1/models.
type Model struct {
	ID      string `json:"id"`
	Object  string `json:"object"`
	Created int64  `json:"created"`
	OwnedBy string `json:"owned_by"`
}

// ListModels calls GET /v1/models.
func (c *Client) ListModels(ctx context.Context) ([]Model, error) {
	var out struct {
		Object string  `json:"object"`
		Data   []Model `json:"data"`
	}
	if err := c.request(ctx, http.MethodGet, "/v1/models", nil, &out); err != nil {
		return nil, err
	}
	return out.Data, nil
}

// ModelIDs returns the advertised model ids.
func (c *Client) ModelIDs(ctx context.Context) ([]string, error) {
	models, err := c.ListModels(ctx)
	if err != nil {
		return nil, err
	}
	ids := make([]string, 0, len(models))
	for _, model := range models {
		ids = append(ids, model.ID)
	}
	return ids, nil
}

// ChatOptionsDefault returns a ChatOptions with the client defaults.
func (c *Client) ChatOptions() ChatOptions {
	return ChatOptions{Model: c.Model, MaxTokens: 128}
}

// ChatCompletion sends one non-streaming chat completion.
func (c *Client) ChatCompletion(ctx context.Context, messages []ChatMessage, opts ChatOptions) (ChatCompletion, error) {
	if err := validateMessages(messages); err != nil {
		return ChatCompletion{}, err
	}
	if opts.MaxTokens == 0 {
		opts.MaxTokens = 128
	}
	if opts.Model == "" {
		opts.Model = c.Model
	}
	body := chatRequest{
		Model:       opts.Model,
		Messages:    messages,
		MaxTokens:   opts.MaxTokens,
		Stream:      false,
		Temperature: opts.Temperature,
		TopP:        opts.TopP,
		Stop:        opts.Stop,
	}
	var result ChatCompletion
	if err := c.request(ctx, http.MethodPost, "/v1/chat/completions", body, &result); err != nil {
		return ChatCompletion{}, err
	}
	if len(result.Choices) == 0 {
		return ChatCompletion{}, &TransportError{Message: "response: choices must not be empty"}
	}
	return result, nil
}

// Stream is an incremental SSE stream.
type Stream struct {
	scanner *bufio.Scanner
	body    io.ReadCloser
	done    bool
}

// ChatStream opens a streaming chat completion. Call Close when done; Next
// returns io.EOF when the stream terminates ([DONE] or connection close).
func (c *Client) ChatStream(ctx context.Context, messages []ChatMessage, opts ChatOptions) (*Stream, error) {
	if err := validateMessages(messages); err != nil {
		return nil, err
	}
	if opts.MaxTokens == 0 {
		opts.MaxTokens = 128
	}
	if opts.Model == "" {
		opts.Model = c.Model
	}
	body := chatRequest{
		Model:       opts.Model,
		Messages:    messages,
		MaxTokens:   opts.MaxTokens,
		Stream:      true,
		Temperature: opts.Temperature,
		TopP:        opts.TopP,
		Stop:        opts.Stop,
	}
	encoded, err := json.Marshal(body)
	if err != nil {
		return nil, &TransportError{Message: err.Error()}
	}
	req, err := http.NewRequestWithContext(ctx, http.MethodPost, c.BaseURL+"/v1/chat/completions", bytes.NewReader(encoded))
	if err != nil {
		return nil, &TransportError{Message: err.Error()}
	}
	req.Header.Set("Accept", "text/event-stream")
	req.Header.Set("Content-Type", "application/json")
	if c.APIKey != "" {
		req.Header.Set("Authorization", "Bearer "+c.APIKey)
	}
	resp, err := c.HTTPClient.Do(req)
	if err != nil {
		return nil, &TransportError{Message: err.Error()}
	}
	if resp.StatusCode >= 400 {
		defer resp.Body.Close()
		raw, _ := io.ReadAll(resp.Body)
		apiErr := &APIError{Status: resp.StatusCode, Body: string(raw), Headers: resp.Header}
		var payload struct {
			Error struct {
				Message string `json:"message"`
				Code    string `json:"code"`
				Type    string `json:"type"`
			} `json:"error"`
		}
		if json.Unmarshal(raw, &payload) == nil {
			apiErr.Message = payload.Error.Message
			apiErr.Code = payload.Error.Code
			apiErr.Type = payload.Error.Type
		}
		return nil, apiErr
	}
	stream := &Stream{body: resp.Body}
	stream.scanner = bufio.NewScanner(resp.Body)
	stream.scanner.Buffer(make([]byte, 64*1024), 1024*1024)
	return stream, nil
}

// Next returns the next server-sent event chunk. The boolean is false at EOF.
func (s *Stream) Next() (chunk StreamChunk, ok bool, err error) {
	if s == nil || s.done {
		return StreamChunk{}, false, io.EOF
	}
	for s.scanner.Scan() {
		line := strings.TrimSpace(s.scanner.Text())
		if line == "" || !strings.HasPrefix(line, "data:") {
			continue
		}
		payload := strings.TrimSpace(strings.TrimPrefix(line, "data:"))
		if payload == "[DONE]" {
			s.done = true
			return StreamChunk{}, false, io.EOF
		}
		if err := json.Unmarshal([]byte(payload), &chunk); err != nil {
			return StreamChunk{}, false, &TransportError{Message: "malformed SSE data: " + err.Error()}
		}
		return chunk, true, nil
	}
	if err := s.scanner.Err(); err != nil {
		return StreamChunk{}, false, &TransportError{Message: err.Error()}
	}
	s.done = true
	return StreamChunk{}, false, io.EOF
}

// Close releases the underlying connection.
func (s *Stream) Close() error {
	if s == nil || s.body == nil {
		return nil
	}
	err := s.body.Close()
	s.body = nil
	return err
}

type StreamChoice struct {
	Index        int     `json:"index"`
	Delta        Delta   `json:"delta"`
	FinishReason *string `json:"finish_reason"`
}

// Delta is a streaming content/role delta.
type Delta struct {
	Role    *string `json:"role"`
	Content *string `json:"content"`
}

// StreamChunk is one SSE data payload.
type StreamChunk struct {
	ID      string         `json:"id"`
	Object  string         `json:"object"`
	Created int64          `json:"created"`
	Model   string         `json:"model"`
	Choices []StreamChoice `json:"choices"`
	Usage   *Usage         `json:"usage"`
}

// Text accumulates assistant content from a stream.
func Text(chunks []StreamChunk) string {
	var builder strings.Builder
	for _, chunk := range chunks {
		for _, choice := range chunk.Choices {
			if choice.Delta.Content != nil {
				builder.WriteString(*choice.Delta.Content)
			}
		}
	}
	return builder.String()
}

// NodeStatus is one entry from the optional /api/nodes endpoint.
type NodeStatus struct {
	NodeID     string `json:"node_id"`
	Status     string `json:"status"`
	LayerStart int    `json:"layer_start"`
	LayerEnd   int    `json:"layer_end"`
	Transport  string `json:"transport"`
}

// Nodes calls the optional /api/nodes endpoint. It returns ErrNotExposed when
// the Gateway does not provide it (404/405).
func (c *Client) Nodes(ctx context.Context) ([]NodeStatus, error) {
	var out struct {
		Nodes []NodeStatus `json:"nodes"`
	}
	err := c.request(ctx, http.MethodGet, "/api/nodes", nil, &out)
	if err != nil {
		var apiErr *APIError
		if errors.As(err, &apiErr) && (apiErr.Status == http.StatusNotFound || apiErr.Status == http.StatusMethodNotAllowed) {
			return nil, ErrNotExposed
		}
		return nil, err
	}
	return out.Nodes, nil
}

// FederationStatus calls the optional /api/federation/status endpoint.
func (c *Client) FederationStatus(ctx context.Context) (map[string]any, error) {
	var out map[string]any
	err := c.request(ctx, http.MethodGet, "/api/federation/status", nil, &out)
	if err != nil {
		var apiErr *APIError
		if errors.As(err, &apiErr) && (apiErr.Status == http.StatusNotFound || apiErr.Status == http.StatusMethodNotAllowed) {
			return nil, ErrNotExposed
		}
		return nil, err
	}
	return out, nil
}

// PluginStatus calls the optional /api/plugin/status endpoint.
func (c *Client) PluginStatus(ctx context.Context) (map[string]any, error) {
	var out map[string]any
	err := c.request(ctx, http.MethodGet, "/api/plugin/status", nil, &out)
	if err != nil {
		var apiErr *APIError
		if errors.As(err, &apiErr) && (apiErr.Status == http.StatusNotFound || apiErr.Status == http.StatusMethodNotAllowed) {
			return nil, ErrNotExposed
		}
		return nil, err
	}
	return out, nil
}

// ErrNotExposed is returned by optional status endpoints the Gateway does not implement.
var ErrNotExposed = errors.New("endpoint not exposed by Gateway")
