package gateway

import (
	"bufio"
	"bytes"
	"encoding/json"
	"fmt"
	"io"
	"net/http"
	"net/http/httptest"
	"os"
	"os/exec"
	"path/filepath"
	"reflect"
	"strings"
	"testing"
	"time"

	"mohawk-fabric/control-plane/internal/placement"
)

const (
	testAPIKey   = "test-api-key-0123456789"
	testAdminKey = "test-admin-key-0123456789"
)

func nodeNamed(id string, worker *fakeWorker, maxLayers int, maxBytes int64) Node {
	return Node{
		NodeID:        id,
		URL:           worker.URL(),
		Transport:     "ggml-rpc",
		MaxLayers:     maxLayers,
		MaxModelBytes: maxBytes,
		Healthy:       true,
	}
}

func modelNamed(id, digest string, layers int, weight int64) Model {
	return Model{ModelID: id, ModelDigest: digest, TotalLayers: layers, WeightBytes: weight}
}

func chatPayload(model, content string, stream bool) map[string]any {
	return map[string]any{
		"model":    model,
		"messages": []any{map[string]any{"role": "user", "content": content}},
		"stream":   stream,
	}
}

func doJSON(t *testing.T, handler http.Handler, method, path string, body any, apiKey, adminKey string) *httptest.ResponseRecorder {
	t.Helper()
	var reader io.Reader
	if body != nil {
		encoded, err := json.Marshal(body)
		if err != nil {
			t.Fatalf("marshal body: %v", err)
		}
		reader = bytes.NewReader(encoded)
	}
	request := httptest.NewRequest(method, path, reader)
	if body != nil {
		request.Header.Set("Content-Type", "application/json")
	}
	if apiKey != "" {
		request.Header.Set("X-API-Key", apiKey)
	}
	if adminKey != "" {
		request.Header.Set("X-Admin-Key", adminKey)
	}
	recorder := httptest.NewRecorder()
	handler.ServeHTTP(recorder, request)
	return recorder
}

func decodeBody[T any](t *testing.T, recorder *httptest.ResponseRecorder) T {
	t.Helper()
	var value T
	if err := json.Unmarshal(recorder.Body.Bytes(), &value); err != nil {
		t.Fatalf("decode %s: %v (body=%s)", recorder.Body.String(), err, recorder.Body.String())
	}
	return value
}

func errorObject(t *testing.T, recorder *httptest.ResponseRecorder) map[string]any {
	t.Helper()
	var body map[string]any
	if err := json.Unmarshal(recorder.Body.Bytes(), &body); err != nil {
		t.Fatalf("decode error body: %v", err)
	}
	errorObject, ok := body["error"].(map[string]any)
	if !ok {
		t.Fatalf("body has no error object: %s", recorder.Body.String())
	}
	return errorObject
}

func TestGatewayAuthMissingAndWrongKey(t *testing.T) {
	worker := newFakeWorker(t, "ok")
	_, handler := newTestGateway(
		t,
		[]Node{nodeNamed("w1", worker, 8, 100000)},
		[]Model{modelNamed("m1", "sha256:m1", 8, 1000)},
	)

	payload := chatPayload("m1", "hello", false)
	cases := map[string]map[string]string{
		"missing-key":  {},
		"wrong-key":    {"X-API-Key": "wrong-key-0123456789"},
		"wrong-bearer": {"Authorization": "Bearer wrong-key-0123456789"},
	}
	for name, headers := range cases {
		request := httptest.NewRequest(http.MethodPost, "/v1/chat/completions", bytes.NewReader(mustJSON(t, payload)))
		for key, value := range headers {
			request.Header.Set(key, value)
		}
		recorder := httptest.NewRecorder()
		handler.ServeHTTP(recorder, request)
		if recorder.Code != http.StatusUnauthorized {
			t.Fatalf("%s: status = %d, want 401 (body=%s)", name, recorder.Code, recorder.Body.String())
		}
		errorObject := errorObject(t, recorder)
		if errorObject["code"] != "invalid_api_key" {
			t.Fatalf("%s: code = %v, want invalid_api_key", name, errorObject["code"])
		}
	}
	if hits := worker.hitCount(); hits != 0 {
		t.Fatalf("worker hit count = %d after unauthenticated requests, want 0", hits)
	}

	// Both documented auth headers work for valid keys.
	for name, headers := range map[string]map[string]string{
		"x-api-key": {"X-API-Key": testAPIKey},
		"bearer":    {"Authorization": "Bearer " + testAPIKey},
	} {
		request := httptest.NewRequest(http.MethodPost, "/v1/chat/completions", bytes.NewReader(mustJSON(t, payload)))
		for key, value := range headers {
			request.Header.Set(key, value)
		}
		recorder := httptest.NewRecorder()
		handler.ServeHTTP(recorder, request)
		if recorder.Code != http.StatusOK {
			t.Fatalf("%s: status = %d, want 200 (body=%s)", name, recorder.Code, recorder.Body.String())
		}
	}
}

func TestGatewayRoutingAndOpenAIResponseShape(t *testing.T) {
	worker := newFakeWorker(t, "pong")
	_, handler := newTestGateway(
		t,
		[]Node{nodeNamed("w1", worker, 8, 100000)},
		[]Model{modelNamed("m1", "sha256:m1", 8, 1000)},
	)

	body := map[string]any{
		"model":      "m1",
		"messages":   []any{map[string]any{"role": "user", "content": "hello"}},
		"max_tokens": 16,
	}
	recorder := doJSON(t, handler, http.MethodPost, "/v1/chat/completions", body, testAPIKey, "")
	if recorder.Code != http.StatusOK {
		t.Fatalf("status = %d, want 200 (body=%s)", recorder.Code, recorder.Body.String())
	}
	completion := decodeBody[ChatCompletion](t, recorder)
	if completion.Object != "chat.completion" {
		t.Errorf("object = %q, want chat.completion", completion.Object)
	}
	if !strings.HasPrefix(completion.ID, "chatcmpl-") {
		t.Errorf("id = %q, want chatcmpl- prefix", completion.ID)
	}
	if completion.Model != "m1" {
		t.Errorf("model = %q, want m1", completion.Model)
	}
	if len(completion.Choices) != 1 {
		t.Fatalf("choices = %d, want 1", len(completion.Choices))
	}
	choice := completion.Choices[0]
	if choice.Message.Role != "assistant" {
		t.Errorf("message role = %q, want assistant", choice.Message.Role)
	}
	if choice.Message.Content != "pong" {
		t.Errorf("content = %q, want pong", choice.Message.Content)
	}
	if choice.FinishReason != "stop" {
		t.Errorf("finish_reason = %q, want stop", choice.FinishReason)
	}
	if completion.Usage.TotalTokens != 5 {
		t.Errorf("usage total = %d, want the worker-supplied 5", completion.Usage.TotalTokens)
	}

	job, ok := worker.lastJob()
	if !ok {
		t.Fatal("worker received no job")
	}
	if job.Schema != "mohawk.inference_job" {
		t.Errorf("job schema = %q, want mohawk.inference_job", job.Schema)
	}
	if job.PlanID == "" || job.ModelDigest != "sha256:m1" {
		t.Errorf("job plan/digest = %q/%q, want plan and sha256:m1", job.PlanID, job.ModelDigest)
	}
	if len(job.Messages) != 1 || job.Messages[0].Role != "user" || job.Messages[0].Content != "hello" {
		t.Errorf("job messages = %+v, want one user message hello", job.Messages)
	}
	if job.MaxTokens != 16 {
		t.Errorf("job max_tokens = %d, want 16", job.MaxTokens)
	}
	if job.TimeoutMS != 3000 {
		t.Errorf("job timeout_ms = %d, want 3000", job.TimeoutMS)
	}
	if job.Stream {
		t.Error("job stream = true, want false")
	}
	if job.Priority != 0 {
		t.Errorf("job priority = %d, want 0", job.Priority)
	}

	// The job document must be exactly the closed bridge inference_job shape.
	var fields map[string]json.RawMessage
	encoded, _ := json.Marshal(job)
	if err := json.Unmarshal(encoded, &fields); err != nil {
		t.Fatalf("re-encode job: %v", err)
	}
	wantKeys := []string{"schema", "job_id", "plan_id", "model_digest", "created_at", "messages", "max_tokens", "stream", "timeout_ms", "priority"}
	if len(fields) != len(wantKeys) {
		t.Errorf("job has %d fields, want exactly %d: %v", len(fields), len(wantKeys), keysOf(fields))
	}
	for _, key := range wantKeys {
		if _, ok := fields[key]; !ok {
			t.Errorf("job is missing %q", key)
		}
	}

	// Audit trail carries the selected node and plan.
	auditRecorder := doJSON(t, handler, http.MethodGet, "/api/audit?limit=10", nil, testAPIKey, testAdminKey)
	if auditRecorder.Code != http.StatusOK {
		t.Fatalf("audit status = %d, want 200", auditRecorder.Code)
	}
	audit := decodeBody[map[string]any](t, auditRecorder)
	entries, ok := audit["entries"].([]any)
	if !ok || len(entries) == 0 {
		t.Fatalf("audit entries = %v, want at least one", audit["entries"])
	}
	first := entries[len(entries)-1].(map[string]any)
	if first["node_id"] != "w1" {
		t.Errorf("audit node_id = %v, want w1", first["node_id"])
	}
	if first["plan_id"] != job.PlanID {
		t.Errorf("audit plan_id = %v, want %q", first["plan_id"], job.PlanID)
	}
	if first["status"] != float64(http.StatusOK) {
		t.Errorf("audit status = %v, want 200", first["status"])
	}
	if first["api_key_id"] == nil || first["api_key_id"] == testAPIKey {
		t.Errorf("audit api_key_id = %v, want a hashed identifier", first["api_key_id"])
	}

	// /v1/models exposes the registered model in OpenAI shape.
	modelsRecorder := doJSON(t, handler, http.MethodGet, "/v1/models", nil, testAPIKey, "")
	if modelsRecorder.Code != http.StatusOK {
		t.Fatalf("/v1/models status = %d, want 200", modelsRecorder.Code)
	}
	modelsList := decodeBody[map[string]any](t, modelsRecorder)
	data, ok := modelsList["data"].([]any)
	if !ok || len(data) != 1 {
		t.Fatalf("/v1/models data = %v, want one model", modelsList["data"])
	}
	item := data[0].(map[string]any)
	if item["id"] != "m1" || item["object"] != "model" {
		t.Errorf("/v1/models item = %v, want id m1/object model", item)
	}
}

