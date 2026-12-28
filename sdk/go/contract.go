package mohawk

import (
	"bytes"
	"crypto/sha256"
	"encoding/binary"
	"encoding/hex"
	"encoding/json"
	"fmt"
	"io"
	"math"
	"os"
	"sort"
	"strings"
	"time"
)

var (
	errUnexpectedField = func(field string) error { return &ContractError{Message: fmt.Sprintf("unexpected field %q", field)} }
	errMissingField    = func(field string) error {
		return &ContractError{Message: fmt.Sprintf("missing required field %q", field)}
	}
)

// checkObject validates the top-level key set of a contract document and
// returns the raw members. Nested strictness is enforced by decodeStrict.
func checkObject(data []byte, allowed, required []string) (map[string]json.RawMessage, error) {
	dec := json.NewDecoder(bytes.NewReader(data))
	dec.UseNumber()
	var obj map[string]json.RawMessage
	if err := dec.Decode(&obj); err != nil {
		return nil, &ContractError{Message: fmt.Sprintf("expected JSON object: %v", err)}
	}
	if obj == nil {
		return nil, &ContractError{Message: "expected JSON object"}
	}
	if allowed != nil {
		allowedSet := make(map[string]struct{}, len(allowed))
		for _, key := range allowed {
			allowedSet[key] = struct{}{}
		}
		for key := range obj {
			if _, ok := allowedSet[key]; !ok {
				return nil, errUnexpectedField(key)
			}
		}
	}
	for _, key := range required {
		if _, ok := obj[key]; !ok {
			return nil, errMissingField(key)
		}
	}
	if err := ensureEOF(dec); err != nil {
		return nil, err
	}
	return obj, nil
}

func ensureEOF(dec *json.Decoder) error {
	var extra interface{}
	if err := dec.Decode(&extra); err != io.EOF {
		if err == nil {
			return &ContractError{Message: "trailing data after JSON value"}
		}
		return &ContractError{Message: fmt.Sprintf("trailing data after JSON value: %v", err)}
	}
	return nil
}

// decodeStrict unmarshals into v and rejects unknown fields recursively.
func decodeStrict(data []byte, v any) error {
	dec := json.NewDecoder(bytes.NewReader(data))
	dec.DisallowUnknownFields()
	if err := dec.Decode(v); err != nil {
		return &ContractError{Message: err.Error()}
	}
	return ensureEOF(dec)
}

func requireSchema(obj map[string]json.RawMessage, want string) error {
	raw, ok := obj["schema"]
	if !ok {
		return errMissingField("schema")
	}
	var got string
	if err := json.Unmarshal(raw, &got); err != nil {
		return &ContractError{Message: "schema: expected string"}
	}
	if got != want {
		return &ContractError{Message: fmt.Sprintf("schema: want %q, got %q", want, got)}
	}
	return nil
}

func parseStringField(obj map[string]json.RawMessage, key, name string) (string, error) {
	raw, ok := obj[key]
	if !ok {
		return "", errMissingField(key)
	}
	var value string
	if err := json.Unmarshal(raw, &value); err != nil {
		return "", &ContractError{Message: fmt.Sprintf("%s.%s: expected string", name, key)}
	}
	if value == "" {
		return "", &ContractError{Message: fmt.Sprintf("%s.%s: must not be empty", name, key)}
	}
	return value, nil
}

func parseOptionalStringField(obj map[string]json.RawMessage, key, name string) (string, error) {
	raw, ok := obj[key]
	if !ok {
		return "", nil
	}
	var value string
	if err := json.Unmarshal(raw, &value); err != nil {
		return "", &ContractError{Message: fmt.Sprintf("%s.%s: expected string", name, key)}
	}
	return value, nil
}

