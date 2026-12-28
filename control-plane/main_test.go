package main

import (
	"encoding/json"
	"fmt"
	"io"
	"log"
	"net/http"
	"net/http/httptest"
	"strings"
	"testing"
)

const testNodeManifest = `{
  "schema": "mohawk.node_manifest",
  "node_id": "node-01",
  "created_at": "2026-12-28T00:00:00Z",
  "capabilities": {
    "os": "linux",
    "arch": "amd64",
    "cpu_cores": 8,
    "ram_bytes": 17179869184,
    "transports": ["ggml-rpc"],
    "max_model_bytes": 20000000000,
    "max_layers": 40
  }
}`

func newTestServer(t *testing.T, federationdAddr string) *server {
	t.Helper()
	cfg := serverConfig{
		addr:            "127.0.0.1:0",
		federationdAddr: federationdAddr,
		pluginTransport: "ggml-rpc",
		logger:          log.New(io.Discard, "", 0),
		metrics:         newControlMetrics(),
	}
	server, err := newServer(cfg)
	if err != nil {
		t.Fatalf("newServer: %v", err)
	}
	return server
}

func doControlRequest(t *testing.T, handler http.Handler, method, path string, body any) *httptest.ResponseRecorder {
	t.Helper()
	var reader io.Reader
	if body != nil {
		encoded, err := json.Marshal(body)
		if err != nil {
			t.Fatalf("marshal: %v", err)
		}
		reader = strings.NewReader(string(encoded))
	}
	request := httptest.NewRequest(method, path, reader)
	if body != nil {
		request.Header.Set("Content-Type", "application/json")
	}
	recorder := httptest.NewRecorder()
	handler.ServeHTTP(recorder, request)
	return recorder
}

func decodeControl[T any](t *testing.T, recorder *httptest.ResponseRecorder) T {
	t.Helper()
	var value T
	if err := json.Unmarshal(recorder.Body.Bytes(), &value); err != nil {
		t.Fatalf("decode %s: %v (body=%s)", recorder.Body.String(), err, recorder.Body.String())
	}
	return value
}

func TestHealthAndVersion(t *testing.T) {
	server := newTestServer(t, "")
	recorder := doControlRequest(t, server, http.MethodGet, "/health", nil)
	if recorder.Code != http.StatusOK {
		t.Fatalf("health status = %d, want 200", recorder.Code)
	}
	health := decodeControl[map[string]any](t, recorder)
	if health["status"] != "ok" {
		t.Errorf("health status = %v, want ok", health["status"])
	}

	version := decodeControl[map[string]any](t, doControlRequest(t, server, http.MethodGet, "/version", nil))
	if version["version"] != controlPlaneVersion || version["contract_version"] != contractVersion {
		t.Errorf("version = %v, want %s/%s", version, controlPlaneVersion, contractVersion)
	}
	if version["plugin"] != "disabled" || version["federation"] != "disabled" {
		t.Errorf("version plugin/federation = %v/%v, want disabled/disabled", version["plugin"], version["federation"])
	}
}

func TestPluginDisabledByDefaultAndConfigurable(t *testing.T) {
	server := newTestServer(t, "")
	body := decodeControl[map[string]any](t, doControlRequest(t, server, http.MethodGet, "/api/plugin/status", nil))
	if body["configured"] != false || body["required"] != false || body["transport"] != "ggml-rpc" {
		t.Errorf("default plugin status = %v, want disabled/optional/ggml-rpc", body)
	}
	if body["note"] == "" {
		t.Error("plugin note is empty")
	}

	server.cfg.pluginEnabled = true
	body = decodeControl[map[string]any](t, doControlRequest(t, server, http.MethodGet, "/api/plugin/status", nil))
	if body["configured"] != true {
		t.Errorf("plugin configured = %v, want true", body["configured"])
	}
	if body["required"] != false {
		t.Errorf("plugin required = %v, want false (the plugin is optional)", body["required"])
	}
}