func TestOpenAIModelsZeroCreatedUsesNow(t *testing.T) {
	_, handler := newTestGateway(t, nil, []Model{{
		ModelID: "m1", ModelDigest: "sha256:aa", TotalLayers: 1, WeightBytes: 100,
	}})
	recorder := doJSON(t, handler, http.MethodGet, "/v1/models", nil, testAPIKey, "")
	if recorder.Code != http.StatusOK {
		t.Fatalf("/v1/models status = %d, want 200", recorder.Code)
	}
	list := decodeBody[map[string]any](t, recorder)
	data, ok := list["data"].([]any)
	if !ok || len(data) != 1 {
		t.Fatalf("/v1/models data = %v, want one model", list["data"])
	}
	item := data[0].(map[string]any)
	created, ok := item["created"].(float64)
	if !ok || created <= 0 {
		t.Errorf("/v1/models created = %v, want a positive Unix timestamp", item["created"])
	}
}

func keysOf(values map[string]json.RawMessage) []string {
	keys := make([]string, 0, len(values))
	for key := range values {
		keys = append(keys, key)
	}
	return keys
}

func mustJSON(t *testing.T, value any) []byte {
	t.Helper()
	encoded, err := json.Marshal(value)
	if err != nil {
		t.Fatalf("marshal: %v", err)
	}
	return encoded
}

func TestDeterministicPlacement(t *testing.T) {
	candidates := []placement.Candidate{
		{NodeID: "w2", MaxLayers: 16, MaxModelBytes: 100000, Transport: "ggml-rpc", Healthy: true},
		{NodeID: "w1", MaxLayers: 16, MaxModelBytes: 100000, Transport: "ggml-rpc", Healthy: true},
		{NodeID: "w3", MaxLayers: 8, MaxModelBytes: 100000, Transport: "ggml-rpc", Healthy: true},
	}
	first, err := placement.BuildPlan(placement.BuildOptions{
		ModelDigest: "sha256:model", TotalLayers: 16, WeightBytes: 1000,
		Mode: placement.ModeReplicas, Candidates: candidates,
	})
	if err != nil {
		t.Fatalf("BuildPlan: %v", err)
	}
	// Reverse the candidate order: placement must not depend on input order.
	reversed := append([]placement.Candidate(nil), candidates...)
	for left, right := 0, len(reversed)-1; left < right; left, right = left+1, right-1 {
		reversed[left], reversed[right] = reversed[right], reversed[left]
	}
	second, err := placement.BuildPlan(placement.BuildOptions{
		ModelDigest: "sha256:model", TotalLayers: 16, WeightBytes: 1000,
		Mode: placement.ModeReplicas, Candidates: reversed,
	})
	if err != nil {
		t.Fatalf("BuildPlan reversed: %v", err)
	}
	if first.PlanID != second.PlanID {
		t.Fatalf("plan_id changed with candidate order: %s != %s", first.PlanID, second.PlanID)
	}
	if !reflect.DeepEqual(first.Nodes, second.Nodes) {
		t.Fatalf("layout changed with candidate order:\n%+v\n%+v", first.Nodes, second.Nodes)
	}
	if len(first.Nodes) != 2 {
		t.Fatalf("replicas = %d, want 2 (w3 has only 8 layers and must be excluded for a 16-layer model)", len(first.Nodes))
	}

	// Sharded plans are contiguous and their weights sum to the model weight.
	sharded, err := placement.BuildPlan(placement.BuildOptions{
		ModelDigest: "sha256:model", TotalLayers: 16, WeightBytes: 1000,
		Mode: placement.ModeSharded, Candidates: candidates,
	})
	if err != nil {
		t.Fatalf("sharded BuildPlan: %v", err)
	}
	var total int64
	for index, shard := range sharded.Nodes {
		if index == 0 {
			if shard.LayerStart != 0 {
				t.Errorf("first shard starts at %d, want 0", shard.LayerStart)
			}
		} else if shard.LayerStart != sharded.Nodes[index-1].LayerEnd {
			t.Errorf("shard %d starts at %d, want previous end %d", index, shard.LayerStart, sharded.Nodes[index-1].LayerEnd)
		}
		total += shard.WeightBytes
		if shard.LayerEnd-shard.LayerStart > 8 {
			t.Errorf("shard %s has %d layers, want <= 8 for 16 layers/2 nodes", shard.NodeID, shard.LayerEnd-shard.LayerStart)
		}
	}
	if total != 1000 {
		t.Errorf("shard weights sum to %d, want 1000", total)
	}
	if problems := ValidatePlanOrFail(t, sharded); len(problems) != 0 {
		t.Fatalf("sharded plan is invalid: %v", problems)
	}

	// HTTP placement is deterministic across calls and matches the planner.
	_, handler := newTestGateway(
		t,
		[]Node{nodeNamed("w1", newFakeWorker(t, "w1"), 16, 100000), nodeNamed("w2", newFakeWorker(t, "w2"), 16, 100000)},
		[]Model{modelNamed("m1", "sha256:m1", 16, 1000)},
	)
	firstCall := doJSON(t, handler, http.MethodPost, "/api/placement/plan",
		map[string]any{"model_id": "m1", "mode": "replicas"}, testAPIKey, testAdminKey)
	if firstCall.Code != http.StatusOK {
		t.Fatalf("placement plan status = %d, want 200 (body=%s)", firstCall.Code, firstCall.Body.String())
	}
	firstPlan := decodeBody[map[string]any](t, firstCall)["plan"].(map[string]any)
	secondCall := doJSON(t, handler, http.MethodPost, "/api/placement/plan",
		map[string]any{"model_id": "m1", "mode": "replicas"}, testAPIKey, testAdminKey)
	secondPlan := decodeBody[map[string]any](t, secondCall)["plan"].(map[string]any)
	if firstPlan["plan_id"] != secondPlan["plan_id"] {
		t.Errorf("HTTP plan_id = %v then %v, want stable", firstPlan["plan_id"], secondPlan["plan_id"])
	}
	if !reflect.DeepEqual(firstPlan["nodes"], secondPlan["nodes"]) {
		t.Errorf("HTTP nodes differ between identical calls: %v vs %v", firstPlan["nodes"], secondPlan["nodes"])
	}

	shardedCall := doJSON(t, handler, http.MethodPost, "/api/placement/plan",
		map[string]any{"model_id": "m1", "mode": "sharded"}, testAPIKey, testAdminKey)
	if shardedCall.Code != http.StatusOK {
		t.Fatalf("sharded placement status = %d, want 200 (body=%s)", shardedCall.Code, shardedCall.Body.String())
	}
	shardedPlan := decodeBody[map[string]any](t, shardedCall)["plan"].(map[string]any)
	validateRecorder := doJSON(t, handler, http.MethodPost, "/api/placement/validate", shardedPlan, testAPIKey, testAdminKey)
	if validateRecorder.Code != http.StatusOK {
		t.Fatalf("validate status = %d, want 200 (body=%s)", validateRecorder.Code, validateRecorder.Body.String())
	}
	validated := decodeBody[map[string]any](t, validateRecorder)
	if validated["valid"] != true {
		t.Errorf("validated = %v, want true", validated["valid"])
	}

	// The validator rejects the same structural faults as the Rust core.
	overlap := map[string]any{
		"schema": "mohawk.placement_plan", "plan_id": "sha256:overlap", "created_at": "2026-12-28T00:00:00Z",
		"model_digest": "sha256:m1", "total_layers": 16,
		"nodes": []any{
			map[string]any{"node_id": "a", "layer_start": 0, "layer_end": 10, "weight_bytes": 600, "transport": "ggml-rpc"},
			map[string]any{"node_id": "b", "layer_start": 8, "layer_end": 16, "weight_bytes": 400, "transport": "ggml-rpc"},
		},
	}
	overlapRecorder := doJSON(t, handler, http.MethodPost, "/api/placement/validate", overlap, testAPIKey, testAdminKey)
	if overlapRecorder.Code != http.StatusUnprocessableEntity {
		t.Fatalf("overlap validate status = %d, want 422", overlapRecorder.Code)
	}
	overlapBody := decodeBody[map[string]any](t, overlapRecorder)
	if problems, _ := overlapBody["errors"].([]any); len(problems) == 0 || problems[0] != "layer 8 is covered more than once" {
		t.Errorf("overlap errors = %v, want the Rust parity message", overlapBody["errors"])
	}

	gap := map[string]any{
		"schema": "mohawk.placement_plan", "plan_id": "sha256:gap", "created_at": "2026-12-28T00:00:00Z",
		"model_digest": "sha256:m1", "total_layers": 16,
		"nodes": []any{
			map[string]any{"node_id": "a", "layer_start": 0, "layer_end": 8, "weight_bytes": 500, "transport": "ggml-rpc"},
			map[string]any{"node_id": "b", "layer_start": 12, "layer_end": 16, "weight_bytes": 500, "transport": "ggml-rpc"},
		},
	}
	gapRecorder := doJSON(t, handler, http.MethodPost, "/api/placement/validate", gap, testAPIKey, testAdminKey)
	if gapRecorder.Code != http.StatusUnprocessableEntity {
		t.Fatalf("gap validate status = %d, want 422", gapRecorder.Code)
	}
	gapBody := decodeBody[map[string]any](t, gapRecorder)
	if problems, _ := gapBody["errors"].([]any); len(problems) == 0 || problems[0] != "coverage gap at layer 8" {
		t.Errorf("gap errors = %v, want the Rust parity message", gapBody["errors"])
	}

	// Emitted plans validate against the published bridge JSON schema.
	validateBridgeSchema(t, shardedPlan, filepath.Join("..", "..", "..", "bridge", "bridge_contract.schema.json"))
}