func parseIntField(obj map[string]json.RawMessage, key, name string, minimum int) (int, error) {
	raw, ok := obj[key]
	if !ok {
		return 0, errMissingField(key)
	}
	var value int
	if err := json.Unmarshal(raw, &value); err != nil {
		return 0, &ContractError{Message: fmt.Sprintf("%s.%s: expected integer", name, key)}
	}
	if minimum != 0 && value < minimum {
		return 0, &ContractError{Message: fmt.Sprintf("%s.%s: must be >= %d", name, key, minimum)}
	}
	if minimum == 0 && value < 0 {
		return 0, &ContractError{Message: fmt.Sprintf("%s.%s: must be >= 0", name, key)}
	}
	return value, nil
}

func parseOptionalIntField(obj map[string]json.RawMessage, key, name string, minimum int) (*int, error) {
	raw, ok := obj[key]
	if !ok {
		return nil, nil
	}
	var value int
	if err := json.Unmarshal(raw, &value); err != nil {
		return nil, &ContractError{Message: fmt.Sprintf("%s.%s: expected integer", name, key)}
	}
	if value < minimum {
		return nil, &ContractError{Message: fmt.Sprintf("%s.%s: must be >= %d", name, key, minimum)}
	}
	return &value, nil
}

func parseBoolField(obj map[string]json.RawMessage, key, name string) (bool, error) {
	raw, ok := obj[key]
	if !ok {
		return false, errMissingField(key)
	}
	var value bool
	if err := json.Unmarshal(raw, &value); err != nil {
		return false, &ContractError{Message: fmt.Sprintf("%s.%s: expected boolean", name, key)}
	}
	return value, nil
}

func parseTimestampField(obj map[string]json.RawMessage, key, name string) (string, error) {
	raw, ok := obj[key]
	if !ok {
		return "", errMissingField(key)
	}
	var value string
	if err := json.Unmarshal(raw, &value); err != nil {
		return "", &ContractError{Message: fmt.Sprintf("%s.%s: expected string", name, key)}
	}
	if _, err := time.Parse(time.RFC3339, value); err != nil {
		return "", &ContractError{Message: fmt.Sprintf("%s.%s: invalid RFC3339 timestamp: %v", name, key, err)}
	}
	return value, nil
}

func parseStringListField(obj map[string]json.RawMessage, key, name string, allowed map[string]struct{}) ([]string, error) {
	raw, ok := obj[key]
	if !ok {
		return nil, errMissingField(key)
	}
	var values []string
	if err := json.Unmarshal(raw, &values); err != nil {
		return nil, &ContractError{Message: fmt.Sprintf("%s.%s: expected array of strings", name, key)}
	}
	if len(values) == 0 {
		return nil, &ContractError{Message: fmt.Sprintf("%s.%s: must not be empty", name, key)}
	}
	for _, value := range values {
		if allowed != nil {
			if _, ok := allowed[value]; !ok {
				return nil, &ContractError{Message: fmt.Sprintf("%s.%s: unsupported value %q", name, key, value)}
			}
		}
	}
	return values, nil
}

func parseMessageList(obj map[string]json.RawMessage, key, name string) ([]Message, error) {
	raw, ok := obj[key]
	if !ok {
		return nil, errMissingField(key)
	}
	var messages []Message
	if err := decodeStrict(raw, &messages); err != nil {
		return nil, &ContractError{Message: fmt.Sprintf("%s.%s: %v", name, key, err)}
	}
	if len(messages) == 0 {
		return nil, &ContractError{Message: fmt.Sprintf("%s.%s: must not be empty", name, key)}
	}
	for i, message := range messages {
		switch message.Role {
		case "system", "user", "assistant", "tool":
		default:
			return nil, &ContractError{Message: fmt.Sprintf("%s.%s[%d].role: unsupported value %q", name, key, i, message.Role)}
		}
	}
	return messages, nil
}

