// Command conformance runs the Go SDK's contract and Gateway smoke checks.
// It prints one JSON object and exits non-zero on failure.
package main

import (
	"bufio"
	"bytes"
	"context"
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"net/http"
	"os"
	"os/exec"
	"path/filepath"
	"sort"
	"strings"

	mohawk "mohawk-fabric/sdk/go"
)

type result struct {
	SDK               string   `json:"sdk"`
	ContractVersion   string   `json:"contract_version"`
	Live              bool     `json:"live"`
	ManifestArtifacts int      `json:"manifest_artifacts"`
	ManifestPass      bool     `json:"manifest_pass"`
	Examples          int      `json:"examples"`
	ExamplesPass      int      `json:"examples_pass"`
	Negatives         int      `json:"negatives"`
	NegativesPass     int      `json:"negatives_pass"`
	IntegrationChecks int      `json:"integration_checks"`
	IntegrationPassed int      `json:"integration_passed"`
	Failures          []string `json:"failures"`
}

var schemaToDef = map[string]string{
	mohawk.SchemaNodeManifest:     "nodeManifest",
	mohawk.SchemaPlacementPlan:    "placementPlan",
	mohawk.SchemaInferenceJob:     "inferenceJob",
	mohawk.SchemaFederatedRound:   "federatedRound",
	mohawk.SchemaFederatedAdapter: "federatedAdapter",
	mohawk.SchemaDatapathCap:      "datapathCapability",
}

var httpClient = &http.Client{Timeout: 10e9}

func readJSON(path string) (map[string]interface{}, error) {
	data, err := os.ReadFile(path)
	if err != nil {
		return nil, err
	}
	dec := json.NewDecoder(bytes.NewReader(data))
	dec.UseNumber()
	var value map[string]interface{}
	if err := dec.Decode(&value); err != nil {
		return nil, err
	}
	return value, nil
}

func asString(value interface{}) string {
	text, _ := value.(string)
	return text
}

func sha256File(path string) (string, error) {
	data, err := os.ReadFile(path)
	if err != nil {
		return "", err
	}
	sum := sha256.Sum256(data)
	return hex.EncodeToString(sum[:]), nil
}

func checkManifest(root string) (bool, []string, int) {
	failures := make([]string, 0)
	manifestPath := filepath.Join(root, "bridge/bridge_contract.manifest.json")
	versionPath := filepath.Join(root, "bridge/bridge_contract.version.json")
	schemaPath := filepath.Join(root, "bridge/bridge_contract.schema.json")
	for _, path := range []string{manifestPath, versionPath, schemaPath} {
		if _, err := os.Stat(path); err != nil {
			return false, []string{fmt.Sprintf("missing %s", path)}, 0
		}
	}
	manifest, err := readJSON(manifestPath)
	if err != nil {
		return false, []string{"manifest: " + err.Error()}, 0
	}
	version, err := readJSON(versionPath)
	if err != nil {
		return false, []string{"version: " + err.Error()}, 0
	}
	schema, err := readJSON(schemaPath)
	if err != nil {
		return false, []string{"schema: " + err.Error()}, 0
	}
	if asString(manifest["contract_version"]) != asString(version["contract_version"]) {
		failures = append(failures, "manifest/version contract_version mismatch")
	}
	if asString(manifest["contract_version"]) != "1.0.0" {
		failures = append(failures, "unexpected contract version "+asString(manifest["contract_version"]))
	}
	artifacts, ok := manifest["artifacts"].(map[string]interface{})
	if !ok {
		failures = append(failures, "manifest.artifacts missing")
		artifacts = map[string]interface{}{}
	}
	rels := make([]string, 0, len(artifacts))
	for rel := range artifacts {
		rels = append(rels, rel)
	}
	sort.Strings(rels)
	for _, rel := range rels {
		meta, ok := artifacts[rel].(map[string]interface{})
		if !ok {
			failures = append(failures, "bad manifest entry "+rel)
			continue
		}
		got, err := sha256File(filepath.Join(root, rel))
		if err != nil {
			failures = append(failures, "missing artifact "+rel)
			continue
		}
		if got != asString(meta["sha256"]) {
			failures = append(failures, "hash mismatch for "+rel)
		}
	}
	exampleSet := map[string]struct{}{}
	for _, rel := range rels {
		if strings.HasPrefix(rel, "bridge/examples/") {
			exampleSet[rel] = struct{}{}
		}
	}
	dirEntries, _ := filepath.Glob(filepath.Join(root, "bridge/examples/*.json"))
	dirSet := map[string]struct{}{}
	for _, entry := range dirEntries {
		dirSet["bridge/examples/"+filepath.Base(entry)] = struct{}{}
	}
	if len(exampleSet) != len(dirSet) {
		failures = append(failures, "manifest examples do not match examples directory")
	}
	namespaces := []string{}
	if versionNamespaces, ok := version["namespaces"].(map[string]interface{}); ok {
		for _, key := range []string{"core", "datapath"} {
			if list, ok := versionNamespaces[key].([]interface{}); ok {
				for _, item := range list {
					namespaces = append(namespaces, asString(item))
				}
			}
		}
	}
	for _, namespace := range namespaces {
		if _, ok := schemaToDef[namespace]; !ok {
			failures = append(failures, "namespace "+namespace+" has no schema definition")
		}
	}
	if asString(schema["title"]) != "Mohawk Fabric Bridge Contract" {
		failures = append(failures, "unexpected schema title")
	}
	return len(failures) == 0, failures, len(artifacts)
}