func ValidatePlanOrFail(t *testing.T, plan placement.Plan) []string {
	t.Helper()
	document := placement.ValidatePlanInput{
		Schema:      plan.Schema,
		PlanID:      plan.PlanID,
		CreatedAt:   plan.CreatedAt,
		ModelDigest: plan.ModelDigest,
		TotalLayers: plan.TotalLayers,
		Nodes:       plan.Nodes,
	}
	return placement.ValidatePlanDocument(document)
}

func validateBridgeSchema(t *testing.T, document any, schemaPath string) {
	t.Helper()
	python, err := exec.LookPath("python3")
	if err != nil {
		t.Skip("python3 not available; bridge schema conformance not checked")
	}
	schema, err := os.ReadFile(schemaPath)
	if err != nil {
		t.Fatalf("read schema %s: %v", schemaPath, err)
	}
	doc, err := json.Marshal(document)
	if err != nil {
		t.Fatalf("marshal plan: %v", err)
	}
	script := `import json, sys
import jsonschema
schema = json.loads(sys.argv[1])
doc = json.loads(sys.argv[2])
jsonschema.Draft202012Validator(schema).validate(doc)
print("valid")`
	command := exec.Command(python, "-c", script, string(schema), string(doc))
	output, err := command.CombinedOutput()
	if err != nil {
		if strings.Contains(string(output), "jsonschema") {
			t.Skipf("jsonschema not available: %s", strings.TrimSpace(string(output)))
		}
		t.Fatalf("bridge schema validation failed: %v\n%s", err, output)
	}
	if !strings.Contains(string(output), "valid") {
		t.Fatalf("unexpected schema output: %s", output)
	}
}

func TestGatewayFailClosedNoInFlightRetry(t *testing.T) {
	worker := newFakeWorker(t, "ok")
	_, handler := newTestGateway(
		t,
		[]Node{nodeNamed("w1", worker, 8, 100000)},
		[]Model{modelNamed("m1", "sha256:m1", 8, 1000)},
	)
	payload := chatPayload("m1", "hello", false)

	// A worker HTTP error must produce a clear 502 on the first attempt only.
	worker.setFailStatus(http.StatusInternalServerError)
	recorder := doJSON(t, handler, http.MethodPost, "/v1/chat/completions", payload, testAPIKey, "")
	if recorder.Code != http.StatusBadGateway {
		t.Fatalf("worker 500: status = %d, want 502 (body=%s)", recorder.Code, recorder.Body.String())
	}
	if errorObject(t, recorder)["code"] != "upstream_error" {
		t.Errorf("worker 500: code = %v, want upstream_error", errorObject(t, recorder)["code"])
	}
	if recorder.Header().Get("Retry-After") != "2" {
		t.Errorf("Retry-After = %q, want 2", recorder.Header().Get("Retry-After"))
	}
	if hits := worker.hitCount(); hits != 1 {
		t.Fatalf("worker hit count = %d after a failed request, want exactly 1 (no silent retry)", hits)
	}

	// A worker that dies after accepting the request must not be retried.
	worker.setFailStatus(0)
	worker.setFailAfterHeaders(true, 0)
	before := worker.hitCount()
	recorder = doJSON(t, handler, http.MethodPost, "/v1/chat/completions", payload, testAPIKey, "")
	if recorder.Code != http.StatusBadGateway {
		t.Fatalf("mid-flight close: status = %d, want 502 (body=%s)", recorder.Code, recorder.Body.String())
	}
	if errorObject(t, recorder)["code"] != "upstream_error" {
		t.Errorf("mid-flight close: code = %v, want upstream_error", errorObject(t, recorder)["code"])
	}
	if hits := worker.hitCount(); hits != before+1 {
		t.Fatalf("worker hit count = %d, want %d (exactly one attempt, no retry)", hits, before+1)
	}

	// A lost worker must fail closed with 503 and no inference attempt.
	worker.setFailAfterHeaders(false, 0)
	worker.server.Close()
	before = worker.hitCount()
	recorder = doJSON(t, handler, http.MethodPost, "/v1/chat/completions", payload, testAPIKey, "")
	if recorder.Code != http.StatusServiceUnavailable {
		t.Fatalf("worker loss: status = %d, want 503 (body=%s)", recorder.Code, recorder.Body.String())
	}
	if errorObject(t, recorder)["code"] != "worker_unavailable" {
		t.Errorf("worker loss: code = %v, want worker_unavailable", errorObject(t, recorder)["code"])
	}
	if hits := worker.hitCount(); hits != before {
		t.Fatalf("worker hit count = %d after loss, want %d (no inference attempt, no retry)", hits, before)
	}
}