func parseParticipants(obj map[string]json.RawMessage, key, name string) ([]Participant, error) {
	raw, ok := obj[key]
	if !ok {
		return nil, errMissingField(key)
	}
	var participants []Participant
	if err := decodeStrict(raw, &participants); err != nil {
		return nil, &ContractError{Message: fmt.Sprintf("%s.%s: %v", name, key, err)}
	}
	if len(participants) == 0 {
		return nil, &ContractError{Message: fmt.Sprintf("%s.%s: must not be empty", name, key)}
	}
	for i, participant := range participants {
		if participant.ClientID == "" {
			return nil, &ContractError{Message: fmt.Sprintf("%s.%s[%d].client_id: must not be empty", name, key, i)}
		}
	}
	return participants, nil
}

func objectFromRaw(raw json.RawMessage) map[string]json.RawMessage {
	var obj map[string]json.RawMessage
	_ = json.Unmarshal(raw, &obj)
	return obj
}

func parseAdapterShape(raw json.RawMessage) (AdapterShape, error) {
	var shape AdapterShape
	if err := decodeStrict(raw, &shape); err != nil {
		return shape, err
	}
	if shape.A != [2]int{4, 16} || shape.B != [2]int{16, 4} {
		return shape, &ContractError{Message: "adapter_shape: want a=[4,16], b=[16,4]"}
	}
	return shape, nil
}

func parseAdapterA(raw json.RawMessage) ([][]float64, error) {
	var rows [][]float64
	if err := decodeStrict(raw, &rows); err != nil {
		return nil, err
	}
	if len(rows) != 4 {
		return nil, &ContractError{Message: "adapter_a: want 4 rows"}
	}
	for i, row := range rows {
		if len(row) != 16 {
			return nil, &ContractError{Message: fmt.Sprintf("adapter_a[%d]: want 16 values", i)}
		}
	}
	return rows, nil
}

func parseVector(raw json.RawMessage) ([]float64, error) {
	var vector []float64
	if err := decodeStrict(raw, &vector); err != nil {
		return nil, err
	}
	if len(vector) != 64 {
		return nil, &ContractError{Message: "vector: want 64 values"}
	}
	return vector, nil
}

func parseSelected(raw json.RawMessage) ([]int, error) {
	var selected []int
	if err := decodeStrict(raw, &selected); err != nil {
		return nil, err
	}
	if len(selected) == 0 {
		return nil, &ContractError{Message: "selected: want at least one index"}
	}
	seen := make(map[int]struct{}, len(selected))
	for _, index := range selected {
		if index < 0 {
			return nil, &ContractError{Message: "selected: indices must be non-negative"}
		}
		if _, dup := seen[index]; dup {
			return nil, &ContractError{Message: "selected: duplicate indices"}
		}
		seen[index] = struct{}{}
	}
	return selected, nil
}

func checkPlacement(plan *PlacementPlan) error {
	covered := make([]bool, plan.TotalLayers)
	for _, shard := range plan.Nodes {
		if shard.LayerStart >= shard.LayerEnd {
			return &ContractError{Message: fmt.Sprintf("shard %s has empty range %d-%d", shard.NodeID, shard.LayerStart, shard.LayerEnd)}
		}
		if shard.LayerEnd > plan.TotalLayers {
			return &ContractError{Message: fmt.Sprintf("shard %s ends past total_layers", shard.NodeID)}
		}
		for layer := shard.LayerStart; layer < shard.LayerEnd; layer++ {
			if covered[layer] {
				return &ContractError{Message: fmt.Sprintf("layer %d is covered more than once", layer)}
			}
			covered[layer] = true
		}
	}
	for layer, seen := range covered {
		if !seen {
			return &ContractError{Message: fmt.Sprintf("coverage gap at layer %d", layer)}
		}
	}
	return nil
}