func TestNodeRegistrationValidation(t *testing.T) {
	server := newTestServer(t, "")
	handler := server

	valid := doControlRequest(t, handler, http.MethodPost, "/api/nodes", json.RawMessage(testNodeManifest))
	if valid.Code != http.StatusCreated {
		t.Fatalf("valid manifest status = %d, want 201 (body=%s)", valid.Code, valid.Body.String())
	}
	created := decodeControl[map[string]any](t, valid)
	if created["node_id"] != "node-01" || created["state"] != "healthy" {
		t.Errorf("created node = %v, want node-01 healthy", created)
	}

	duplicate := doControlRequest(t, handler, http.MethodPost, "/api/nodes", json.RawMessage(testNodeManifest))
	if duplicate.Code != http.StatusConflict {
		t.Errorf("duplicate status = %d, want 409", duplicate.Code)
	}

	cases := map[string]string{
		"wrong schema":    `{"schema":"mohawk.node_manifest_x","node_id":"x","created_at":"2026-12-28T00:00:00Z","capabilities":{}}`,
		"missing node":    `{"schema":"mohawk.node_manifest","created_at":"2026-12-28T00:00:00Z","capabilities":{}}`,
		"missing caps":    `{"schema":"mohawk.node_manifest","node_id":"x","created_at":"2026-12-28T00:00:00Z"}`,
		"bad transport":   `{"schema":"mohawk.node_manifest","node_id":"x","created_at":"2026-12-28T00:00:00Z","capabilities":{"os":"linux","arch":"amd64","cpu_cores":2,"ram_bytes":100,"transports":["nope"],"max_model_bytes":1,"max_layers":2}}`,
		"no layers":       `{"schema":"mohawk.node_manifest","node_id":"x","created_at":"2026-12-28T00:00:00Z","capabilities":{"os":"linux","arch":"amd64","cpu_cores":2,"ram_bytes":100,"transports":["ggml-rpc"],"max_model_bytes":1,"max_layers":0}}`,
		"bad timestamp":   `{"schema":"mohawk.node_manifest","node_id":"x","created_at":"yesterday","capabilities":{"os":"linux","arch":"amd64","cpu_cores":2,"ram_bytes":100,"transports":["ggml-rpc"],"max_model_bytes":1,"max_layers":2}}`,
		"unknown field":   `{"schema":"mohawk.node_manifest","node_id":"x","created_at":"2026-12-28T00:00:00Z","url":"http://example.invalid","capabilities":{"os":"linux","arch":"amd64","cpu_cores":2,"ram_bytes":100,"transports":["ggml-rpc"],"max_model_bytes":1,"max_layers":2}}`,
		"bad accelerator": `{"schema":"mohawk.node_manifest","node_id":"x","created_at":"2026-12-28T00:00:00Z","capabilities":{"os":"linux","arch":"amd64","cpu_cores":2,"ram_bytes":100,"transports":["ggml-rpc"],"max_model_bytes":1,"max_layers":2,"accelerators":[{"kind":"greenece"}]}}`,
	}
	for name, body := range cases {
		recorder := doControlRequest(t, handler, http.MethodPost, "/api/nodes", json.RawMessage(body))
		if recorder.Code != http.StatusBadRequest {
			t.Errorf("%s: status = %d, want 400 (body=%s)", name, recorder.Code, recorder.Body.String())
		}
	}
}