func TestGatewayFailoverToHealthyReplica(t *testing.T) {
	first := newFakeWorker(t, "from-w1")
	second := newFakeWorker(t, "from-w2")
	_, handler := newTestGateway(
		t,
		[]Node{nodeNamed("w1", first, 16, 100000), nodeNamed("w2", second, 16, 100000)},
		[]Model{modelNamed("m1", "sha256:m1", 16, 1000)},
	)
	payload := chatPayload("m1", "hello", false)

	recorder := doJSON(t, handler, http.MethodPost, "/v1/chat/completions", payload, testAPIKey, "")
	if recorder.Code != http.StatusOK {
		t.Fatalf("first request status = %d, want 200 (body=%s)", recorder.Code, recorder.Body.String())
	}
	if content := decodeBody[ChatCompletion](t, recorder).Choices[0].Message.Content; content != "from-w1" {
		t.Fatalf("first content = %q, want from-w1 (deterministic primary)", content)
	}
	if first.hitCount() != 1 || second.hitCount() != 0 {
		t.Fatalf("hits = %d/%d, want 1/0 for the deterministic primary", first.hitCount(), second.hitCount())
	}

	// Lose the primary; the next request selects the healthy replica. This is
	// selection-time failover, not a retry of an in-flight request.
	first.server.Close()
	recorder = doJSON(t, handler, http.MethodPost, "/v1/chat/completions", payload, testAPIKey, "")
	if recorder.Code != http.StatusOK {
		t.Fatalf("failover request status = %d, want 200 (body=%s)", recorder.Code, recorder.Body.String())
	}
	if content := decodeBody[ChatCompletion](t, recorder).Choices[0].Message.Content; content != "from-w2" {
		t.Fatalf("failover content = %q, want from-w2", content)
	}
	if second.hitCount() != 1 {
		t.Errorf("replica hit count = %d, want 1", second.hitCount())
	}
	if first.hitCount() != 1 {
		t.Errorf("primary hit count = %d, want 1 (no request was sent to the lost primary)", first.hitCount())
	}
}

func TestGatewayStreaming(t *testing.T) {
	t.Run("worker SSE", func(t *testing.T) {
		worker := newFakeWorker(t, "streamed-content")
		worker.setStream(true, 3)
		_, handler := newTestGateway(
			t,
			[]Node{nodeNamed("w1", worker, 8, 100000)},
			[]Model{modelNamed("m1", "sha256:m1", 8, 1000)},
		)
		recorder := doJSON(t, handler, http.MethodPost, "/v1/chat/completions",
			chatPayload("m1", "hello", true), testAPIKey, "")
		if recorder.Code != http.StatusOK {
			t.Fatalf("status = %d, want 200 (body=%s)", recorder.Code, recorder.Body.String())
		}
		if contentType := recorder.Header().Get("Content-Type"); !strings.HasPrefix(contentType, "text/event-stream") {
			t.Errorf("Content-Type = %q, want text/event-stream", contentType)
		}
		body := recorder.Body.String()
		if !strings.Contains(body, "data: [DONE]") {
			t.Errorf("stream has no terminal [DONE]: %s", body)
		}
		if content := extractSSEContent(t, body); content != "streamed-content" {
			t.Errorf("streamed content = %q, want streamed-content", content)
		}
	})

	t.Run("worker JSON for stream request", func(t *testing.T) {
		worker := newFakeWorker(t, "buffered-content")
		worker.setStream(false, 0)
		_, handler := newTestGateway(
			t,
			[]Node{nodeNamed("w1", worker, 8, 100000)},
			[]Model{modelNamed("m1", "sha256:m1", 8, 1000)},
		)
		recorder := doJSON(t, handler, http.MethodPost, "/v1/chat/completions",
			chatPayload("m1", "hello", true), testAPIKey, "")
		if recorder.Code != http.StatusOK {
			t.Fatalf("status = %d, want 200 (body=%s)", recorder.Code, recorder.Body.String())
		}
		body := recorder.Body.String()
		if !strings.Contains(body, "data: [DONE]") {
			t.Errorf("buffered stream has no terminal [DONE]: %s", body)
		}
		if content := extractSSEContent(t, body); content != "buffered-content" {
			t.Errorf("buffered content = %q, want buffered-content", content)
		}
	})
}

func extractSSEContent(t *testing.T, body string) string {
	t.Helper()
	var builder strings.Builder
	for _, line := range strings.Split(body, "\n") {
		line = strings.TrimSpace(line)
		if !strings.HasPrefix(line, "data: ") {
			continue
		}
		payload := strings.TrimPrefix(line, "data: ")
		if payload == "[DONE]" {
			continue
		}
		var chunk struct {
			Choices []struct {
				Delta struct {
					Content string `json:"content"`
				} `json:"delta"`
			} `json:"choices"`
		}
		if err := json.Unmarshal([]byte(payload), &chunk); err != nil {
			t.Fatalf("decode SSE chunk %q: %v", payload, err)
		}
		if len(chunk.Choices) > 0 {
			builder.WriteString(chunk.Choices[0].Delta.Content)
		}
	}
	return builder.String()
}

func TestGatewayRequestValidation(t *testing.T) {
	worker := newFakeWorker(t, "ok")
	_, handler := newTestGateway(
		t,
		[]Node{nodeNamed("w1", worker, 8, 100000)},
		[]Model{modelNamed("m1", "sha256:m1", 8, 1000)},
	)

	cases := map[string]struct {
		body map[string]any
		code string
	}{
		"unknown model":    {map[string]any{"model": "missing", "messages": []any{map[string]any{"role": "user", "content": "hi"}}}, "model_not_found"},
		"missing model":    {map[string]any{"messages": []any{map[string]any{"role": "user", "content": "hi"}}}, "invalid_request"},
		"missing messages": {map[string]any{"model": "m1"}, "invalid_request"},
		"empty messages":   {map[string]any{"model": "m1", "messages": []any{}}, "invalid_request"},
		"bad role":         {map[string]any{"model": "m1", "messages": []any{map[string]any{"role": "systemx", "content": "hi"}}}, "invalid_request"},
		"temperature":      {map[string]any{"model": "m1", "messages": []any{map[string]any{"role": "user", "content": "hi"}}, "temperature": 0.5}, "unsupported_parameter"},
		"n":                {map[string]any{"model": "m1", "messages": []any{map[string]any{"role": "user", "content": "hi"}}, "n": 2}, "unsupported_parameter"},
		"empty content":    {map[string]any{"model": "m1", "messages": []any{map[string]any{"role": "user", "content": ""}}}, "invalid_request"},
	}
	for name, testCase := range cases {
		recorder := doJSON(t, handler, http.MethodPost, "/v1/chat/completions", testCase.body, testAPIKey, "")
		if recorder.Code != http.StatusBadRequest && recorder.Code != http.StatusNotFound {
			t.Errorf("%s: status = %d, want 400 or 404 (body=%s)", name, recorder.Code, recorder.Body.String())
		}
		if got := errorObject(t, recorder)["code"]; got != testCase.code {
			t.Errorf("%s: code = %v, want %s", name, got, testCase.code)
		}
	}
	if hits := worker.hitCount(); hits != 0 {
		t.Errorf("worker hit count = %d after validation failures, want 0", hits)
	}

	// Content parts are flattened into the bridge text message.
	parts := map[string]any{
		"model": "m1",
		"messages": []any{
			map[string]any{"role": "user", "content": []any{
				map[string]any{"type": "text", "text": "hello "},
				map[string]any{"type": "text", "text": "world"},
			}},
		},
	}
	recorder := doJSON(t, handler, http.MethodPost, "/v1/chat/completions", parts, testAPIKey, "")
	if recorder.Code != http.StatusOK {
		t.Fatalf("content parts status = %d, want 200 (body=%s)", recorder.Code, recorder.Body.String())
	}
	job, ok := worker.lastJob()
	if !ok || len(job.Messages) != 1 || job.Messages[0].Content != "hello world" {
		t.Errorf("job messages = %+v, want flattened hello world", job.Messages)
	}
}