func checkExamples(root string) ([]string, int, int) {
	failures := make([]string, 0)
	entries, err := filepath.Glob(filepath.Join(root, "bridge/examples/*.json"))
	if err != nil {
		return []string{err.Error()}, 0, 0
	}
	sort.Strings(entries)
	passed := 0
	for _, entry := range entries {
		data, err := os.ReadFile(entry)
		if err != nil {
			failures = append(failures, filepath.Base(entry)+": "+err.Error())
			continue
		}
		parsed, err := mohawk.ParseContract(data)
		if err != nil {
			failures = append(failures, filepath.Base(entry)+": "+err.Error())
			continue
		}
		roundTripped, err := json.Marshal(parsed)
		if err != nil {
			failures = append(failures, filepath.Base(entry)+": marshal: "+err.Error())
			continue
		}
		originalCanonical, err := mohawk.CanonicalJSON(data)
		if err != nil {
			failures = append(failures, filepath.Base(entry)+": canonical: "+err.Error())
			continue
		}
		roundCanonical, err := mohawk.CanonicalJSON(roundTripped)
		if err != nil {
			failures = append(failures, filepath.Base(entry)+": canonical round-trip: "+err.Error())
			continue
		}
		if !bytes.Equal(originalCanonical, roundCanonical) {
			failures = append(failures, filepath.Base(entry)+": canonical round-trip mismatch")
			continue
		}
		passed++
	}
	return failures, len(entries), passed
}

func decodeNumbers(data []byte) interface{} {
	dec := json.NewDecoder(bytes.NewReader(data))
	dec.UseNumber()
	var value interface{}
	if err := dec.Decode(&value); err != nil {
		return nil
	}
	return value
}

func checkNegatives(root string) ([]string, int, int) {
	entries, _ := filepath.Glob(filepath.Join(root, "bridge/examples/*.json"))
	examples := map[string][]byte{}
	for _, entry := range entries {
		data, _ := os.ReadFile(entry)
		examples["bridge/examples/"+filepath.Base(entry)] = data
	}
	type mutation struct {
		name  string
		rel   string
		apply func(map[string]interface{}) map[string]interface{}
	}
	cases := []mutation{
		{"missing_required", "bridge/examples/placement_plan.example.json", func(doc map[string]interface{}) map[string]interface{} {
			delete(doc, "created_at")
			return doc
		}},
		{"unknown_property", "bridge/examples/node_manifest.example.json", func(doc map[string]interface{}) map[string]interface{} {
			doc["unexpected_field"] = 1
			return doc
		}},
		{"bad_enum", "bridge/examples/inference_job.example.json", func(doc map[string]interface{}) map[string]interface{} {
			doc["messages"].([]interface{})[0].(map[string]interface{})["role"] = "planner"
			return doc
		}},
		{"bad_digest", "bridge/examples/federated_adapter.example.json", func(doc map[string]interface{}) map[string]interface{} {
			vector := doc["vector"].([]interface{})
			number, _ := vector[0].(json.Number)
			value, _ := number.Float64()
			vector[0] = json.Number(fmt.Sprintf("%.17g", value+1))
			return doc
		}},
		{"placement_overlap", "bridge/examples/placement_plan.example.json", func(doc map[string]interface{}) map[string]interface{} {
			doc["nodes"].([]interface{})[0].(map[string]interface{})["layer_end"] = doc["total_layers"]
			return doc
		}},
		{"unsigned_with_key_id", "bridge/examples/federated_adapter.example.json", func(doc map[string]interface{}) map[string]interface{} {
			doc["key_id"] = "0000000000000000"
			return doc
		}},
		{"bad_adapter_shape", "bridge/examples/federated_adapter.example.json", func(doc map[string]interface{}) map[string]interface{} {
			doc["adapter_shape"].(map[string]interface{})["b"] = []interface{}{16, 5}
			return doc
		}},
		{"empty_messages", "bridge/examples/inference_job.example.json", func(doc map[string]interface{}) map[string]interface{} {
			doc["messages"] = []interface{}{}
			return doc
		}},
	}
	failures := make([]string, 0)
	passed := 0
	for _, test := range cases {
		mutated, err := json.Marshal(test.apply(decodeNumbers(examples[test.rel]).(map[string]interface{})))
		if err != nil {
			failures = append(failures, "negative "+test.name+": marshal: "+err.Error())
			continue
		}
		_, err = mohawk.ParseContract(mutated)
		if err != nil {
			if _, ok := err.(*mohawk.ContractError); ok {
				passed++
				continue
			}
			failures = append(failures, fmt.Sprintf("negative %s: got %T, want *ContractError", test.name, err))
			continue
		}
		failures = append(failures, "negative "+test.name+": invalid document was accepted")
	}
	return failures, len(cases), passed
}

