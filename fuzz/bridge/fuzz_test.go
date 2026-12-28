// Package bridgefuzz contains a native Go fuzz target for the Mohawk Fabric
// bridge contract parser and its critical JSON shape rules.
//
// The target is deliberately total: malformed input must return an error, never
// panic or hang. A successful parse must round-trip through the parser and
// still satisfy the contract's required schema/key rules.
package bridgefuzz

import (
	"bytes"
	"encoding/json"
	"fmt"
	"io"
	"os"
	"path/filepath"
	"strings"
	"testing"
)

const (
	maxInputSize = 256 << 10
	maxDepth     = 64
)

var requiredKeys = map[string][]string{
	"mohawk.node_manifest":          {"schema", "node_id", "created_at", "capabilities"},
	"mohawk.placement_plan":         {"schema", "plan_id", "created_at", "model_digest", "total_layers", "nodes"},
	"mohawk.inference_job":          {"schema", "job_id", "plan_id", "model_digest", "created_at", "messages", "max_tokens", "stream", "timeout_ms", "priority"},
	"mohawk.federated_round":        {"schema", "round_id", "created_at", "strategy", "status", "participants"},
	"mohawk.federated_adapter.beta": {"schema", "round_id", "strategy", "base_model", "dimension", "adapter_shape", "adapter_a", "selected", "vector", "digest"},
	"mohawk.datapath_capability":    {"schema", "transport", "version", "unix_socket_default", "max_frame_bytes", "zero_copy"},
}

// ParseContractDocument parses a bridge contract document and enforces the
// v1.0.0 namespace plus a required-key subset. It returns an error for
// malformed JSON, duplicate keys, excessive depth/size, unknown namespaces, and
// missing/mistyped required fields. It never panics on arbitrary input.
func ParseContractDocument(data []byte) (map[string]any, error) {
	if len(data) > maxInputSize {
		return nil, fmt.Errorf("input too large: %d bytes (limit %d)", len(data), maxInputSize)
	}
	dec := json.NewDecoder(bytes.NewReader(data))
	dec.UseNumber()

	value, err := decodeValue(dec, 0)
	if err != nil {
		return nil, err
	}
	if _, err := dec.Token(); err != io.EOF {
		if err == nil {
			return nil, fmt.Errorf("trailing data after JSON value")
		}
		return nil, fmt.Errorf("trailing data: %w", err)
	}

	obj, ok := value.(map[string]any)
	if !ok {
		return nil, fmt.Errorf("top-level value must be a JSON object, got %T", value)
	}
	schemaRaw, ok := obj["schema"]
	if !ok {
		return nil, fmt.Errorf("missing required key %q", "schema")
	}
	schema, ok := schemaRaw.(string)
	if !ok {
		return nil, fmt.Errorf("schema must be a string, got %T", schemaRaw)
	}
	required, known := requiredKeys[schema]
	if !known {
		return nil, fmt.Errorf("unknown contract namespace %q", schema)
	}
	for _, key := range required {
		if _, ok := obj[key]; !ok {
			return nil, fmt.Errorf("missing required key %q for %s", key, schema)
		}
	}
	if err := checkNumericRules(obj); err != nil {
		return nil, err
	}
	return obj, nil
}

func decodeValue(dec *json.Decoder, depth int) (any, error) {
	if depth > maxDepth {
		return nil, fmt.Errorf("nesting deeper than %d", maxDepth)
	}
	tok, err := dec.Token()
	if err != nil {
		return nil, err
	}
	delim, ok := tok.(json.Delim)
	if !ok {
		return tok, nil
	}
	switch delim {
	case '{':
		obj := make(map[string]any)
		for dec.More() {
			keyTok, err := dec.Token()
			if err != nil {
				return nil, err
			}
			key, ok := keyTok.(string)
			if !ok {
				return nil, fmt.Errorf("object key is not a string: %T", keyTok)
			}
			if _, exists := obj[key]; exists {
				return nil, fmt.Errorf("duplicate key %q", key)
			}
			value, err := decodeValue(dec, depth+1)
			if err != nil {
				return nil, err
			}
			obj[key] = value
		}
		if _, err := dec.Token(); err != nil { // expect closing '}'
			return nil, err
		}
		return obj, nil
	case '[':
		arr := make([]any, 0)
		for dec.More() {
			value, err := decodeValue(dec, depth+1)
			if err != nil {
				return nil, err
			}
			arr = append(arr, value)
		}
		if _, err := dec.Token(); err != nil { // expect closing ']'
			return nil, err
		}
		return arr, nil
	default:
		return nil, fmt.Errorf("unexpected delimiter %q", delim)
	}
}