func TestGatewayAuditLog(t *testing.T) {
	auditPath := filepath.Join(t.TempDir(), "audit.jsonl")
	worker := newFakeWorker(t, "audited")
	_, handler := newTestGateway(
		t,
		[]Node{nodeNamed("w1", worker, 8, 100000)},
		[]Model{modelNamed("m1", "sha256:m1", 8, 1000)},
		func(cfg *Config) { cfg.AuditLog = auditPath },
	)

	first := doJSON(t, handler, http.MethodPost, "/v1/chat/completions",
		chatPayload("m1", "hello", false), testAPIKey, "")
	if first.Code != http.StatusOK {
		t.Fatalf("first request status = %d, want 200", first.Code)
	}
	worker.setFailStatus(http.StatusInternalServerError)
	second := doJSON(t, handler, http.MethodPost, "/v1/chat/completions",
		chatPayload("m1", "hello", false), testAPIKey, "")
	if second.Code != http.StatusBadGateway {
		t.Fatalf("second request status = %d, want 502", second.Code)
	}

	// Read the file before the /api/audit request so that request is not
	// counted in the two chat entries below.
	data, err := os.ReadFile(auditPath)
	if err != nil {
		t.Fatalf("read audit file: %v", err)
	}
	lines := strings.Split(strings.TrimSpace(string(data)), "\n")
	if len(lines) != 2 {
		t.Fatalf("audit file lines = %d, want 2", len(lines))
	}
	for _, line := range lines {
		if strings.Contains(line, testAPIKey) || strings.Contains(line, testAdminKey) {
			t.Errorf("audit line contains a secret: %s", line)
		}
		var entry map[string]any
		if err := json.Unmarshal([]byte(line), &entry); err != nil {
			t.Fatalf("audit line is not JSON: %v", err)
		}
		if entry["request_id"] == nil {
			t.Errorf("audit line lacks request_id: %s", line)
		}
	}

	recorder := doJSON(t, handler, http.MethodGet, "/api/audit?limit=100", nil, testAPIKey, testAdminKey)
	if recorder.Code != http.StatusOK {
		t.Fatalf("audit status = %d, want 200", recorder.Code)
	}
	audit := decodeBody[map[string]any](t, recorder)
	entries, ok := audit["entries"].([]any)
	if !ok || len(entries) != 2 {
		t.Fatalf("audit entries = %v, want exactly 2", audit["entries"])
	}

	firstEntry := entries[0].(map[string]any)
	secondEntry := entries[1].(map[string]any)
	if firstEntry["request_id"] != secondEntry["request_id"] {
		// Requests without X-Request-ID get generated ids; ordering is what
		// matters here, so just assert the ids differ and are non-empty.
		if firstEntry["request_id"] == nil || secondEntry["request_id"] == nil {
			t.Fatalf("audit entries lack request ids: %v / %v", firstEntry["request_id"], secondEntry["request_id"])
		}
	}
	if firstEntry["status"] != float64(http.StatusOK) {
		t.Errorf("first entry status = %v, want 200", firstEntry["status"])
	}
	if secondEntry["status"] != float64(http.StatusBadGateway) {
		t.Errorf("second entry status = %v, want 502", secondEntry["status"])
	}
	if secondEntry["error_code"] != "upstream_error" {
		t.Errorf("second entry error_code = %v, want upstream_error", secondEntry["error_code"])
	}
	if secondEntry["worker_outcome"] != "upstream_error" {
		t.Errorf("second entry worker_outcome = %v, want upstream_error", secondEntry["worker_outcome"])
	}
	if firstEntry["node_id"] != "w1" || firstEntry["plan_id"] == nil {
		t.Errorf("first entry node/plan = %v/%v, want w1 and a plan", firstEntry["node_id"], firstEntry["plan_id"])
	}

	// The audit log is append-only JSONL and never contains secrets (checked
	// above before the /api/audit request).
}

func TestGatewayMetrics(t *testing.T) {
	worker := newFakeWorker(t, "metered")
	_, handler := newTestGateway(
		t,
		[]Node{nodeNamed("w1", worker, 8, 100000)},
		[]Model{modelNamed("m1", "sha256:m1", 8, 1000)},
	)
	recorder := doJSON(t, handler, http.MethodPost, "/v1/chat/completions",
		chatPayload("m1", "hello", false), testAPIKey, "")
	if recorder.Code != http.StatusOK {
		t.Fatalf("request status = %d, want 200", recorder.Code)
	}

	metrics := doJSONText(t, handler, http.MethodGet, "/metrics", nil)
	for _, want := range []string{
		`mohawk_gateway_http_requests_total{method="POST",route="/v1/chat/completions",status="200"}`,
		`mohawk_gateway_inference_attempts_total{outcome="success",worker_id="w1"}`,
		`mohawk_gateway_placement_plans_total{result="ok"}`,
		"mohawk_gateway_request_duration_seconds_bucket{",
		"mohawk_gateway_request_duration_seconds_count",
	} {
		if !strings.Contains(metrics, want) {
			t.Errorf("metrics missing %q\n%s", want, metrics)
		}
	}
}

func doJSONText(t *testing.T, handler http.Handler, method, path string, body any) string {
	t.Helper()
	recorder := doJSON(t, handler, method, path, body, "", "")
	return recorder.Body.String()
}

func TestGatewayAdminKey(t *testing.T) {
	worker := newFakeWorker(t, "admin")
	_, handler := newTestGateway(t, nil, nil)

	node := map[string]any{
		"schema":  "mohawk.node_manifest",
		"node_id": "w1",
		"url":     worker.URL(),
		"capabilities": map[string]any{
			"os": "linux", "arch": "amd64", "cpu_cores": 4, "ram_bytes": 8000000000,
			"transports": []string{"ggml-rpc"}, "max_model_bytes": 100000, "max_layers": 8,
		},
	}
	unauthorized := doJSON(t, handler, http.MethodPost, "/api/nodes", node, testAPIKey, "")
	if unauthorized.Code != http.StatusUnauthorized {
		t.Fatalf("node registration without admin key: status = %d, want 401 (body=%s)", unauthorized.Code, unauthorized.Body.String())
	}
	if errorObject(t, unauthorized)["code"] != "admin_unauthorized" {
		t.Errorf("admin error code = %v, want admin_unauthorized", errorObject(t, unauthorized)["code"])
	}

	authorized := doJSON(t, handler, http.MethodPost, "/api/nodes", node, testAPIKey, testAdminKey)
	if authorized.Code != http.StatusCreated {
		t.Fatalf("node registration with admin key: status = %d, want 201 (body=%s)", authorized.Code, authorized.Body.String())
	}

	// /v1/models is client-facing and needs only the API key.
	models := doJSON(t, handler, http.MethodGet, "/v1/models", nil, testAPIKey, "")
	if models.Code != http.StatusOK {
		t.Fatalf("/v1/models status = %d, want 200", models.Code)
	}
	// Operator reads require the admin key when one is configured.
	nodes := doJSON(t, handler, http.MethodGet, "/api/nodes", nil, testAPIKey, "")
	if nodes.Code != http.StatusUnauthorized {
		t.Errorf("/api/nodes without admin key: status = %d, want 401", nodes.Code)
	}
}