type mockServer struct {
	cmd *exec.Cmd
	url string
}

func startMock(root string, args ...string) (*mockServer, error) {
	script := filepath.Join(root, "sdk/mockgateway/mock_gateway.py")
	full := append([]string{script, "--port", "0"}, args...)
	cmd := exec.Command("python3", full...)
	stdout, err := cmd.StdoutPipe()
	if err != nil {
		return nil, err
	}
	if err := cmd.Start(); err != nil {
		return nil, err
	}
	scanner := bufio.NewScanner(stdout)
	if scanner.Scan() {
		var payload struct {
			URL string `json:"url"`
		}
		if err := json.Unmarshal(scanner.Bytes(), &payload); err != nil || payload.URL == "" {
			_ = cmd.Process.Kill()
			_ = cmd.Wait()
			return nil, fmt.Errorf("invalid mock output: %s", scanner.Text())
		}
		return &mockServer{cmd: cmd, url: payload.URL}, nil
	}
	_ = cmd.Process.Kill()
	_ = cmd.Wait()
	return nil, fmt.Errorf("mock produced no URL")
}

func (m *mockServer) stop() {
	if m == nil || m.cmd == nil || m.cmd.Process == nil {
		return
	}
	_ = m.cmd.Process.Kill()
	_ = m.cmd.Wait()
}

func getJSON(base, key, path string, out interface{}) error {
	req, err := http.NewRequest(http.MethodGet, base+path, nil)
	if err != nil {
		return err
	}
	if key != "" {
		req.Header.Set("Authorization", "Bearer "+key)
	}
	resp, err := httpClient.Do(req)
	if err != nil {
		return err
	}
	defer resp.Body.Close()
	raw, err := io.ReadAll(resp.Body)
	if err != nil {
		return err
	}
	if resp.StatusCode >= 400 {
		return fmt.Errorf("GET %s: HTTP %d: %s", path, resp.StatusCode, raw)
	}
	return json.Unmarshal(raw, out)
}