func checkAdapter(adapter *FederatedAdapter) error {
	if adapter.Dimension != 64 {
		return &ContractError{Message: "dimension: want 64"}
	}
	if len(adapter.Vector) != 64 {
		return &ContractError{Message: "vector: want 64 values"}
	}
	if got := AdapterDigest(adapter.Vector); got != adapter.Digest {
		return &ContractError{Message: fmt.Sprintf("digest: want %q for the supplied vector", got)}
	}
	if len(adapter.AdapterA) != 4 {
		return &ContractError{Message: "adapter_a: want 4 rows"}
	}
	for i, row := range adapter.AdapterA {
		if len(row) != 16 {
			return &ContractError{Message: fmt.Sprintf("adapter_a[%d]: want 16 values", i)}
		}
	}
	if adapter.AdapterShape.B[0]*adapter.AdapterShape.B[1] != len(adapter.Vector) {
		return &ContractError{Message: "adapter_shape.b does not match vector length"}
	}
	if adapter.KeyID == "" {
		if adapter.Signature != "" || adapter.SignaturePayload != "" {
			return &ContractError{Message: "unsigned artifact must not carry signature fields without key_id"}
		}
		return nil
	}
	if len(adapter.KeyID) != 16 {
		return &ContractError{Message: "key_id: want 16 hex characters"}
	}
	if _, err := hex.DecodeString(adapter.KeyID); err != nil {
		return &ContractError{Message: "key_id: must be hexadecimal"}
	}
	if len(adapter.Signature) != 64 {
		return &ContractError{Message: "signature: want 64 hex characters"}
	}
	if _, err := hex.DecodeString(adapter.Signature); err != nil {
		return &ContractError{Message: "signature: must be hexadecimal"}
	}
	if adapter.SignaturePayload == "" {
		return &ContractError{Message: "signed artifact must carry signature_payload"}
	}
	var payload map[string]interface{}
	dec := json.NewDecoder(strings.NewReader(adapter.SignaturePayload))
	dec.UseNumber()
	if err := dec.Decode(&payload); err != nil {
		return &ContractError{Message: "signature_payload: invalid JSON"}
	}
	expected := map[string]interface{}{}
	raw := map[string]interface{}{}
	dec2 := json.NewDecoder(bytes.NewReader(mustJSON(adapter)))
	dec2.UseNumber()
	if err := dec2.Decode(&raw); err != nil {
		return &ContractError{Message: "internal: re-encode artifact"}
	}
	for key, value := range raw {
		switch key {
		case "signature", "key_id", "signature_payload":
			continue
		}
		expected[key] = value
	}
	if !reflectDeepEqual(payload, expected) {
		return &ContractError{Message: "signature_payload: does not match the artifact minus signature fields"}
	}
	return nil
}

func mustJSON(v interface{}) []byte {
	data, err := json.Marshal(v)
	if err != nil {
		panic(err)
	}
	return data
}

func reflectDeepEqual(a, b interface{}) bool {
	av, aok := normalizeJSON(a)
	bv, bok := normalizeJSON(b)
	if !aok || !bok {
		return false
	}
	return jsonDeepEqual(av, bv)
}

func normalizeJSON(v interface{}) (interface{}, bool) {
	switch typed := v.(type) {
	case map[string]interface{}:
		out := make(map[string]interface{}, len(typed))
		for key, value := range typed {
			normalized, ok := normalizeJSON(value)
			if !ok {
				return nil, false
			}
			out[key] = normalized
		}
		return out, true
	case []interface{}:
		out := make([]interface{}, len(typed))
		for i, value := range typed {
			normalized, ok := normalizeJSON(value)
			if !ok {
				return nil, false
			}
			out[i] = normalized
		}
		return out, true
	case json.Number:
		return typed.String(), true
	case string, bool, nil:
		return typed, true
	default:
		return nil, false
	}
}

func jsonDeepEqual(a, b interface{}) bool {
	switch left := a.(type) {
	case map[string]interface{}:
		right, ok := b.(map[string]interface{})
		if !ok || len(left) != len(right) {
			return false
		}
		for key, value := range left {
			other, ok := right[key]
			if !ok || !jsonDeepEqual(value, other) {
				return false
			}
		}
		return true
	case []interface{}:
		right, ok := b.([]interface{})
		if !ok || len(left) != len(right) {
			return false
		}
		for i := range left {
			if !jsonDeepEqual(left[i], right[i]) {
				return false
			}
		}
		return true
	default:
		return fmt.Sprint(a) == fmt.Sprint(b)
	}
}