func TestNodeLifecycleAndHealthToggle(t *testing.T) {
	server := newTestServer(t, "")
	handler := server

	if recorder := doControlRequest(t, handler, http.MethodPost, "/api/nodes", json.RawMessage(testNodeManifest)); recorder.Code != http.StatusCreated {
		t.Fatalf("register status = %d, want 201", recorder.Code)
	}
	listed := decodeControl[map[string]any](t, doControlRequest(t, handler, http.MethodGet, "/api/nodes", nil))
	if listed["count"] != float64(1) {
		t.Errorf("count = %v, want 1", listed["count"])
	}
	one := decodeControl[map[string]any](t, doControlRequest(t, handler, http.MethodGet, "/api/nodes/node-01", nil))
	if one["node_id"] != "node-01" {
		t.Errorf("get node = %v, want node-01", one["node_id"])
	}

	toggled := doControlRequest(t, handler, http.MethodPost, "/api/nodes/node-01/health", map[string]any{"state": "unhealthy", "reason": "drill"})
	if toggled.Code != http.StatusOK {
		t.Fatalf("health toggle status = %d, want 200 (body=%s)", toggled.Code, toggled.Body.String())
	}
	if got := decodeControl[map[string]any](t, toggled)["state"]; got != "unhealthy" {
		t.Errorf("state after toggle = %v, want unhealthy", got)
	}
	// An unhealthy node is excluded from placement.
	plan := doControlRequest(t, handler, http.MethodPost, "/api/placement/plan", map[string]any{
		"model_digest": "sha256:model", "total_layers": 8, "weight_bytes": 1000, "mode": "replicas",
	})
	if plan.Code != http.StatusUnprocessableEntity {
		t.Fatalf("placement with only an unhealthy node: status = %d, want 422 (body=%s)", plan.Code, plan.Body.String())
	}

	recovered := doControlRequest(t, handler, http.MethodPost, "/api/nodes/node-01/health", map[string]any{"state": "healthy"})
	if recovered.Code != http.StatusOK {
		t.Fatalf("recover status = %d, want 200", recovered.Code)
	}
	plan = doControlRequest(t, handler, http.MethodPost, "/api/placement/plan", map[string]any{
		"model_digest": "sha256:model", "total_layers": 8, "weight_bytes": 1000, "mode": "replicas",
	})
	if plan.Code != http.StatusOK {
		t.Fatalf("placement after recovery: status = %d, want 200 (body=%s)", plan.Code, plan.Body.String())
	}

	if recorder := doControlRequest(t, handler, http.MethodDelete, "/api/nodes/node-01", nil); recorder.Code != http.StatusNoContent {
		t.Errorf("delete status = %d, want 204", recorder.Code)
	}
	if recorder := doControlRequest(t, handler, http.MethodGet, "/api/nodes/node-01", nil); recorder.Code != http.StatusNotFound {
		t.Errorf("get after delete status = %d, want 404", recorder.Code)
	}
}

func TestPlacementValidateParityWithRust(t *testing.T) {
	server := newTestServer(t, "")
	handler := server
	validate := func(plan map[string]any) *httptest.ResponseRecorder {
		return doControlRequest(t, handler, http.MethodPost, "/api/placement/validate", plan)
	}
	valid := map[string]any{
		"schema": "mohawk.placement_plan", "plan_id": "sha256:x", "created_at": "2026-12-28T00:00:00Z",
		"model_digest": "sha256:m", "total_layers": 4,
		"nodes": []any{
			map[string]any{"node_id": "a", "layer_start": 0, "layer_end": 2, "weight_bytes": 1, "transport": "ggml-rpc"},
			map[string]any{"node_id": "b", "layer_start": 2, "layer_end": 4, "weight_bytes": 1, "transport": "ggml-rpc"},
		},
	}
	if recorder := validate(valid); recorder.Code != http.StatusOK {
		t.Fatalf("valid plan status = %d, want 200 (body=%s)", recorder.Code, recorder.Body.String())
	}
	overlap := map[string]any{
		"schema": "mohawk.placement_plan", "plan_id": "sha256:x", "created_at": "2026-12-28T00:00:00Z",
		"model_digest": "sha256:m", "total_layers": 4,
		"nodes": []any{
			map[string]any{"node_id": "a", "layer_start": 0, "layer_end": 3, "weight_bytes": 1, "transport": "ggml-rpc"},
			map[string]any{"node_id": "b", "layer_start": 2, "layer_end": 4, "weight_bytes": 1, "transport": "ggml-rpc"},
		},
	}
	recorder := validate(overlap)
	if recorder.Code != http.StatusUnprocessableEntity {
		t.Fatalf("overlap status = %d, want 422", recorder.Code)
	}
	if errors := decodeControl[map[string]any](t, recorder)["errors"]; !strings.Contains(fmt.Sprint(errors), "layer 2 is covered more than once") {
		t.Errorf("overlap errors = %v, want the Rust parity message", errors)
	}
	gap := map[string]any{
		"schema": "mohawk.placement_plan", "plan_id": "sha256:x", "created_at": "2026-12-28T00:00:00Z",
		"model_digest": "sha256:m", "total_layers": 4,
		"nodes": []any{
			map[string]any{"node_id": "a", "layer_start": 0, "layer_end": 2, "weight_bytes": 1, "transport": "ggml-rpc"},
			map[string]any{"node_id": "b", "layer_start": 3, "layer_end": 4, "weight_bytes": 1, "transport": "ggml-rpc"},
		},
	}
	recorder = validate(gap)
	if recorder.Code != http.StatusUnprocessableEntity {
		t.Fatalf("gap status = %d, want 422", recorder.Code)
	}
	if errors := decodeControl[map[string]any](t, recorder)["errors"]; !strings.Contains(fmt.Sprint(errors), "coverage gap at layer 2") {
		t.Errorf("gap errors = %v, want the Rust parity message", errors)
	}
	reversed := map[string]any{
		"schema": "mohawk.placement_plan", "plan_id": "sha256:x", "created_at": "2026-12-28T00:00:00Z",
		"model_digest": "sha256:m", "total_layers": 4,
		"nodes": []any{
			map[string]any{"node_id": "a", "layer_start": 2, "layer_end": 2, "weight_bytes": 1, "transport": "ggml-rpc"},
		},
	}
	recorder = validate(reversed)
	if recorder.Code != http.StatusUnprocessableEntity {
		t.Fatalf("reversed status = %d, want 422", recorder.Code)
	}
	if errors := decodeControl[map[string]any](t, recorder)["errors"]; !strings.Contains(fmt.Sprint(errors), "empty or reversed layer range") {
		t.Errorf("reversed errors = %v, want the Rust parity message", errors)
	}
	empty := map[string]any{
		"schema": "mohawk.placement_plan", "plan_id": "sha256:x", "created_at": "2026-12-28T00:00:00Z",
		"model_digest": "sha256:m", "total_layers": 0, "nodes": []any{},
	}
	recorder = validate(empty)
	if recorder.Code != http.StatusUnprocessableEntity {
		t.Fatalf("empty total_layers status = %d, want 422", recorder.Code)
	}
	if errors := decodeControl[map[string]any](t, recorder)["errors"]; !strings.Contains(fmt.Sprint(errors), "total_layers must be greater than zero") {
		t.Errorf("empty total_layers errors = %v, want the Rust parity message", errors)
	}
}