func checkIntegration(root string) ([]string, int, int) {
	failures := make([]string, 0)
	checks := 0
	passed := 0
	record := func(ok bool, format string, args ...interface{}) {
		checks++
		if ok {
			passed++
			return
		}
		failures = append(failures, fmt.Sprintf(format, args...))
	}

	auth, err := startMock(root, "--api-key", "test-key")
	if err != nil {
		return []string{"start auth mock: " + err.Error()}, 0, 0
	}
	defer auth.stop()
	plain, err := startMock(root, "--omit-status")
	if err != nil {
		return append(failures, "start plain mock: "+err.Error()), checks, passed
	}
	defer plain.stop()
	failing, err := startMock(root, "--api-key", "test-key", "--fail-first-chats", "1")
	if err != nil {
		return append(failures, "start failing mock: "+err.Error()), checks, passed
	}
	defer failing.stop()

	ctx := context.Background()
	authClient := mohawk.NewClient(auth.url, mohawk.WithAPIKey("test-key"))
	anonymous := mohawk.NewClient(auth.url)

	health, err := anonymous.Health(ctx)
	record(err == nil && asString(health["status"]) == "ok" && asString(health["contract_version"]) == "1.0.0",
		"health: %v %v", health, err)

	version, err := anonymous.Version(ctx)
	record(err == nil && asString(version["contract_version"]) == "1.0.0" && asString(version["name"]) == "Mohawk Fabric",
		"version: %v %v", version, err)

	models, err := authClient.ModelIDs(ctx)
	record(err == nil && containsString(models, "mock-model"), "models: %v %v", models, err)

	reply, err := authClient.ChatCompletion(ctx,
		[]mohawk.ChatMessage{{Role: "user", Content: "conformance"}},
		mohawk.ChatOptions{Model: "mock-model", MaxTokens: 64})
	record(err == nil && strings.HasPrefix(reply.Text(), "Mock reply:") &&
		reply.Usage.TotalTokens == reply.Usage.PromptTokens+reply.Usage.CompletionTokens,
		"chat: %q %v", reply.Text(), err)

	stream, err := authClient.ChatStream(ctx,
		[]mohawk.ChatMessage{{Role: "user", Content: "stream parity"}},
		mohawk.ChatOptions{Model: "mock-model", MaxTokens: 64})
	if err == nil {
		var chunks []mohawk.StreamChunk
		for {
			chunk, ok, err := stream.Next()
			if err != nil || !ok {
				break
			}
			chunks = append(chunks, chunk)
		}
		_ = stream.Close()
		full, err := authClient.ChatCompletion(ctx,
			[]mohawk.ChatMessage{{Role: "user", Content: "stream parity"}},
			mohawk.ChatOptions{Model: "mock-model", MaxTokens: 64})
		record(err == nil && mohawk.Text(chunks) == full.Text(), "stream parity: %q != %q", mohawk.Text(chunks), full.Text())
	} else {
		record(false, "stream open: %v", err)
	}

	_, err = anonymous.ChatCompletion(ctx,
		[]mohawk.ChatMessage{{Role: "user", Content: "nope"}},
		mohawk.ChatOptions{MaxTokens: 8})
	var apiErr *mohawk.APIError
	record(err != nil && errors.As(err, &apiErr) && apiErr.Status == 401 && apiErr.Code == "invalid_api_key",
		"auth: got %v", err)

	_, err = mohawk.NewClient(failing.url, mohawk.WithAPIKey("test-key")).ChatCompletion(ctx,
		[]mohawk.ChatMessage{{Role: "user", Content: "fail"}},
		mohawk.ChatOptions{MaxTokens: 8})
	record(err != nil && errors.As(err, &apiErr) && apiErr.Status == 503, "503: got %v", err)
	var stats struct {
		ChatAttempts int `json:"chat_attempts"`
	}
	record(getJSON(failing.url, "", "/__mock/stats", &stats) == nil && stats.ChatAttempts == 1,
		"503 no retry: stats=%+v", stats)
	if _, err := mohawk.NewClient(failing.url, mohawk.WithAPIKey("test-key")).ChatCompletion(ctx,
		[]mohawk.ChatMessage{{Role: "user", Content: "retry later"}},
		mohawk.ChatOptions{MaxTokens: 8}); err != nil {
		record(false, "503 recovery: %v", err)
	} else {
		record(true, "")
	}

	plainClient := mohawk.NewClient(plain.url)
	_, err = plainClient.Nodes(ctx)
	record(err != nil && errors.Is(err, mohawk.ErrNotExposed), "optional nodes 404: %v", err)
	_, err = plainClient.FederationStatus(ctx)
	record(err != nil && errors.Is(err, mohawk.ErrNotExposed), "optional federation 404: %v", err)
	_, err = plainClient.PluginStatus(ctx)
	record(err != nil && errors.Is(err, mohawk.ErrNotExposed), "optional plugin 404: %v", err)

	nodes, err := authClient.Nodes(ctx)
	record(err == nil && len(nodes) == 1 && nodes[0].NodeID == "mock-node-01", "nodes present: %v %v", nodes, err)
	_, err = authClient.FederationStatus(ctx)
	record(err == nil, "federation present: %v", err)
	_, err = authClient.PluginStatus(ctx)
	record(err == nil, "plugin present: %v", err)

	return failures, checks, passed
}