// AdapterDigest implements the contract digest rule: SHA-256 over the
// little-endian float64 encoding of the 64-value vector.
func AdapterDigest(vector []float64) string {
	sum := sha256.New()
	for _, value := range vector {
		var buf [8]byte
		binary.LittleEndian.PutUint64(buf[:], math.Float64bits(value))
		sum.Write(buf[:])
	}
	return "sha256:" + hex.EncodeToString(sum.Sum(nil))
}

// ParseContract parses one contract document, enforcing schema, required and
// additionalProperties rules, plus placement/adapter semantics.
func ParseContract(data []byte) (interface{}, error) {
	trimmed := bytes.TrimSpace(data)
	if len(trimmed) == 0 {
		return nil, &ContractError{Message: "empty document"}
	}
	var head struct {
		Schema string `json:"schema"`
	}
	if err := json.Unmarshal(trimmed, &head); err != nil {
		return nil, &ContractError{Message: fmt.Sprintf("expected JSON object: %v", err)}
	}
	switch head.Schema {
	case SchemaNodeManifest:
		return parseNodeManifest(trimmed)
	case SchemaPlacementPlan:
		return parsePlacementPlan(trimmed)
	case SchemaInferenceJob:
		return parseInferenceJob(trimmed)
	case SchemaFederatedRound:
		return parseFederatedRound(trimmed)
	case SchemaFederatedAdapter:
		return parseFederatedAdapter(trimmed)
	case SchemaDatapathCap:
		return parseDatapathCapability(trimmed)
	default:
		return nil, &ContractError{Message: fmt.Sprintf("unknown schema %q", head.Schema)}
	}
}

func parseNodeManifest(data []byte) (*NodeManifest, error) {
	obj, err := checkObject(data, []string{"schema", "node_id", "created_at", "capabilities"},
		[]string{"schema", "node_id", "created_at", "capabilities"})
	if err != nil {
		return nil, err
	}
	if err := requireSchema(obj, SchemaNodeManifest); err != nil {
		return nil, err
	}
	if _, err := parseStringField(obj, "node_id", "node_manifest"); err != nil {
		return nil, err
	}
	if _, err := parseTimestampField(obj, "created_at", "node_manifest"); err != nil {
		return nil, err
	}
	var caps Capabilities
	if err := decodeStrict(obj["capabilities"], &caps); err != nil {
		return nil, &ContractError{Message: "capabilities: " + err.Error()}
	}
	if caps.CPUCores < 1 || caps.RAMBytes < 1 || caps.MaxLayers < 1 || caps.MaxModelBytes < 0 {
		return nil, &ContractError{Message: "capabilities: values out of range"}
	}
	for _, transport := range caps.Transports {
		if transport != "ggml-rpc" && transport != "afxd" {
			return nil, &ContractError{Message: "capabilities.transports: unsupported value " + transport}
		}
	}
	for i, accelerator := range caps.Accelerators {
		switch accelerator.Kind {
		case "cpu", "cuda", "rocm", "vulkan", "metal", "npu":
		default:
			return nil, &ContractError{Message: fmt.Sprintf("capabilities.accelerators[%d].kind: unsupported value %q", i, accelerator.Kind)}
		}
		if accelerator.VRAMBytes != nil && *accelerator.VRAMBytes < 0 {
			return nil, &ContractError{Message: fmt.Sprintf("capabilities.accelerators[%d].vram_bytes: must be >= 0", i)}
		}
	}
	var manifest NodeManifest
	if err := decodeStrict(data, &manifest); err != nil {
		return nil, err
	}
	return &manifest, nil
}