func TestPlacementPlanDeterministic(t *testing.T) {
	server := newTestServer(t, "")
	handler := server
	for _, manifest := range []string{testNodeManifest, strings.Replace(testNodeManifest, "node-01", "node-02", 1)} {
		if recorder := doControlRequest(t, handler, http.MethodPost, "/api/nodes", json.RawMessage(manifest)); recorder.Code != http.StatusCreated {
			t.Fatalf("register status = %d, want 201", recorder.Code)
		}
	}
	plan := func() map[string]any {
		recorder := doControlRequest(t, handler, http.MethodPost, "/api/placement/plan", map[string]any{
			"model_digest": "sha256:model", "total_layers": 8, "weight_bytes": 1000, "mode": "sharded",
		})
		if recorder.Code != http.StatusOK {
			t.Fatalf("placement status = %d, want 200 (body=%s)", recorder.Code, recorder.Body.String())
		}
		return decodeControl[map[string]any](t, recorder)["plan"].(map[string]any)
	}
	first, second := plan(), plan()
	if first["plan_id"] != second["plan_id"] {
		t.Errorf("plan_id = %v then %v, want deterministic", first["plan_id"], second["plan_id"])
	}
	if !strings.EqualFold(fmt.Sprint(first["nodes"]), fmt.Sprint(second["nodes"])) {
		t.Errorf("nodes differ between identical calls: %v vs %v", first["nodes"], second["nodes"])
	}
	nodes := first["nodes"].([]any)
	if len(nodes) != 2 {
		t.Fatalf("shards = %d, want 2", len(nodes))
	}
	firstShard := nodes[0].(map[string]any)
	secondShard := nodes[1].(map[string]any)
	if firstShard["layer_start"].(float64) != 0 || secondShard["layer_end"].(float64) != 8 {
		t.Errorf("shard ranges = %v/%v, want [0,4) and [4,8)", firstShard["layer_start"], secondShard["layer_end"])
	}
}