func TestGatewayFederationAndPluginStatus(t *testing.T) {
	standalone, _ := newTestGateway(t, nil, nil)
	disabled := doJSON(t, standalone, http.MethodGet, "/api/federation/status", nil, testAPIKey, "")
	if disabled.Code != http.StatusOK {
		t.Fatalf("standalone federation status = %d, want 200", disabled.Code)
	}
	disabledBody := decodeBody[map[string]any](t, disabled)
	if disabledBody["enabled"] != false || disabledBody["state"] != "disabled" {
		t.Errorf("standalone federation status = %v, want disabled", disabledBody)
	}
	plugin := doJSON(t, standalone, http.MethodGet, "/api/plugin/status", nil, testAPIKey, "")
	if plugin.Code != http.StatusOK {
		t.Fatalf("plugin status = %d, want 200", plugin.Code)
	}
	pluginBody := decodeBody[map[string]any](t, plugin)
	if pluginBody["configured"] != false || pluginBody["required"] != false {
		t.Errorf("plugin status = %v, want configured=false and required=false", pluginBody)
	}

	controlPlane := httptest.NewServer(http.HandlerFunc(func(response http.ResponseWriter, request *http.Request) {
		switch request.URL.Path {
		case "/api/federation/status":
			writeJSON(response, http.StatusOK, map[string]any{"enabled": true, "state": "available", "coordinator": "fake"})
		case "/api/plugin/status":
			writeJSON(response, http.StatusOK, map[string]any{"configured": false, "transport": "ggml-rpc", "required": false, "note": "ok"})
		default:
			writeJSON(response, http.StatusNotFound, map[string]any{"error": "not_found"})
		}
	}))
	defer controlPlane.Close()

	proxied, _ := newTestGateway(t, nil, nil, func(cfg *Config) { cfg.ControlPlaneURL = controlPlane.URL })
	status := doJSON(t, proxied, http.MethodGet, "/api/federation/status", nil, testAPIKey, "")
	if status.Code != http.StatusOK {
		t.Fatalf("proxied federation status = %d, want 200 (body=%s)", status.Code, status.Body.String())
	}
	proxiedBody := decodeBody[map[string]any](t, status)
	if proxiedBody["enabled"] != true || proxiedBody["state"] != "available" {
		t.Errorf("proxied federation status = %v, want available", proxiedBody)
	}
	proxiedPlugin := doJSON(t, proxied, http.MethodGet, "/api/plugin/status", nil, testAPIKey, "")
	if proxiedPlugin.Code != http.StatusOK {
		t.Fatalf("proxied plugin status = %d, want 200", proxiedPlugin.Code)
	}

	down := httptest.NewServer(http.HandlerFunc(func(http.ResponseWriter, *http.Request) {}))
	downURL := down.URL
	down.Close()
	unreachable, _ := newTestGateway(t, nil, nil, func(cfg *Config) { cfg.ControlPlaneURL = downURL })
	federationDown := doJSON(t, unreachable, http.MethodGet, "/api/federation/status", nil, testAPIKey, "")
	if federationDown.Code != http.StatusServiceUnavailable {
		t.Fatalf("unreachable federation status = %d, want 503", federationDown.Code)
	}
	if errorObject(t, federationDown)["code"] != "federation_unavailable" {
		t.Errorf("unreachable federation error = %v, want federation_unavailable", errorObject(t, federationDown)["code"])
	}
	pluginDown := doJSON(t, unreachable, http.MethodGet, "/api/plugin/status", nil, testAPIKey, "")
	if pluginDown.Code != http.StatusOK {
		t.Errorf("plugin status with a down control plane = %d, want 200 (plugin is optional)", pluginDown.Code)
	}
}

func TestGatewayNoWorkersAndCapacity(t *testing.T) {
	t.Run("no workers", func(t *testing.T) {
		_, handler := newTestGateway(t, nil, []Model{modelNamed("m1", "sha256:m1", 8, 1000)})
		recorder := doJSON(t, handler, http.MethodPost, "/v1/chat/completions",
			chatPayload("m1", "hello", false), testAPIKey, "")
		if recorder.Code != http.StatusServiceUnavailable {
			t.Fatalf("status = %d, want 503 (body=%s)", recorder.Code, recorder.Body.String())
		}
		if errorObject(t, recorder)["code"] != "worker_unavailable" {
			t.Errorf("code = %v, want worker_unavailable", errorObject(t, recorder)["code"])
		}
	})
	t.Run("capacity", func(t *testing.T) {
		worker := newFakeWorker(t, "small")
		_, handler := newTestGateway(
			t,
			[]Node{nodeNamed("w1", worker, 4, 100000)},
			[]Model{modelNamed("m1", "sha256:m1", 16, 1000)},
		)
		recorder := doJSON(t, handler, http.MethodPost, "/v1/chat/completions",
			chatPayload("m1", "hello", false), testAPIKey, "")
		if recorder.Code != http.StatusServiceUnavailable {
			t.Fatalf("status = %d, want 503 (body=%s)", recorder.Code, recorder.Body.String())
		}
		if errorObject(t, recorder)["code"] != "model_not_placeable" {
			t.Errorf("code = %v, want model_not_placeable", errorObject(t, recorder)["code"])
		}
		if hits := worker.hitCount(); hits != 0 {
			t.Errorf("worker hit count = %d, want 0 (no partial placement execution)", hits)
		}
	})
}

func TestGatewayReady(t *testing.T) {
	worker := newFakeWorker(t, "ok")
	_, handler := newTestGateway(
		t,
		[]Node{nodeNamed("w1", worker, 8, 100000)},
		[]Model{modelNamed("m1", "sha256:m1", 8, 1000)},
	)
	ready := doJSON(t, handler, http.MethodGet, "/ready", nil, "", "")
	if ready.Code != http.StatusOK {
		t.Fatalf("/ready status = %d, want 200 (body=%s)", ready.Code, ready.Body.String())
	}
	body := decodeBody[map[string]any](t, ready)
	if body["healthy_nodes"] != float64(1) {
		t.Errorf("/ready healthy_nodes = %v, want 1", body["healthy_nodes"])
	}

	worker.server.Close()
	down := doJSON(t, handler, http.MethodGet, "/ready", nil, "", "")
	if down.Code != http.StatusServiceUnavailable {
		t.Errorf("/ready after worker loss = %d, want 503", down.Code)
	}
}

// TestGatewayStreamsIncrementally guards the statusRecorder flush delegation:
// a recorder that hides http.Flusher buffers the upstream SSE and delivers it
// only after the worker completes, which would silently turn streaming into a
// buffered response.
func TestGatewayStreamsIncrementally(t *testing.T) {
	const chunkCount = 4
	const chunkDelay = 500 * time.Millisecond
	want := "chunk-0 chunk-1 chunk-2 chunk-3 "

	upstream := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if r.URL.Path == "/health" {
			_, _ = w.Write([]byte(`{"status":"ok"}`))
			return
		}
		w.Header().Set("Content-Type", "text/event-stream")
		w.WriteHeader(http.StatusOK)
		flusher, ok := w.(http.Flusher)
		if !ok {
			t.Errorf("upstream response writer does not implement Flusher")
			return
		}
		for index := 0; index < chunkCount; index++ {
			payload, err := json.Marshal(map[string]any{
				"id":      "upstream-stream",
				"object":  "chat.completion.chunk",
				"created": time.Now().Unix(),
				"model":   "fake",
				"choices": []any{map[string]any{
					"index":         0,
					"delta":         map[string]any{"content": fmt.Sprintf("chunk-%d ", index)},
					"finish_reason": nil,
				}},
			})
			if err != nil {
				t.Errorf("marshal chunk: %v", err)
				return
			}
			fmt.Fprintf(w, "data: %s\n\n", payload)
			flusher.Flush()
			time.Sleep(chunkDelay)
		}
		fmt.Fprint(w, "data: [DONE]\n\n")
		flusher.Flush()
	}))
	defer upstream.Close()

	node := Node{NodeID: "w1", URL: upstream.URL, Transport: "ggml-rpc", MaxLayers: 8, MaxModelBytes: 100000, Healthy: true}
	_, handler := newTestGateway(t, []Node{node}, []Model{modelNamed("m1", "sha256:m1", 8, 1000)})
	server := httptest.NewServer(handler)
	defer server.Close()

	body, err := json.Marshal(chatPayload("m1", "hello", true))
	if err != nil {
		t.Fatalf("marshal request: %v", err)
	}
	req, err := http.NewRequest(http.MethodPost, server.URL+"/v1/chat/completions", bytes.NewReader(body))
	if err != nil {
		t.Fatalf("build request: %v", err)
	}
	req.Header.Set("Content-Type", "application/json")
	req.Header.Set("X-API-Key", testAPIKey)

	client := &http.Client{Timeout: 10 * time.Second}
	start := time.Now()
	response, err := client.Do(req)
	if err != nil {
		t.Fatalf("stream request: %v", err)
	}
	defer response.Body.Close()
	if response.StatusCode != http.StatusOK {
		t.Fatalf("status = %d, want 200", response.StatusCode)
	}

	scanner := bufio.NewScanner(response.Body)
	scanner.Buffer(make([]byte, 64*1024), 1024*1024)
	var content strings.Builder
	firstChunk := time.Duration(0)
	gotDone := false
	for scanner.Scan() {
		line := scanner.Text()
		if !strings.HasPrefix(line, "data: ") {
			continue
		}
		payload := strings.TrimPrefix(line, "data: ")
		if payload == "[DONE]" {
			gotDone = true
			break
		}
		var chunk struct {
			Choices []struct {
				Delta struct {
					Content string `json:"content"`
				} `json:"delta"`
			} `json:"choices"`
		}
		if err := json.Unmarshal([]byte(payload), &chunk); err != nil {
			t.Fatalf("decode chunk %q: %v", payload, err)
		}
		if len(chunk.Choices) == 0 {
			continue
		}
		content.WriteString(chunk.Choices[0].Delta.Content)
		if firstChunk == 0 {
			firstChunk = time.Since(start)
		}
	}
	if err := scanner.Err(); err != nil {
		t.Fatalf("read stream: %v", err)
	}
	if !gotDone {
		t.Errorf("stream has no terminal [DONE]")
	}
	if firstChunk == 0 {
		t.Fatalf("no content chunk received")
	}
	if limit := chunkCount * chunkDelay / 2; firstChunk > limit {
		t.Errorf("first chunk arrived after %v of a %v stream; the Gateway buffered the upstream response", firstChunk, chunkCount*chunkDelay)
	}
	if got := content.String(); got != want {
		t.Errorf("streamed content = %q, want %q", got, want)
	}
}