func parsePlacementPlan(data []byte) (*PlacementPlan, error) {
	obj, err := checkObject(data, []string{"schema", "plan_id", "created_at", "model_digest", "total_layers", "nodes"},
		[]string{"schema", "plan_id", "created_at", "model_digest", "total_layers", "nodes"})
	if err != nil {
		return nil, err
	}
	if err := requireSchema(obj, SchemaPlacementPlan); err != nil {
		return nil, err
	}
	if _, err := parseStringField(obj, "plan_id", "placement_plan"); err != nil {
		return nil, err
	}
	if _, err := parseTimestampField(obj, "created_at", "placement_plan"); err != nil {
		return nil, err
	}
	if _, err := parseStringField(obj, "model_digest", "placement_plan"); err != nil {
		return nil, err
	}
	rawNodes, ok := obj["nodes"]
	if !ok {
		return nil, errMissingField("nodes")
	}
	var nodes []NodeShard
	if err := decodeStrict(rawNodes, &nodes); err != nil {
		return nil, &ContractError{Message: "nodes: " + err.Error()}
	}
	if len(nodes) == 0 {
		return nil, &ContractError{Message: "nodes: must not be empty"}
	}
	for i, shard := range nodes {
		if shard.Transport != "ggml-rpc" && shard.Transport != "afxd" {
			return nil, &ContractError{Message: fmt.Sprintf("nodes[%d].transport: unsupported value %q", i, shard.Transport)}
		}
		if shard.NodeID == "" {
			return nil, &ContractError{Message: fmt.Sprintf("nodes[%d].node_id: must not be empty", i)}
		}
	}
	plan := &PlacementPlan{}
	if err := decodeStrict(data, plan); err != nil {
		return nil, err
	}
	if err := checkPlacement(plan); err != nil {
		return nil, err
	}
	return plan, nil
}

func parseInferenceJob(data []byte) (*InferenceJob, error) {
	obj, err := checkObject(data,
		[]string{"schema", "job_id", "plan_id", "model_digest", "created_at", "messages", "max_tokens", "stream", "timeout_ms", "priority"},
		[]string{"schema", "job_id", "plan_id", "model_digest", "created_at", "messages", "max_tokens", "stream", "timeout_ms", "priority"})
	if err != nil {
		return nil, err
	}
	if err := requireSchema(obj, SchemaInferenceJob); err != nil {
		return nil, err
	}
	if _, err := parseStringField(obj, "job_id", "inference_job"); err != nil {
		return nil, err
	}
	if _, err := parseStringField(obj, "plan_id", "inference_job"); err != nil {
		return nil, err
	}
	if _, err := parseStringField(obj, "model_digest", "inference_job"); err != nil {
		return nil, err
	}
	if _, err := parseTimestampField(obj, "created_at", "inference_job"); err != nil {
		return nil, err
	}
	messages, err := parseMessageList(obj, "messages", "inference_job")
	if err != nil {
		return nil, err
	}
	maxTokens, err := parseIntField(obj, "max_tokens", "inference_job", 1)
	if err != nil {
		return nil, err
	}
	timeoutMS, err := parseIntField(obj, "timeout_ms", "inference_job", 1)
	if err != nil {
		return nil, err
	}
	var job InferenceJob
	if err := decodeStrict(data, &job); err != nil {
		return nil, err
	}
	job.Messages = messages
	job.MaxTokens = maxTokens
	job.TimeoutMS = timeoutMS
	return &job, nil
}