func checkNumericRules(obj map[string]any) error {
	if v, ok := obj["total_layers"]; ok {
		n, ok := v.(json.Number)
		if !ok {
			return fmt.Errorf("total_layers must be a number, got %T", v)
		}
		f, err := n.Float64()
		if err != nil || f < 0 {
			return fmt.Errorf("total_layers must be a non-negative number")
		}
	}
	if v, ok := obj["dimension"]; ok {
		n, ok := v.(json.Number)
		if !ok {
			return fmt.Errorf("dimension must be a number, got %T", v)
		}
		f, err := n.Float64()
		if err != nil || f < 0 {
			return fmt.Errorf("dimension must be a non-negative number")
		}
	}
	if v, ok := obj["max_frame_bytes"]; ok {
		n, ok := v.(json.Number)
		if !ok {
			return fmt.Errorf("max_frame_bytes must be a number, got %T", v)
		}
		f, err := n.Float64()
		if err != nil || f <= 0 {
			return fmt.Errorf("max_frame_bytes must be a positive number")
		}
	}
	if v, ok := obj["vector"]; ok {
		if _, ok := v.([]any); !ok {
			return fmt.Errorf("vector must be an array, got %T", v)
		}
	}
	return nil
}

func FuzzBridgeContractParse(f *testing.F) {
	entries, err := os.ReadDir("testdata/seeds")
	if err != nil {
		panic(fmt.Sprintf("read seed corpus: %v", err))
	}
	for _, entry := range entries {
		if entry.IsDir() {
			continue
		}
		data, err := os.ReadFile(filepath.Join("testdata/seeds", entry.Name()))
		if err != nil {
			panic(err)
		}
		f.Add(string(data))
	}

	f.Fuzz(func(t *testing.T, data string) {
		raw := []byte(data)
		doc, err := ParseContractDocument(raw)
		if err != nil {
			return // malformed input is expected and tolerated
		}
		reencoded, err := json.Marshal(doc)
		if err != nil {
			t.Fatalf("marshal successful document: %v", err)
		}
		if _, err := ParseContractDocument(reencoded); err != nil {
			t.Fatalf("successful parse did not round-trip: %v (input=%q)", err, truncateForLog(raw))
		}
		if doc["schema"] == nil {
			t.Fatalf("successful document has no schema (input=%q)", truncateForLog(raw))
		}
	})
}

func TestSeedCorpus(t *testing.T) {
	entries, err := os.ReadDir("testdata/seeds")
	if err != nil {
		t.Fatalf("read seed corpus: %v", err)
	}
	if len(entries) == 0 {
		t.Fatal("seed corpus is empty")
	}
	for _, entry := range entries {
		if entry.IsDir() {
			continue
		}
		data, err := os.ReadFile(filepath.Join("testdata/seeds", entry.Name()))
		if err != nil {
			t.Fatalf("read seed %s: %v", entry.Name(), err)
		}
		if _, err := ParseContractDocument(data); err != nil {
			t.Errorf("seed %s was rejected: %v", entry.Name(), err)
		}
	}
}

func TestInvalidInputsAreRejected(t *testing.T) {
	cases := map[string]string{
		"empty":              "",
		"truncated":          `{"schema":"mohawk.node_manifest","node_id":`,
		"unknown_schema":     `{"schema":"mohawk.unknown","node_id":"x"}`,
		"missing_key":        `{"schema":"mohawk.node_manifest","node_id":"x"}`,
		"duplicate_key":      `{"schema":"mohawk.node_manifest","schema":"mohawk.node_manifest","node_id":"x","created_at":"y","capabilities":[]}`,
		"wrong_numeric_type": `{"schema":"mohawk.placement_plan","plan_id":"p","created_at":"c","model_digest":"d","total_layers":"many","nodes":[]}`,
		"trailing_data":      `{"schema":"mohawk.node_manifest","node_id":"x","created_at":"y","capabilities":[]}{}`,
		"deep_nesting":       deepJSON(200),
		"too_large":          strings.Repeat(`"aaaaaaaaaa"`, 40000),
	}
	for name, input := range cases {
		t.Run(name, func(t *testing.T) {
			if _, err := ParseContractDocument([]byte(input)); err == nil {
				t.Fatalf("expected rejection for %s", name)
			}
		})
	}
}

func deepJSON(depth int) string {
	const doc = `{"schema":"mohawk.node_manifest","node_id":"x","created_at":"y","capabilities":[]}`
	return strings.Repeat("[", depth) + doc + strings.Repeat("]", depth)
}

func truncateForLog(data []byte) string {
	const limit = 120
	if len(data) <= limit {
		return string(data)
	}
	return fmt.Sprintf("%s...(+%d bytes)", string(data[:limit]), len(data)-limit)
}