func TestFederationDisabledAndProxied(t *testing.T) {
	server := newTestServer(t, "")
	disabled := decodeControl[map[string]any](t, doControlRequest(t, server, http.MethodGet, "/api/federation/status", nil))
	if disabled["enabled"] != false || disabled["state"] != "disabled" {
		t.Errorf("disabled federation status = %v, want disabled", disabled)
	}
	metrics := decodeControl[map[string]any](t, doControlRequest(t, server, http.MethodGet, "/api/federation/metrics", nil))
	if metrics["enabled"] != false {
		t.Errorf("disabled federation metrics enabled = %v, want false", metrics["enabled"])
	}

	federation := httptest.NewServer(http.HandlerFunc(func(response http.ResponseWriter, request *http.Request) {
		if got := request.Header.Get("Authorization"); got != "Bearer test-token" {
			writeJSON(response, http.StatusUnauthorized, map[string]string{"error": "unauthorized"})
			return
		}
		switch request.URL.Path {
		case "/v1/federation/status":
			writeJSON(response, http.StatusOK, map[string]string{"status": "ok"})
		case "/v1/federation/metrics":
			writeJSON(response, http.StatusOK, map[string]int{"requests": 3, "rounds_started": 1})
		default:
			writeJSON(response, http.StatusNotFound, map[string]string{"error": "not_found"})
		}
	}))
	defer federation.Close()

	proxied := newTestServer(t, federation.URL)
	proxied.federation.token = "test-token" // newServer captures the token at construction
	status := doControlRequest(t, proxied, http.MethodGet, "/api/federation/status", nil)
	if status.Code != http.StatusOK {
		t.Fatalf("proxied federation status = %d, want 200 (body=%s)", status.Code, status.Body.String())
	}
	body := decodeControl[map[string]any](t, status)
	if body["enabled"] != true || body["state"] != "available" || body["healthy"] != true {
		t.Errorf("proxied status = %v, want enabled/available/healthy", body)
	}
	if coordinator, ok := body["coordinator_status"].(map[string]any); !ok || coordinator["status"] != "ok" {
		t.Errorf("coordinator_status = %v, want the federationd body", body["coordinator_status"])
	}

	metricsResponse := doControlRequest(t, proxied, http.MethodGet, "/api/federation/metrics", nil)
	if metricsResponse.Code != http.StatusOK {
		t.Fatalf("proxied metrics = %d, want 200", metricsResponse.Code)
	}
	metricsBody := decodeControl[map[string]any](t, metricsResponse)
	if metricsBody["enabled"] != true {
		t.Errorf("proxied metrics enabled = %v, want true", metricsBody["enabled"])
	}

	down := httptest.NewServer(http.HandlerFunc(func(http.ResponseWriter, *http.Request) {}))
	downURL := down.URL
	down.Close()
	unreachable := newTestServer(t, downURL)
	unreachable.cfg.authToken = "test-token"
	federationResponse := doControlRequest(t, unreachable, http.MethodGet, "/api/federation/status", nil)
	if federationResponse.Code != http.StatusServiceUnavailable {
		t.Fatalf("unreachable federation status = %d, want 503", federationResponse.Code)
	}
	if body := decodeControl[map[string]any](t, federationResponse); body["error"] != "federation_unavailable" {
		t.Errorf("unreachable error = %v, want federation_unavailable", body["error"])
	}
	if federationResponse.Header().Get("Retry-After") != "2" {
		t.Errorf("Retry-After = %q, want 2", federationResponse.Header().Get("Retry-After"))
	}
}

func TestMetrics(t *testing.T) {
	server := newTestServer(t, "")
	doControlRequest(t, server, http.MethodGet, "/health", nil)
	body := doControlRequest(t, server, http.MethodGet, "/metrics", nil).Body.String()
	for _, want := range []string{
		"mohawk_control_plane_http_requests_total",
		"mohawk_control_plane_nodes",
		"mohawk_control_plane_placement_plans_total",
		"mohawk_control_plane_federation_up",
	} {
		if !strings.Contains(body, want) {
			t.Errorf("metrics missing %q\n%s", want, body)
		}
	}
}

func TestMethodNotAllowed(t *testing.T) {
	server := newTestServer(t, "")
	recorder := doControlRequest(t, server, http.MethodPost, "/health", nil)
	if recorder.Code != http.StatusMethodNotAllowed {
		t.Fatalf("status = %d, want 405", recorder.Code)
	}
	if recorder.Header().Get("Allow") != http.MethodGet {
		t.Errorf("Allow = %q, want GET", recorder.Header().Get("Allow"))
	}
}