func parseFederatedRound(data []byte) (*FederatedRound, error) {
	obj, err := checkObject(data, []string{"schema", "round_id", "created_at", "strategy", "status", "participants"},
		[]string{"schema", "round_id", "created_at", "strategy", "status", "participants"})
	if err != nil {
		return nil, err
	}
	if err := requireSchema(obj, SchemaFederatedRound); err != nil {
		return nil, err
	}
	if _, err := parseStringField(obj, "round_id", "federated_round"); err != nil {
		return nil, err
	}
	if _, err := parseTimestampField(obj, "created_at", "federated_round"); err != nil {
		return nil, err
	}
	strategy, err := parseStringField(obj, "strategy", "federated_round")
	if err != nil {
		return nil, err
	}
	if strategy != "fedavg" && strategy != "median" && strategy != "trimmed_mean" && strategy != "multikrum" {
		return nil, &ContractError{Message: "strategy: unsupported value " + strategy}
	}
	status, err := parseStringField(obj, "status", "federated_round")
	if err != nil {
		return nil, err
	}
	switch status {
	case "planned", "running", "aggregated", "verified", "published", "failed":
	default:
		return nil, &ContractError{Message: "status: unsupported value " + status}
	}
	participants, err := parseParticipants(obj, "participants", "federated_round")
	if err != nil {
		return nil, err
	}
	var round FederatedRound
	if err := decodeStrict(data, &round); err != nil {
		return nil, err
	}
	round.Participants = participants
	return &round, nil
}

func parseFederatedAdapter(data []byte) (*FederatedAdapter, error) {
	obj, err := checkObject(data,
		[]string{"schema", "round_id", "strategy", "base_model", "dimension", "adapter_shape",
			"adapter_a", "selected", "vector", "digest", "created_at", "signature_payload", "signature", "key_id"},
		[]string{"schema", "round_id", "strategy", "base_model", "dimension", "adapter_shape",
			"adapter_a", "selected", "vector", "digest", "created_at"})
	if err != nil {
		return nil, err
	}
	if err := requireSchema(obj, SchemaFederatedAdapter); err != nil {
		return nil, err
	}
	if _, err := parseStringField(obj, "round_id", "federated_adapter"); err != nil {
		return nil, err
	}
	strategy, err := parseStringField(obj, "strategy", "federated_adapter")
	if err != nil {
		return nil, err
	}
	if strategy != "fedavg" && strategy != "median" && strategy != "trimmed_mean" && strategy != "multikrum" {
		return nil, &ContractError{Message: "strategy: unsupported value " + strategy}
	}
	if _, err := parseStringField(obj, "base_model", "federated_adapter"); err != nil {
		return nil, err
	}
	dimension, err := parseIntField(obj, "dimension", "federated_adapter", 64)
	if err != nil || dimension != 64 {
		return nil, &ContractError{Message: "dimension: want 64"}
	}
	shape, err := parseAdapterShape(obj["adapter_shape"])
	if err != nil {
		return nil, err
	}
	adapterA, err := parseAdapterA(obj["adapter_a"])
	if err != nil {
		return nil, err
	}
	selected, err := parseSelected(obj["selected"])
	if err != nil {
		return nil, err
	}
	vector, err := parseVector(obj["vector"])
	if err != nil {
		return nil, err
	}
	digest, err := parseStringField(obj, "digest", "federated_adapter")
	if err != nil {
		return nil, err
	}
	if !strings.HasPrefix(digest, "sha256:") || len(digest) != 71 {
		return nil, &ContractError{Message: "digest: want sha256:<64 hex>"}
	}
	if _, err := hex.DecodeString(digest[len("sha256:"):]); err != nil {
		return nil, &ContractError{Message: "digest: must be hexadecimal"}
	}
	if _, err := parseTimestampField(obj, "created_at", "federated_adapter"); err != nil {
		return nil, err
	}
	payload, err := parseOptionalStringField(obj, "signature_payload", "federated_adapter")
	if err != nil {
		return nil, err
	}
	signature, err := parseOptionalStringField(obj, "signature", "federated_adapter")
	if err != nil {
		return nil, err
	}
	keyID, err := parseOptionalStringField(obj, "key_id", "federated_adapter")
	if err != nil {
		return nil, err
	}
	adapter := &FederatedAdapter{
		Schema:           SchemaFederatedAdapter,
		Strategy:         strategy,
		Dimension:        dimension,
		AdapterShape:     shape,
		AdapterA:         adapterA,
		Selected:         selected,
		Vector:           vector,
		Digest:           digest,
		SignaturePayload: payload,
		Signature:        signature,
		KeyID:            keyID,
	}
	if err := decodeStrict(data, adapter); err != nil {
		return nil, err
	}
	if err := checkAdapter(adapter); err != nil {
		return nil, err
	}
	return adapter, nil
}