// checkIntegrationLive runs the core integration checks against a live
// Gateway (mock or real): health, version, models, chat, stream parity, and
// anonymous 401. Mock-only fault injection (503/no-retry, optional 404s) is
// covered by checkIntegration against the mock.
func checkIntegrationLive(baseURL, apiKey, model string) ([]string, int, int) {
	failures := make([]string, 0)
	checks := 0
	passed := 0
	rec := func(ok bool, format string, args ...interface{}) {
		checks++
		if ok {
			passed++
			return
		}
		failures = append(failures, fmt.Sprintf(format, args...))
	}

	ctx := context.Background()
	authClient := mohawk.NewClient(baseURL, mohawk.WithAPIKey(apiKey))
	anonymous := mohawk.NewClient(baseURL)

	health, err := anonymous.Health(ctx)
	healthOK := err == nil && asString(health["status"]) == "ok" &&
		(asString(health["contract_version"]) == "1.0.0" || asString(health["version"]) == "1.0.0")
	rec(healthOK, "health: %v %v", health, err)

	version, err := anonymous.Version(ctx)
	versionOK := err == nil &&
		(asString(version["contract_version"]) == "1.0.0" || asString(version["version"]) == "1.0.0") &&
		strings.Contains(asString(version["name"]), "Mohawk Fabric")
	rec(versionOK, "version: %v %v", version, err)

	models, err := authClient.ModelIDs(ctx)
	rec(err == nil && containsString(models, model), "models: %v %v", models, err)

	reply, err := authClient.ChatCompletion(ctx,
		[]mohawk.ChatMessage{{Role: "user", Content: "conformance"}},
		mohawk.ChatOptions{Model: model, MaxTokens: 64})
	chatOK := err == nil && strings.TrimSpace(reply.Text()) != "" &&
		reply.Usage.TotalTokens == reply.Usage.PromptTokens+reply.Usage.CompletionTokens
	rec(chatOK, "chat: %q %v", reply.Text(), err)

	stream, err := authClient.ChatStream(ctx,
		[]mohawk.ChatMessage{{Role: "user", Content: "stream parity"}},
		mohawk.ChatOptions{Model: model, MaxTokens: 64})
	if err == nil {
		var chunks []mohawk.StreamChunk
		for {
			chunk, ok, err := stream.Next()
			if err != nil || !ok {
				break
			}
			chunks = append(chunks, chunk)
		}
		_ = stream.Close()
		full, err := authClient.ChatCompletion(ctx,
			[]mohawk.ChatMessage{{Role: "user", Content: "stream parity"}},
			mohawk.ChatOptions{Model: model, MaxTokens: 64})
		rec(err == nil && mohawk.Text(chunks) == full.Text(), "stream parity: %q != %q", mohawk.Text(chunks), full.Text())
	} else {
		rec(false, "stream open: %v", err)
	}

	_, err = anonymous.ChatCompletion(ctx,
		[]mohawk.ChatMessage{{Role: "user", Content: "nope"}},
		mohawk.ChatOptions{MaxTokens: 8})
	var apiErr *mohawk.APIError
	rec(err != nil && errors.As(err, &apiErr) && apiErr.Status == 401, "auth: got %v", err)

	return failures, checks, passed
}

func containsString(values []string, wanted string) bool {
	for _, value := range values {
		if value == wanted {
			return true
		}
	}
	return false
}

func main() {
	root := "."
	var gatewayURL, apiKey string
	model := "mock-model"
	args := os.Args[1:]
	for i := 0; i < len(args); i++ {
		switch args[i] {
		case "--root":
			if i+1 < len(args) {
				root = args[i+1]
				i++
			}
		case "--gateway-url":
			if i+1 < len(args) {
				gatewayURL = args[i+1]
				i++
			}
		case "--api-key":
			if i+1 < len(args) {
				apiKey = args[i+1]
				i++
			}
		case "--model":
			if i+1 < len(args) {
				model = args[i+1]
				i++
			}
		}
	}
	failures := make([]string, 0)
	manifestOK, manifestFailures, artifactCount := checkManifest(root)
	failures = append(failures, manifestFailures...)
	exampleFailures, exampleTotal, examplePassed := checkExamples(root)
	failures = append(failures, exampleFailures...)
	negativeFailures, negativeTotal, negativePassed := checkNegatives(root)
	failures = append(failures, negativeFailures...)
	var integrationFailures []string
	var checks, passed int
	if gatewayURL != "" {
		integrationFailures, checks, passed = checkIntegrationLive(gatewayURL, apiKey, model)
	} else {
		integrationFailures, checks, passed = checkIntegration(root)
	}
	failures = append(failures, integrationFailures...)

	out := result{
		SDK:               "go",
		ContractVersion:   "1.0.0",
		Live:              gatewayURL != "",
		ManifestArtifacts: artifactCount,
		ManifestPass:      manifestOK && len(manifestFailures) == 0,
		Examples:          exampleTotal,
		ExamplesPass:      examplePassed,
		Negatives:         negativeTotal,
		NegativesPass:     negativePassed,
		IntegrationChecks: checks,
		IntegrationPassed: passed,
		Failures:          failures,
	}
	encoded, _ := json.Marshal(out)
	fmt.Println(string(encoded))
	if len(failures) > 0 {
		os.Exit(1)
	}
}