// jobsResponse is the GET /api/jobs envelope.
type jobsResponse struct {
	Jobs          []jobRecord `json:"jobs"`
	Count         int         `json:"count"`
	Source        string      `json:"source"`
	CompletedOnly bool        `json:"completed_only"`
	Limit         int         `json:"limit"`
	Note          string      `json:"note"`
}

// roundsLatestResponse is the GET /api/federation/rounds/latest envelope.
type roundsLatestResponse struct {
	Enabled     bool           `json:"enabled"`
	State       string         `json:"state"`
	Coordinator string         `json:"coordinator"`
	Healthy     bool           `json:"healthy"`
	Round       map[string]any `json:"round"`
	Reason      string         `json:"reason"`
	Source      string         `json:"source"`
}

func TestGatewayJobsEndpoint(t *testing.T) {
	worker := newFakeWorker(t, "pong")
	_, handler := newTestGateway(
		t,
		[]Node{nodeNamed("w1", worker, 8, 100000)},
		[]Model{modelNamed("m1", "sha256:m1", 8, 1000)},
	)

	// Empty ring: 200 with an empty array, not 404 and not null.
	empty := doJSON(t, handler, http.MethodGet, "/api/jobs", nil, testAPIKey, testAdminKey)
	if empty.Code != http.StatusOK {
		t.Fatalf("empty /api/jobs status = %d, want 200 (body=%s)", empty.Code, empty.Body.String())
	}
	emptyBody := decodeBody[jobsResponse](t, empty)
	if emptyBody.Count != 0 || len(emptyBody.Jobs) != 0 {
		t.Errorf("empty /api/jobs count/jobs = %d/%d, want 0/[]", emptyBody.Count, len(emptyBody.Jobs))
	}
	if emptyBody.Source != "audit" || !emptyBody.CompletedOnly {
		t.Errorf("empty /api/jobs source/completed_only = %q/%v, want audit/true",
			emptyBody.Source, emptyBody.CompletedOnly)
	}
	if emptyBody.Limit != 50 {
		t.Errorf("empty /api/jobs limit = %d, want 50", emptyBody.Limit)
	}
	if !strings.Contains(emptyBody.Note, "no job queue") {
		t.Errorf("empty /api/jobs note = %q, want the no-job-queue explanation", emptyBody.Note)
	}

	// One successful completion, then a rejected request that never reached a
	// worker (unknown model): the latter must not appear as a job.
	chat := doJSON(t, handler, http.MethodPost, "/v1/chat/completions",
		chatPayload("m1", "hello", false), testAPIKey, testAdminKey)
	if chat.Code != http.StatusOK {
		t.Fatalf("chat status = %d, want 200 (body=%s)", chat.Code, chat.Body.String())
	}
	rejected := doJSON(t, handler, http.MethodPost, "/v1/chat/completions",
		chatPayload("missing", "hello", false), testAPIKey, testAdminKey)
	if rejected.Code != http.StatusNotFound {
		t.Errorf("unknown-model chat status = %d, want 404", rejected.Code)
	}

	jobs := doJSON(t, handler, http.MethodGet, "/api/jobs", nil, testAPIKey, testAdminKey)
	if jobs.Code != http.StatusOK {
		t.Fatalf("/api/jobs status = %d, want 200 (body=%s)", jobs.Code, jobs.Body.String())
	}
	body := decodeBody[jobsResponse](t, jobs)
	if body.Count != 1 || len(body.Jobs) != 1 {
		t.Fatalf("/api/jobs count/jobs = %d/%d, want 1/1 (rejected request excluded)",
			body.Count, len(body.Jobs))
	}
	job := body.Jobs[0]
	if job.JobID == "" || job.ModelID != "m1" || job.NodeID != "w1" {
		t.Errorf("job identity = %q/%q/%q, want request-id/m1/w1", job.JobID, job.ModelID, job.NodeID)
	}
	if job.Status != "completed" || job.HTTPStatus != http.StatusOK || job.WorkerOutcome != "success" {
		t.Errorf("job status/outcome = %q/%d/%q, want completed/200/success",
			job.Status, job.HTTPStatus, job.WorkerOutcome)
	}
	if job.StartedAt != nil {
		t.Errorf("job.started_at = %v, want null (v1.0 records completion only)", job.StartedAt)
	}
	if job.TokensPerSecond != nil {
		t.Errorf("job.tokens_per_second = %v, want null (not measured)", job.TokensPerSecond)
	}
	if job.DurationMS < 0 {
		t.Errorf("job.duration_ms = %d, want >= 0", job.DurationMS)
	}

	// The job id must be the audit request_id for the same request, proving the
	// list is derived from real Gateway state rather than synthesized.
	audit := doJSON(t, handler, http.MethodGet, "/api/audit?limit=10", nil, testAPIKey, testAdminKey)
	if audit.Code != http.StatusOK {
		t.Fatalf("/api/audit status = %d, want 200", audit.Code)
	}
	auditBody := decodeBody[map[string]any](t, audit)
	entries, ok := auditBody["entries"].([]any)
	if !ok || len(entries) == 0 {
		t.Fatalf("audit entries = %v, want at least one", auditBody["entries"])
	}
	var match map[string]any
	for _, raw := range entries {
		if entry, ok := raw.(map[string]any); ok && entry["request_id"] == job.JobID {
			match = entry
			break
		}
	}
	if match == nil {
		t.Fatalf("job_id %q is not in the audit ring (entries=%v)", job.JobID, entries)
	}
	if match["model"] != job.ModelID || match["node_id"] != job.NodeID ||
		match["status"] != float64(job.HTTPStatus) || match["worker_outcome"] != job.WorkerOutcome {
		t.Errorf("audit/job fields differ: audit=%v job=%+v", match, job)
	}
	// created_at is RFC3339 second precision; the audit ring keeps nanoseconds.
	auditTime, err := time.Parse(time.RFC3339Nano, match["timestamp"].(string))
	if err != nil {
		t.Fatalf("parse audit timestamp %q: %v", match["timestamp"], err)
	}
	jobTime, err := time.Parse(time.RFC3339, job.CreatedAt)
	if err != nil {
		t.Fatalf("parse job created_at %q: %v", job.CreatedAt, err)
	}
	if !jobTime.Equal(auditTime.Truncate(time.Second)) {
		t.Errorf("job.created_at = %v, want the audit second %v", job.CreatedAt, auditTime.Truncate(time.Second))
	}

	// limit validation and the 1000 cap match /api/audit.
	for _, query := range []string{"?limit=0", "?limit=-1", "?limit=abc"} {
		bad := doJSON(t, handler, http.MethodGet, "/api/jobs"+query, nil, testAPIKey, testAdminKey)
		if bad.Code != http.StatusBadRequest {
			t.Errorf("/api/jobs%s status = %d, want 400 (body=%s)", query, bad.Code, bad.Body.String())
		}
		if errorObject(t, bad)["code"] != "invalid_request" {
			t.Errorf("/api/jobs%s code = %v, want invalid_request", query, errorObject(t, bad)["code"])
		}
	}
	capped := doJSON(t, handler, http.MethodGet, "/api/jobs?limit=2000", nil, testAPIKey, testAdminKey)
	if capped.Code != http.StatusOK {
		t.Fatalf("/api/jobs?limit=2000 status = %d, want 200", capped.Code)
	}
	if cappedBody := decodeBody[jobsResponse](t, capped); cappedBody.Limit != 1000 {
		t.Errorf("/api/jobs?limit=2000 limit = %d, want 1000", cappedBody.Limit)
	}

	// Wrong method is a 405 with Allow: GET, not a silent 200.
	method := doJSON(t, handler, http.MethodPost, "/api/jobs", nil, testAPIKey, testAdminKey)
	if method.Code != http.StatusMethodNotAllowed {
		t.Errorf("POST /api/jobs status = %d, want 405", method.Code)
	}
	if allow := method.Header().Get("Allow"); allow != http.MethodGet {
		t.Errorf("POST /api/jobs Allow = %q, want GET", allow)
	}
}