func parseDatapathCapability(data []byte) (*DatapathCapability, error) {
	obj, err := checkObject(data,
		[]string{"schema", "transport", "version", "unix_socket_default", "max_frame_bytes", "zero_copy"},
		[]string{"schema", "transport", "version", "unix_socket_default", "max_frame_bytes", "zero_copy"})
	if err != nil {
		return nil, err
	}
	if err := requireSchema(obj, SchemaDatapathCap); err != nil {
		return nil, err
	}
	transport, err := parseStringField(obj, "transport", "datapath_capability")
	if err != nil || transport != "afxd" {
		return nil, &ContractError{Message: "transport: want afxd"}
	}
	if _, err := parseStringField(obj, "version", "datapath_capability"); err != nil {
		return nil, err
	}
	if _, err := parseBoolField(obj, "unix_socket_default", "datapath_capability"); err != nil {
		return nil, err
	}
	maxFrame, err := parseIntField(obj, "max_frame_bytes", "datapath_capability", 1)
	if err != nil {
		return nil, err
	}
	if _, err := parseBoolField(obj, "zero_copy", "datapath_capability"); err != nil {
		return nil, err
	}
	var capability DatapathCapability
	if err := decodeStrict(data, &capability); err != nil {
		return nil, err
	}
	_ = maxFrame
	return &capability, nil
}

// ParseContractFile reads and parses one contract document.
func ParseContractFile(path string) (interface{}, error) {
	data, err := os.ReadFile(path)
	if err != nil {
		return nil, err
	}
	return ParseContract(data)
}

// CanonicalJSON returns compact JSON with recursively sorted object keys,
// preserving the original number lexemes.
func CanonicalJSON(data []byte) ([]byte, error) {
	dec := json.NewDecoder(bytes.NewReader(data))
	dec.UseNumber()
	var value interface{}
	if err := dec.Decode(&value); err != nil {
		return nil, err
	}
	var buf bytes.Buffer
	if err := writeCanonical(&buf, value); err != nil {
		return nil, err
	}
	return buf.Bytes(), nil
}

func writeCanonical(buf *bytes.Buffer, value interface{}) error {
	switch typed := value.(type) {
	case nil:
		buf.WriteString("null")
	case bool:
		if typed {
			buf.WriteString("true")
		} else {
			buf.WriteString("false")
		}
	case string:
		encoded, _ := json.Marshal(typed)
		buf.Write(encoded)
	case json.Number:
		buf.WriteString(typed.String())
	case float64:
		encoded, err := json.Marshal(typed)
		if err != nil {
			return err
		}
		buf.Write(encoded)
	case []interface{}:
		buf.WriteByte('[')
		for i, item := range typed {
			if i > 0 {
				buf.WriteByte(',')
			}
			if err := writeCanonical(buf, item); err != nil {
				return err
			}
		}
		buf.WriteByte(']')
	case map[string]interface{}:
		keys := make([]string, 0, len(typed))
		for key := range typed {
			keys = append(keys, key)
		}
		sort.Strings(keys)
		buf.WriteByte('{')
		for i, key := range keys {
			if i > 0 {
				buf.WriteByte(',')
			}
			encoded, _ := json.Marshal(key)
			buf.Write(encoded)
			buf.WriteByte(':')
			if err := writeCanonical(buf, typed[key]); err != nil {
				return err
			}
		}
		buf.WriteByte('}')
	default:
		return fmt.Errorf("canonical: unsupported type %T", value)
	}
	return nil
}