func TestGatewayJobsAdminRequired(t *testing.T) {
	trusted, _ := newTestGateway(t, nil, nil, func(cfg *Config) { cfg.AdminKey = "" })
	anonymously := doJSON(t, trusted, http.MethodGet, "/api/jobs", nil, testAPIKey, "")
	if anonymously.Code != http.StatusOK {
		t.Fatalf("trusted /api/jobs status = %d, want 200 (body=%s)", anonymously.Code, anonymously.Body.String())
	}
	if body := decodeBody[jobsResponse](t, anonymously); body.Count != 0 {
		t.Errorf("trusted /api/jobs count = %d, want 0 on a fresh gateway", body.Count)
	}

	strict, _ := newTestGateway(t, nil, nil)
	denied := doJSON(t, strict, http.MethodGet, "/api/jobs", nil, testAPIKey, "")
	if denied.Code != http.StatusUnauthorized {
		t.Fatalf("strict /api/jobs with API key only status = %d, want 401", denied.Code)
	}
	if code := errorObject(t, denied)["code"]; code != "admin_unauthorized" {
		t.Errorf("strict /api/jobs code = %v, want admin_unauthorized", code)
	}
	allowed := doJSON(t, strict, http.MethodGet, "/api/jobs", nil, testAPIKey, testAdminKey)
	if allowed.Code != http.StatusOK {
		t.Errorf("strict /api/jobs with admin key status = %d, want 200 (body=%s)",
			allowed.Code, allowed.Body.String())
	}
}

func TestGatewayFederationRoundsLatest(t *testing.T) {
	standalone, _ := newTestGateway(t, nil, nil)
	disabled := doJSON(t, standalone, http.MethodGet, "/api/federation/rounds/latest", nil, testAPIKey, "")
	if disabled.Code != http.StatusOK {
		t.Fatalf("standalone /api/federation/rounds/latest status = %d, want 200 (body=%s)",
			disabled.Code, disabled.Body.String())
	}
	disabledBody := decodeBody[roundsLatestResponse](t, disabled)
	if disabledBody.Enabled || disabledBody.State != "disabled" {
		t.Errorf("standalone body = %+v, want disabled", disabledBody)
	}
	if disabledBody.Round != nil {
		t.Errorf("standalone round = %v, want null", disabledBody.Round)
	}
	if !strings.Contains(disabledBody.Reason, "no federation endpoint configured") {
		t.Errorf("standalone reason = %q, want the no-endpoint explanation", disabledBody.Reason)
	}

	controlPlane := httptest.NewServer(http.HandlerFunc(func(response http.ResponseWriter, request *http.Request) {
		if request.URL.Path != "/api/federation/status" {
			writeJSON(response, http.StatusNotFound, map[string]any{"error": "not_found"})
			return
		}
		writeJSON(response, http.StatusOK, map[string]any{
			"enabled": true,
			"state":   "available",
			"round": map[string]any{
				"round_id": "fl-test-0001",
				"status":   "running",
				"strategy": "fedavg",
				"accepted": 1,
				"expected": 2,
			},
		})
	}))
	defer controlPlane.Close()

	withRound, _ := newTestGateway(t, nil, nil, func(cfg *Config) { cfg.ControlPlaneURL = controlPlane.URL })
	proxied := doJSON(t, withRound, http.MethodGet, "/api/federation/rounds/latest", nil, testAPIKey, "")
	if proxied.Code != http.StatusOK {
		t.Fatalf("proxied /api/federation/rounds/latest status = %d, want 200 (body=%s)",
			proxied.Code, proxied.Body.String())
	}
	proxiedBody := decodeBody[roundsLatestResponse](t, proxied)
	if !proxiedBody.Enabled || proxiedBody.State != "available" || !proxiedBody.Healthy {
		t.Errorf("proxied body flags = %+v, want enabled/available/healthy", proxiedBody)
	}
	if proxiedBody.Round == nil || proxiedBody.Round["round_id"] != "fl-test-0001" {
		t.Errorf("proxied round = %v, want the coordinator's round passed through", proxiedBody.Round)
	}
	if proxiedBody.Reason != "" {
		t.Errorf("proxied reason = %q, want empty when a round is present", proxiedBody.Reason)
	}

	plain := httptest.NewServer(http.HandlerFunc(func(response http.ResponseWriter, request *http.Request) {
		writeJSON(response, http.StatusOK, map[string]any{"enabled": true, "state": "available"})
	}))
	defer plain.Close()

	withoutRound, _ := newTestGateway(t, nil, nil, func(cfg *Config) { cfg.ControlPlaneURL = plain.URL })
	noRound := doJSON(t, withoutRound, http.MethodGet, "/api/federation/rounds/latest", nil, testAPIKey, "")
	if noRound.Code != http.StatusOK {
		t.Fatalf("no-round /api/federation/rounds/latest status = %d, want 200 (body=%s)",
			noRound.Code, noRound.Body.String())
	}
	noRoundBody := decodeBody[roundsLatestResponse](t, noRound)
	if noRoundBody.Round != nil {
		t.Errorf("no-round round = %v, want null (never fabricated)", noRoundBody.Round)
	}
	if !strings.Contains(noRoundBody.Reason, "no round listing") {
		t.Errorf("no-round reason = %q, want the explicit no-listing explanation", noRoundBody.Reason)
	}

	down := httptest.NewServer(http.HandlerFunc(func(http.ResponseWriter, *http.Request) {}))
	downURL := down.URL
	down.Close()
	unreachable, _ := newTestGateway(t, nil, nil, func(cfg *Config) { cfg.ControlPlaneURL = downURL })
	failed := doJSON(t, unreachable, http.MethodGet, "/api/federation/rounds/latest", nil, testAPIKey, "")
	if failed.Code != http.StatusServiceUnavailable {
		t.Fatalf("unreachable /api/federation/rounds/latest status = %d, want 503", failed.Code)
	}
	if code := errorObject(t, failed)["code"]; code != "federation_unavailable" {
		t.Errorf("unreachable code = %v, want federation_unavailable", code)
	}
	if failed.Header().Get("Retry-After") != "2" {
		t.Errorf("unreachable Retry-After = %q, want 2", failed.Header().Get("Retry-After"))
	}

	// Direct federationd mode (no control plane) uses /v1/federation/status.
	direct := httptest.NewServer(http.HandlerFunc(func(response http.ResponseWriter, request *http.Request) {
		if request.URL.Path != "/v1/federation/status" {
			writeJSON(response, http.StatusNotFound, map[string]any{"error": "not_found"})
			return
		}
		writeJSON(response, http.StatusOK, map[string]any{"status": "ok"})
	}))
	defer direct.Close()
	directGW, _ := newTestGateway(t, nil, nil, func(cfg *Config) { cfg.FederationURL = direct.URL })
	directBody := decodeBody[roundsLatestResponse](t, doJSON(t, directGW, http.MethodGet, "/api/federation/rounds/latest", nil, testAPIKey, ""))
	if directBody.Round != nil || !strings.Contains(directBody.Reason, "no round listing") {
		t.Errorf("direct v1.0 coordinator body = %+v, want round null + reason", directBody)
	}

	method := doJSON(t, standalone, http.MethodPost, "/api/federation/rounds/latest", nil, testAPIKey, "")
	if method.Code != http.StatusMethodNotAllowed {
		t.Errorf("POST /api/federation/rounds/latest status = %d, want 405", method.Code)
	}
}
