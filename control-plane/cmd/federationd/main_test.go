package main

import (
	"bytes"
	"context"
	"crypto/ecdsa"
	"crypto/elliptic"
	"crypto/hmac"
	"crypto/rand"
	"crypto/sha256"
	"crypto/tls"
	"crypto/x509"
	"crypto/x509/pkix"
	"encoding/base64"
	"encoding/binary"
	"encoding/hex"
	"encoding/json"
	"encoding/pem"
	"fmt"
	"io"
	"log"
	"math"
	"math/big"
	"net"
	"net/http"
	"net/http/httptest"
	"os"
	"path/filepath"
	"reflect"
	"strings"
	"sync"
	"testing"
	"time"

	"mohawk-fabric/control-plane/internal/federation"
)

// referenceDigest recomputes the contract digest independently (sha256 over
// little-endian float64 bytes) so the HTTP assertions do not trust the
// coordinator's own Digest implementation.
func referenceDigest(vector []float64) string {
	sum := sha256.New()
	for _, value := range vector {
		var buf [8]byte
		binary.LittleEndian.PutUint64(buf[:], math.Float64bits(value))
		_, _ = sum.Write(buf[:])
	}
	return "sha256:" + hex.EncodeToString(sum.Sum(nil))
}

type testClient struct {
	t    *testing.T
	base string
	http *http.Client
}

func newTestClient(t *testing.T) (*testClient, *federation.Coordinator) {
	t.Helper()
	coordinator := federation.NewCoordinator()
	server := httptest.NewServer(newServer(coordinator))
	t.Cleanup(server.Close)
	return &testClient{t: t, base: server.URL, http: server.Client()}, coordinator
}

func mustJSON(t *testing.T, value any) []byte {
	t.Helper()
	body, err := json.Marshal(value)
	if err != nil {
		t.Fatalf("marshal %v: %v", value, err)
	}
	return body
}

func (c *testClient) do(method, path string, body []byte) (int, map[string]any) {
	return c.doHeaders(method, path, body, nil)
}

// doHeaders is like do but with explicit request headers (used for bearer
// tokens and other auth cases).
func (c *testClient) doHeaders(method, path string, body []byte, headers map[string]string) (int, map[string]any) {
	c.t.Helper()
	var reader io.Reader
	if body != nil {
		reader = bytes.NewReader(body)
	}
	req, err := http.NewRequest(method, c.base+path, reader)
	if err != nil {
		c.t.Fatalf("%s %s: %v", method, path, err)
	}
	req.Header.Set("Content-Type", "application/json")
	for key, value := range headers {
		req.Header.Set(key, value)
	}
	resp, err := c.http.Do(req)
	if err != nil {
		c.t.Fatalf("%s %s: %v", method, path, err)
	}
	defer resp.Body.Close()
	raw, err := io.ReadAll(resp.Body)
	if err != nil {
		c.t.Fatalf("%s %s: read body: %v", method, path, err)
	}
	var payload map[string]any
	if err := json.Unmarshal(raw, &payload); err != nil {
		c.t.Fatalf("%s %s: invalid JSON %q: %v", method, path, raw, err)
	}
	return resp.StatusCode, payload
}

func newConfiguredServer(t *testing.T, coordinator *federation.Coordinator, cfg serverConfig) (*httptest.Server, *testClient) {
	t.Helper()
	if cfg.metrics == nil {
		cfg.metrics = newMetrics()
	}
	if cfg.logger == nil {
		cfg.logger = log.New(io.Discard, "", 0)
	}
	server := httptest.NewServer(newServerWithConfig(coordinator, cfg))
	t.Cleanup(server.Close)
	return server, &testClient{t: t, base: server.URL, http: server.Client()}
}

func newConfiguredClient(t *testing.T, coordinator *federation.Coordinator, cfg serverConfig) *testClient {
	t.Helper()
	_, client := newConfiguredServer(t, coordinator, cfg)
	return client
}

func discardLogger() *log.Logger {
	return log.New(io.Discard, "", 0)
}

func mustBody(t *testing.T, value any) []byte {
	t.Helper()
	raw, err := json.Marshal(value)
	if err != nil {
		t.Fatalf("marshal %v: %v", value, err)
	}
	return raw
}

func httpDigest(t *testing.T, vector []float64) string {
	t.Helper()
	sum := sha256.New()
	for _, value := range vector {
		var buf [8]byte
		binary.LittleEndian.PutUint64(buf[:], math.Float64bits(value))
		_, _ = sum.Write(buf[:])
	}
	return "sha256:" + hex.EncodeToString(sum.Sum(nil))
}

func httpAdapterA() [][]float64 {
	matrix := make([][]float64, 4)
	for i := range matrix {
		matrix[i] = make([]float64, 16)
		for j := range matrix[i] {
			matrix[i][j] = float64(i*16+j) / 31.0
		}
	}
	return matrix
}

func httpVector(dim int, base float64) []float64 {
	vector := make([]float64, dim)
	for i := range vector {
		vector[i] = base + float64(i)/1000.0
	}
	return vector
}

func freeTCPPort(t *testing.T) int {
	t.Helper()
	listener, err := net.Listen("tcp", "127.0.0.1:0")
	if err != nil {
		t.Fatalf("listen for free port: %v", err)
	}
	defer listener.Close()
	return listener.Addr().(*net.TCPAddr).Port
}

func writeSelfSignedCert(t *testing.T) (certPath, keyPath string) {
	t.Helper()
	key, err := ecdsa.GenerateKey(elliptic.P256(), rand.Reader)
	if err != nil {
		t.Fatalf("generate TLS key: %v", err)
	}
	template := x509.Certificate{
		SerialNumber: big.NewInt(1),
		Subject:      pkix.Name{CommonName: "localhost"},
		NotBefore:    time.Now().Add(-time.Hour),
		NotAfter:     time.Now().Add(time.Hour),
		KeyUsage:     x509.KeyUsageDigitalSignature,
		ExtKeyUsage:  []x509.ExtKeyUsage{x509.ExtKeyUsageServerAuth},
		IPAddresses:  []net.IP{net.ParseIP("127.0.0.1")},
	}
	der, err := x509.CreateCertificate(rand.Reader, &template, &template, &key.PublicKey, key)
	if err != nil {
		t.Fatalf("create certificate: %v", err)
	}
	keyDER, err := x509.MarshalECPrivateKey(key)
	if err != nil {
		t.Fatalf("marshal TLS key: %v", err)
	}
	dir := t.TempDir()
	certPath = filepath.Join(dir, "cert.pem")
	keyPath = filepath.Join(dir, "key.pem")
	if err := os.WriteFile(certPath, pem.EncodeToMemory(&pem.Block{Type: "CERTIFICATE", Bytes: der}), 0o600); err != nil {
		t.Fatalf("write cert: %v", err)
	}
	if err := os.WriteFile(keyPath, pem.EncodeToMemory(&pem.Block{Type: "EC PRIVATE KEY", Bytes: keyDER}), 0o600); err != nil {
		t.Fatalf("write key: %v", err)
	}
	return certPath, keyPath
}

func (c *testClient) create(t *testing.T, roundID string, participants []string, strategy string, f, m, dimension int, shape any) map[string]any {
	t.Helper()
	body := map[string]any{
		"round_id":     roundID,
		"participants": participants,
		"strategy":     strategy,
		"base_model":   "tiny-lora-v0",
		"dimension":    dimension,
		"f":            f,
		"m":            m,
	}
	if shape != nil {
		body["adapter_shape"] = shape
	}
	status, payload := c.do("POST", "/v1/federation/rounds", mustJSON(t, body))
	if status != 201 {
		t.Fatalf("create %s: status %d body %v", roundID, status, payload)
	}
	return payload
}

func (c *testClient) update(t *testing.T, roundID, clientID string, vector []float64) (int, map[string]any) {
	t.Helper()
	return c.do("POST", "/v1/federation/rounds/"+roundID+"/updates", mustJSON(t, map[string]any{
		"client_id": clientID,
		"vector":    vector,
		"digest":    referenceDigest(vector),
	}))
}

func (c *testClient) complete(t *testing.T, roundID string) (int, map[string]any) {
	t.Helper()
	return c.do("POST", "/v1/federation/rounds/"+roundID+"/complete", []byte("{}"))
}

func (c *testClient) publish(t *testing.T, roundID string) (int, map[string]any) {
	t.Helper()
	return c.do("POST", "/v1/federation/rounds/"+roundID+"/publish", []byte("{}"))
}

func (c *testClient) getRound(t *testing.T, roundID string) (int, map[string]any) {
	t.Helper()
	return c.do("GET", "/v1/federation/rounds/"+roundID, nil)
}

func stringField(t *testing.T, payload map[string]any, key string) string {
	t.Helper()
	value, ok := payload[key].(string)
	if !ok {
		t.Fatalf("field %q = %#v, want string", key, payload[key])
	}
	return value
}

func intField(t *testing.T, payload map[string]any, key string) int {
	t.Helper()
	value, ok := payload[key].(float64)
	if !ok {
		t.Fatalf("field %q = %#v, want number", key, payload[key])
	}
	return int(value)
}

func floatSlice(t *testing.T, payload map[string]any, key string) []float64 {
	t.Helper()
	raw, ok := payload[key].([]any)
	if !ok {
		t.Fatalf("field %q = %#v, want array", key, payload[key])
	}
	values := make([]float64, len(raw))
	for i, item := range raw {
		number, ok := item.(float64)
		if !ok {
			t.Fatalf("field %q[%d] = %#v, want number", key, i, item)
		}
		values[i] = number
	}
	return values
}

func intSlice(t *testing.T, payload map[string]any, key string) []int {
	t.Helper()
	raw, ok := payload[key].([]any)
	if !ok {
		t.Fatalf("field %q = %#v, want array", key, payload[key])
	}
	values := make([]int, len(raw))
	for i, item := range raw {
		number, ok := item.(float64)
		if !ok {
			t.Fatalf("field %q[%d] = %#v, want number", key, i, item)
		}
		values[i] = int(number)
	}
	return values
}

func assertClose(t *testing.T, got, want []float64, tol float64, context string) {
	t.Helper()
	if len(got) != len(want) {
		t.Fatalf("%s: length %d, want %d (%v vs %v)", context, len(got), len(want), got, want)
	}
	for i := range got {
		if math.Abs(got[i]-want[i]) > tol {
			t.Errorf("%s: [%d] = %v, want %v (tol %g)", context, i, got[i], want[i], tol)
		}
	}
}

func TestHTTPStatusEndpoint(t *testing.T) {
	client, _ := newTestClient(t)
	status, payload := client.do("GET", "/v1/federation/status", nil)
	if status != 200 {
		t.Fatalf("status = %d, want 200 (body %v)", status, payload)
	}
	if payload["status"] != "ok" {
		t.Errorf("body = %v, want {\"status\":\"ok\"}", payload)
	}
	if len(payload) != 1 {
		t.Errorf("body = %v, want exactly one field", payload)
	}
}

func TestHTTPCreateRound(t *testing.T) {
	client, _ := newTestClient(t)
	created := client.create(t, "fl-001", []string{"c1", "c2", "c3"}, "fedavg", 0, 0, 2, map[string]any{"a": []int{2, 2}, "b": []int{1, 2}})

	if stringField(t, created, "schema") != "mohawk.federated_round" {
		t.Errorf("schema = %q", created["schema"])
	}
	if stringField(t, created, "round_id") != "fl-001" {
		t.Errorf("round_id = %q", created["round_id"])
	}
	if stringField(t, created, "status") != "planned" {
		t.Errorf("status = %q, want planned", created["status"])
	}
	if stringField(t, created, "strategy") != "fedavg" {
		t.Errorf("strategy = %q", created["strategy"])
	}
	if got := intField(t, created, "dimension"); got != 2 {
		t.Errorf("dimension = %d, want 2", got)
	}
	if got := intField(t, created, "f"); got != 0 {
		t.Errorf("f = %d, want 0", got)
	}
	if got := intField(t, created, "m"); got != 0 {
		t.Errorf("m = %d, want 0", got)
	}
	if stringField(t, created, "base_model") != "tiny-lora-v0" {
		t.Errorf("base_model = %q", created["base_model"])
	}
	shape, ok := created["adapter_shape"].(map[string]any)
	if !ok {
		t.Fatalf("adapter_shape = %#v, want object", created["adapter_shape"])
	}
	a, ok := shape["a"].([]any)
	if !ok || len(a) != 2 || a[0] != float64(2) || a[1] != float64(2) {
		t.Errorf("adapter_shape.a = %#v, want [2 2]", shape["a"])
	}
	b, ok := shape["b"].([]any)
	if !ok || len(b) != 2 || b[0] != float64(1) || b[1] != float64(2) {
		t.Errorf("adapter_shape.b = %#v, want [1 2]", shape["b"])
	}
	participants, ok := created["participants"].([]any)
	if !ok || len(participants) != 3 {
		t.Fatalf("participants = %#v, want 3 entries", created["participants"])
	}
	for i, want := range []string{"c1", "c2", "c3"} {
		entry, ok := participants[i].(map[string]any)
		if !ok {
			t.Fatalf("participants[%d] = %#v, want object", i, participants[i])
		}
		if stringField(t, entry, "client_id") != want {
			t.Errorf("participants[%d].client_id = %v, want %q", i, entry["client_id"], want)
		}
	}
	if _, ok := created["created_at"].(string); !ok {
		t.Errorf("created_at = %#v, want string", created["created_at"])
	}
	// The created round must be readable and still planned.
	status, got := client.getRound(t, "fl-001")
	if status != 200 {
		t.Fatalf("GET round: status %d body %v", status, got)
	}
	if stringField(t, got, "status") != "planned" {
		t.Errorf("GET round status = %q, want planned", got["status"])
	}
	if accepted := intField(t, got, "accepted"); accepted != 0 {
		t.Errorf("GET round accepted = %d, want 0", accepted)
	}
	if _, exists := got["aggregate"]; exists {
		t.Errorf("planned round must not expose an aggregate: %v", got["aggregate"])
	}
	if _, exists := got["artifact"]; exists {
		t.Errorf("planned round must not expose an artifact: %v", got["artifact"])
	}
}

func TestHTTPFullLifecycleFedAvg(t *testing.T) {
	client, _ := newTestClient(t)
	client.create(t, "fl-001", []string{"c1", "c2", "c3"}, "fedavg", 0, 0, 2, map[string]any{"a": []int{2, 2}, "b": []int{1, 2}})

	vectors := map[string][]float64{
		"c1": {0.5, -0.25},
		"c2": {1.5, 0.75},
		"c3": {-0.5, 0.125},
	}
	expected := []float64{
		(0.5 + 1.5 - 0.5) / 3,
		(-0.25 + 0.75 + 0.125) / 3,
	}
	for i, clientID := range []string{"c1", "c2", "c3"} {
		status, payload := client.update(t, "fl-001", clientID, vectors[clientID])
		if status != 202 {
			t.Fatalf("update %s: status %d body %v", clientID, status, payload)
		}
		if stringField(t, payload, "round_id") != "fl-001" {
			t.Errorf("update %s round_id = %q", clientID, payload["round_id"])
		}
		if stringField(t, payload, "status") != "running" {
			t.Errorf("update %s status = %q, want running", clientID, payload["status"])
		}
		if got := intField(t, payload, "accepted"); got != i+1 {
			t.Errorf("update %s accepted = %d, want %d", clientID, got, i+1)
		}
		if got := intField(t, payload, "expected"); got != 3 {
			t.Errorf("update %s expected = %d, want 3", clientID, got)
		}
	}

	status, complete := client.complete(t, "fl-001")
	if status != 200 {
		t.Fatalf("complete: status %d body %v", status, complete)
	}
	if stringField(t, complete, "status") != "aggregated" {
		t.Errorf("complete status = %q, want aggregated", complete["status"])
	}
	if stringField(t, complete, "strategy") != "fedavg" {
		t.Errorf("complete strategy = %q", complete["strategy"])
	}
	if got := intField(t, complete, "accepted"); got != 3 {
		t.Errorf("complete accepted = %d, want 3", got)
	}
	assertClose(t, floatSlice(t, complete, "aggregate"), expected, 1e-12, "complete aggregate")
	if got := stringField(t, complete, "digest"); got != referenceDigest(expected) {
		t.Errorf("complete digest = %s, want %s", got, referenceDigest(expected))
	}
	if got := intSlice(t, complete, "selected"); !reflect.DeepEqual(got, []int{0, 1, 2}) {
		t.Errorf("complete selected = %v, want [0 1 2]", got)
	}

	status, artifact := client.publish(t, "fl-001")
	if status != 200 {
		t.Fatalf("publish: status %d body %v", status, artifact)
	}
	if stringField(t, artifact, "schema") != "mohawk.federated_adapter.beta" {
		t.Errorf("artifact schema = %q", artifact["schema"])
	}
	if stringField(t, artifact, "round_id") != "fl-001" {
		t.Errorf("artifact round_id = %q", artifact["round_id"])
	}
	if stringField(t, artifact, "strategy") != "fedavg" {
		t.Errorf("artifact strategy = %q", artifact["strategy"])
	}
	if stringField(t, artifact, "base_model") != "tiny-lora-v0" {
		t.Errorf("artifact base_model = %q", artifact["base_model"])
	}
	if got := intField(t, artifact, "dimension"); got != 2 {
		t.Errorf("artifact dimension = %d, want 2", got)
	}
	assertClose(t, floatSlice(t, artifact, "vector"), expected, 1e-12, "artifact vector")
	if got := stringField(t, artifact, "digest"); got != referenceDigest(expected) {
		t.Errorf("artifact digest = %s, want %s", got, referenceDigest(expected))
	}
	if got := intSlice(t, artifact, "selected"); !reflect.DeepEqual(got, []int{0, 1, 2}) {
		t.Errorf("artifact selected = %v, want [0 1 2]", got)
	}
	shape, ok := artifact["adapter_shape"].(map[string]any)
	if !ok {
		t.Errorf("artifact adapter_shape = %#v, want object", artifact["adapter_shape"])
	} else if a, ok := shape["a"].([]any); !ok || len(a) != 2 {
		t.Errorf("artifact adapter_shape.a = %#v, want [2 2]", shape["a"])
	}
	if _, ok := artifact["created_at"].(string); !ok {
		t.Errorf("artifact created_at = %#v, want string", artifact["created_at"])
	}
	// The artifact must not carry data.
	for _, forbidden := range []string{"data", "dataset", "local_data", "samples", "examples"} {
		if _, exists := artifact[forbidden]; exists {
			t.Errorf("artifact contains forbidden key %q", forbidden)
		}
	}

	status, again := client.publish(t, "fl-001")
	if status != 409 {
		t.Errorf("publish twice: status %d, want 409 (body %v)", status, again)
	}
	if code := stringField(t, again, "error"); code == "" {
		t.Errorf("publish twice error body missing code: %v", again)
	}
	if status, body := client.complete(t, "fl-001"); status != 409 {
		t.Errorf("complete after publish: status %d, want 409 (body %v)", status, body)
	}
	if status, body := client.update(t, "fl-001", "c1", []float64{9, 9}); status != 409 {
		t.Errorf("update after publish: status %d, want 409 (body %v)", status, body)
	}

	status, got := client.getRound(t, "fl-001")
	if status != 200 {
		t.Fatalf("GET round: status %d body %v", status, got)
	}
	if stringField(t, got, "status") != "published" {
		t.Errorf("GET round status = %q, want published", got["status"])
	}
	if _, exists := got["artifact"]; !exists {
		t.Error("GET round does not expose the published artifact")
	} else {
		artifactRound, ok := got["artifact"].(map[string]any)
		if !ok {
			t.Fatalf("GET round artifact = %#v, want object", got["artifact"])
		}
		if got := stringField(t, artifactRound, "digest"); got != referenceDigest(expected) {
			t.Errorf("GET round artifact digest = %s, want %s", got, referenceDigest(expected))
		}
		assertClose(t, floatSlice(t, artifactRound, "vector"), expected, 1e-12, "GET round artifact vector")
	}
	// The raw round view must not include the per-client update vectors.
	raw, _ := json.Marshal(got)
	for _, forbidden := range []string{`"updates"`, "0.5, -0.25", "1.5, 0.75"} {
		if strings.Contains(string(raw), forbidden) {
			t.Errorf("GET round leaks update data (%s): %s", forbidden, raw)
		}
	}
}

func TestHTTPStrategies(t *testing.T) {
	t.Run("median excludes an extreme valid-digest outlier", func(t *testing.T) {
		client, _ := newTestClient(t)
		client.create(t, "med", []string{"c1", "c2", "c3"}, "median", 0, 0, 2, nil)
		for clientID, vector := range map[string][]float64{
			"c1": {1, 10},
			"c2": {2, 20},
			"c3": {1000, 10000},
		} {
			if status, payload := client.update(t, "med", clientID, vector); status != 202 {
				t.Fatalf("update %s: status %d body %v", clientID, status, payload)
			}
		}
		status, complete := client.complete(t, "med")
		if status != 200 {
			t.Fatalf("complete: status %d body %v", status, complete)
		}
		assertClose(t, floatSlice(t, complete, "aggregate"), []float64{2, 20}, 1e-12, "median aggregate")
		if got := intSlice(t, complete, "selected"); !reflect.DeepEqual(got, []int{0, 1, 2}) {
			t.Errorf("median selected = %v, want all indices", got)
		}
		if got := stringField(t, complete, "digest"); got != referenceDigest([]float64{2, 20}) {
			t.Errorf("median digest = %s, want %s", got, referenceDigest([]float64{2, 20}))
		}
	})

	t.Run("trimmed mean drops one extreme per coordinate", func(t *testing.T) {
		client, _ := newTestClient(t)
		client.create(t, "trim", []string{"c1", "c2", "c3"}, "trimmed_mean", 1, 0, 2, nil)
		for clientID, vector := range map[string][]float64{
			"c1": {1, 10},
			"c2": {2, 20},
			"c3": {3, 30},
		} {
			if status, payload := client.update(t, "trim", clientID, vector); status != 202 {
				t.Fatalf("update %s: status %d body %v", clientID, status, payload)
			}
		}
		status, complete := client.complete(t, "trim")
		if status != 200 {
			t.Fatalf("complete: status %d body %v", status, complete)
		}
		assertClose(t, floatSlice(t, complete, "aggregate"), []float64{2, 20}, 1e-12, "trimmed_mean aggregate")
	})

	t.Run("multikrum 5 clients f=1 selects two and excludes the outlier", func(t *testing.T) {
		client, _ := newTestClient(t)
		client.create(t, "mk", []string{"c1", "c2", "c3", "c4", "c5"}, "multikrum", 1, 0, 2, nil)
		good := map[string][]float64{
			"c1": {1.0, 0.0},
			"c2": {1.1, 0.1},
			"c3": {0.9, -0.1},
			"c4": {1.05, 0.05},
		}
		for clientID, vector := range good {
			if status, payload := client.update(t, "mk", clientID, vector); status != 202 {
				t.Fatalf("update %s: status %d body %v", clientID, status, payload)
			}
		}
		if status, payload := client.update(t, "mk", "c5", []float64{1000, 1000}); status != 202 {
			t.Fatalf("update c5: status %d body %v", status, payload)
		}
		status, complete := client.complete(t, "mk")
		if status != 200 {
			t.Fatalf("complete: status %d body %v", status, complete)
		}
		selected := intSlice(t, complete, "selected")
		if len(selected) != 2 {
			t.Fatalf("selected = %v, want 2 (default m=n-f-2)", selected)
		}
		if containsInt(selected, 4) {
			t.Errorf("selected = %v, want outlier index 4 excluded", selected)
		}
		goodMean := []float64{
			(1.0 + 1.1 + 0.9 + 1.05) / 4,
			(0.0 + 0.1 - 0.1 + 0.05) / 4,
		}
		assertClose(t, floatSlice(t, complete, "aggregate"), goodMean, 0.5, "multikrum aggregate")
		if got := stringField(t, complete, "digest"); got != referenceDigest(floatSlice(t, complete, "aggregate")) {
			t.Errorf("multikrum digest = %s, want digest of aggregate", got)
		}
		status, artifact := client.publish(t, "mk")
		if status != 200 {
			t.Fatalf("publish: status %d body %v", status, artifact)
		}
		if got := intSlice(t, artifact, "selected"); !reflect.DeepEqual(got, selected) {
			t.Errorf("artifact selected = %v, want %v", got, selected)
		}
		assertClose(t, floatSlice(t, artifact, "vector"), floatSlice(t, complete, "aggregate"), 0, "artifact vector")
	})
}

func containsInt(values []int, wanted int) bool {
	for _, value := range values {
		if value == wanted {
			return true
		}
	}
	return false
}

func TestHTTPNonFiniteAndMalformedUpdates(t *testing.T) {
	tests := []struct {
		name string
		body string
	}{
		{"NaN token", `{"client_id":"c1","vector":[NaN,0],"digest":"sha256:` + strings.Repeat("0", 64) + `"}`},
		{"Infinity token", `{"client_id":"c1","vector":[Infinity,0],"digest":"sha256:` + strings.Repeat("0", 64) + `"}`},
		{"-Infinity token", `{"client_id":"c1","vector":[-Infinity,0],"digest":"sha256:` + strings.Repeat("0", 64) + `"}`},
		{"out-of-range literal", `{"client_id":"c1","vector":[1e400,0],"digest":"sha256:` + strings.Repeat("0", 64) + `"}`},
	}
	for _, tt := range tests {
		t.Run(tt.name, func(t *testing.T) {
			client, _ := newTestClient(t)
			client.create(t, "r", []string{"c1", "c2", "c3"}, "fedavg", 0, 0, 2, nil)
			status, payload := client.do("POST", "/v1/federation/rounds/r/updates", []byte(tt.body))
			if status != 422 {
				t.Fatalf("status = %d, want 422 (body %v)", status, payload)
			}
			if code := stringField(t, payload, "error"); code != "non_finite_value" && code != "digest_mismatch" {
				// A non-finite vector must be rejected for finiteness, not just
				// because the digest cannot be computed; with a correct digest
				// over the non-finite bits it must still be non_finite_value.
				t.Errorf("error code = %q, want non_finite_value (body %v)", code, payload)
			}
			status, got := client.getRound(t, "r")
			if status != 200 || stringField(t, got, "status") != "failed" {
				t.Errorf("round status = %d/%v, want failed", status, got["status"])
			}
			if _, exists := got["artifact"]; exists {
				t.Error("failed round must not expose an artifact")
			}
		})
	}

	t.Run("non-finite with a matching digest is still 422", func(t *testing.T) {
		client, _ := newTestClient(t)
		client.create(t, "r", []string{"c1", "c2", "c3"}, "fedavg", 0, 0, 2, nil)
		vector := []float64{math.Inf(1), 0}
		body := fmt.Sprintf(`{"client_id":"c1","vector":[Infinity,0],"digest":%q}`, referenceDigest(vector))
		status, payload := client.do("POST", "/v1/federation/rounds/r/updates", []byte(body))
		if status != 422 {
			t.Fatalf("status = %d, want 422 (body %v)", status, payload)
		}
		if code := stringField(t, payload, "error"); code != "non_finite_value" {
			t.Errorf("error code = %q, want non_finite_value (body %v)", code, payload)
		}
	})

	t.Run("extra data key is rejected", func(t *testing.T) {
		client, _ := newTestClient(t)
		client.create(t, "r", []string{"c1", "c2", "c3"}, "fedavg", 0, 0, 2, nil)
		vector := []float64{1, 2}
		body := fmt.Sprintf(`{"client_id":"c1","vector":[1,2],"digest":%q,"data":[[1,2]]}`, referenceDigest(vector))
		status, payload := client.do("POST", "/v1/federation/rounds/r/updates", []byte(body))
		if status != 400 {
			t.Fatalf("status = %d, want 400 (body %v)", status, payload)
		}
		if code := stringField(t, payload, "error"); code != "invalid_request" {
			t.Errorf("error code = %q, want invalid_request (body %v)", code, payload)
		}
		status, got := client.getRound(t, "r")
		if stringField(t, got, "status") != "planned" {
			t.Errorf("round status = %q, want planned (rejected bodies must not fail the round)", got["status"])
		}
	})

	t.Run("missing digest is 400", func(t *testing.T) {
		client, _ := newTestClient(t)
		client.create(t, "r", []string{"c1", "c2", "c3"}, "fedavg", 0, 0, 2, nil)
		status, payload := client.do("POST", "/v1/federation/rounds/r/updates",
			[]byte(`{"client_id":"c1","vector":[1,2]}`))
		if status != 400 {
			t.Fatalf("status = %d, want 400 (body %v)", status, payload)
		}
	})

	t.Run("malformed JSON and empty body are 400", func(t *testing.T) {
		client, _ := newTestClient(t)
		client.create(t, "r", []string{"c1", "c2", "c3"}, "fedavg", 0, 0, 2, nil)
		for name, body := range map[string][]byte{
			"empty":               nil,
			"malformed":           []byte(`{not json`),
			"trailing value":      []byte(`{"client_id":"c1","vector":[1,2],"digest":"x"}{"a":1}`),
			"vector not array":    []byte(`{"client_id":"c1","vector":"1,2","digest":"x"}`),
			"digest not a string": []byte(`{"client_id":"c1","vector":[1,2],"digest":123}`),
		} {
			t.Run(name, func(t *testing.T) {
				status, payload := client.do("POST", "/v1/federation/rounds/r/updates", body)
				if status != 400 {
					t.Errorf("status = %d, want 400 (body %v)", status, payload)
				}
			})
		}
	})

	t.Run("oversized body is 400", func(t *testing.T) {
		client, _ := newTestClient(t)
		client.create(t, "r", []string{"c1", "c2", "c3"}, "fedavg", 0, 0, 2, nil)
		big := `{"client_id":"c1","vector":[` + strings.Repeat("1,", 1<<20) + `0],"digest":"x"}`
		status, payload := client.do("POST", "/v1/federation/rounds/r/updates", []byte(big))
		if status != 400 {
			t.Fatalf("status = %d, want 400 (body %v)", status, payload)
		}
	})
}

func TestHTTPUsageFailures(t *testing.T) {
	t.Run("duplicate round id is 409", func(t *testing.T) {
		client, _ := newTestClient(t)
		client.create(t, "r", []string{"c1", "c2"}, "fedavg", 0, 0, 1, nil)
		status, payload := client.do("POST", "/v1/federation/rounds", mustJSON(t, map[string]any{
			"round_id": "r", "participants": []string{"c1", "c2"}, "strategy": "fedavg",
			"base_model": "b", "dimension": 1, "f": 0, "m": 0,
		}))
		if status != 409 {
			t.Errorf("status = %d, want 409 (body %v)", status, payload)
		}
	})

	t.Run("unknown round is 404 for every round endpoint", func(t *testing.T) {
		client, _ := newTestClient(t)
		endpoints := []struct {
			method string
			path   string
			body   []byte
		}{
			{http.MethodGet, "/v1/federation/rounds/missing", nil},
			{http.MethodPost, "/v1/federation/rounds/missing/updates", mustJSON(t, map[string]any{
				"client_id": "c1", "vector": []float64{1, 2}, "digest": referenceDigest([]float64{1, 2}),
			})},
			{http.MethodPost, "/v1/federation/rounds/missing/complete", []byte(`{}`)},
			{http.MethodPost, "/v1/federation/rounds/missing/publish", []byte(`{}`)},
		}
		for _, endpoint := range endpoints {
			status, payload := client.do(endpoint.method, endpoint.path, endpoint.body)
			if status != 404 {
				t.Errorf("%s %s: status %d, want 404 (body %v)", endpoint.method, endpoint.path, status, payload)
			}
			if code := stringField(t, payload, "error"); code != "round_not_found" {
				t.Errorf("%s %s: error code = %q, want round_not_found (body %v)", endpoint.method, endpoint.path, code, payload)
			}
		}
	})

	t.Run("invalid create parameters are 400", func(t *testing.T) {
		client, _ := newTestClient(t)
		tests := []struct {
			name string
			body map[string]any
			code string
		}{
			{"invalid strategy", map[string]any{"round_id": "r1", "participants": []string{"c1", "c2"}, "strategy": "bogus", "base_model": "b", "dimension": 2}, "invalid_strategy"},
			{"single participant", map[string]any{"round_id": "r2", "participants": []string{"c1"}, "strategy": "fedavg", "base_model": "b", "dimension": 2}, "invalid_participants"},
			{"duplicate participant", map[string]any{"round_id": "r3", "participants": []string{"c1", "c1"}, "strategy": "fedavg", "base_model": "b", "dimension": 2}, "invalid_participants"},
			{"empty participants", map[string]any{"round_id": "r4", "participants": []string{}, "strategy": "fedavg", "base_model": "b", "dimension": 2}, "invalid_participants"},
			{"zero dimension", map[string]any{"round_id": "r5", "participants": []string{"c1", "c2"}, "strategy": "fedavg", "base_model": "b", "dimension": 0}, "invalid_parameters"},
			{"negative f", map[string]any{"round_id": "r6", "participants": []string{"c1", "c2"}, "strategy": "fedavg", "base_model": "b", "dimension": 2, "f": -1}, "invalid_parameters"},
			{"negative m", map[string]any{"round_id": "r7", "participants": []string{"c1", "c2"}, "strategy": "fedavg", "base_model": "b", "dimension": 2, "m": -1}, "invalid_parameters"},
			{"m exceeds participants", map[string]any{"round_id": "r8", "participants": []string{"c1", "c2"}, "strategy": "fedavg", "base_model": "b", "dimension": 2, "m": 3}, "invalid_parameters"},
			{"empty base model", map[string]any{"round_id": "r9", "participants": []string{"c1", "c2"}, "strategy": "fedavg", "base_model": "", "dimension": 2}, "invalid_request"},
			{"adapter shape not an object", map[string]any{"round_id": "r10", "participants": []string{"c1", "c2"}, "strategy": "fedavg", "base_model": "b", "dimension": 2, "adapter_shape": []int{2, 2}}, "invalid_request"},
		}
		for _, tt := range tests {
			t.Run(tt.name, func(t *testing.T) {
				status, payload := client.do("POST", "/v1/federation/rounds", mustJSON(t, tt.body))
				if status != 400 {
					t.Fatalf("status = %d, want 400 (body %v)", status, payload)
				}
				if got := stringField(t, payload, "error"); got != tt.code {
					t.Errorf("error code = %q, want %q (body %v)", got, tt.code, payload)
				}
			})
		}
	})

	t.Run("bad digest fails the round and publishes nothing", func(t *testing.T) {
		client, _ := newTestClient(t)
		client.create(t, "r", []string{"c1", "c2", "c3"}, "fedavg", 0, 0, 2, nil)
		status, payload := client.do("POST", "/v1/federation/rounds/r/updates", mustJSON(t, map[string]any{
			"client_id": "c1", "vector": []float64{1, 2}, "digest": "sha256:" + strings.Repeat("0", 64),
		}))
		if status != 409 {
			t.Fatalf("status = %d, want 409 (body %v)", status, payload)
		}
		if got := stringField(t, payload, "error"); got != "digest_mismatch" {
			t.Errorf("error code = %q, want digest_mismatch (body %v)", got, payload)
		}
		status, got := client.getRound(t, "r")
		if stringField(t, got, "status") != "failed" {
			t.Errorf("round status = %q, want failed", got["status"])
		}
		if got["error"] == nil || got["error"] == "" {
			t.Error("failed round must carry an error message")
		}
		if _, exists := got["artifact"]; exists {
			t.Error("failed round must not expose an artifact")
		}
		if status, body := client.publish(t, "r"); status != 409 {
			t.Errorf("publish failed round: status %d, want 409 (body %v)", status, body)
		}
	})

	t.Run("dimension mismatch fails the round with 422", func(t *testing.T) {
		client, _ := newTestClient(t)
		client.create(t, "r", []string{"c1", "c2", "c3"}, "fedavg", 0, 0, 2, nil)
		status, payload := client.update(t, "r", "c1", []float64{1, 2, 3})
		if status != 422 {
			t.Fatalf("status = %d, want 422 (body %v)", status, payload)
		}
		if got := stringField(t, payload, "error"); got != "dimension_mismatch" {
			t.Errorf("error code = %q, want dimension_mismatch (body %v)", got, payload)
		}
		status, got := client.getRound(t, "r")
		if stringField(t, got, "status") != "failed" {
			t.Errorf("round status = %q, want failed", got["status"])
		}
	})

	t.Run("unknown participant is 409 without failing the round", func(t *testing.T) {
		client, _ := newTestClient(t)
		client.create(t, "r", []string{"c1", "c2", "c3"}, "fedavg", 0, 0, 2, nil)
		status, payload := client.update(t, "r", "cX", []float64{1, 2})
		if status != 409 {
			t.Fatalf("status = %d, want 409 (body %v)", status, payload)
		}
		if got := stringField(t, payload, "error"); got != "unknown_participant" {
			t.Errorf("error code = %q, want unknown_participant (body %v)", got, payload)
		}
		status, got := client.getRound(t, "r")
		if stringField(t, got, "status") != "planned" {
			t.Errorf("round status = %q, want planned", got["status"])
		}
	})

	t.Run("duplicate client is 409 without failing the round", func(t *testing.T) {
		client, _ := newTestClient(t)
		client.create(t, "r", []string{"c1", "c2", "c3"}, "fedavg", 0, 0, 2, nil)
		if status, payload := client.update(t, "r", "c1", []float64{1, 2}); status != 202 {
			t.Fatalf("first update: status %d body %v", status, payload)
		}
		status, payload := client.update(t, "r", "c1", []float64{3, 4})
		if status != 409 {
			t.Fatalf("duplicate update: status %d, want 409 (body %v)", status, payload)
		}
		if got := stringField(t, payload, "error"); got != "duplicate_client" {
			t.Errorf("error code = %q, want duplicate_client (body %v)", got, payload)
		}
		status, got := client.getRound(t, "r")
		if stringField(t, got, "status") != "running" {
			t.Errorf("round status = %q, want running", got["status"])
		}
		if accepted := intField(t, got, "accepted"); accepted != 1 {
			t.Errorf("accepted = %d, want 1", accepted)
		}
	})

	t.Run("missing update fails complete with 409", func(t *testing.T) {
		client, _ := newTestClient(t)
		client.create(t, "r", []string{"c1", "c2", "c3"}, "fedavg", 0, 0, 2, nil)
		if status, payload := client.update(t, "r", "c1", []float64{1, 2}); status != 202 {
			t.Fatalf("update c1: status %d body %v", status, payload)
		}
		if status, payload := client.update(t, "r", "c2", []float64{3, 4}); status != 202 {
			t.Fatalf("update c2: status %d body %v", status, payload)
		}
		status, payload := client.complete(t, "r")
		if status != 409 {
			t.Fatalf("status = %d, want 409 (body %v)", status, payload)
		}
		if got := stringField(t, payload, "error"); got != "missing_updates" {
			t.Errorf("error code = %q, want missing_updates (body %v)", got, payload)
		}
		status, got := client.getRound(t, "r")
		if stringField(t, got, "status") != "failed" {
			t.Errorf("round status = %q, want failed", got["status"])
		}
	})

	t.Run("publish before complete is 409", func(t *testing.T) {
		client, _ := newTestClient(t)
		client.create(t, "r", []string{"c1", "c2"}, "fedavg", 0, 0, 1, nil)
		status, payload := client.publish(t, "r")
		if status != 409 {
			t.Fatalf("status = %d, want 409 (body %v)", status, payload)
		}
		if got := stringField(t, payload, "error"); got != "invalid_state" {
			t.Errorf("error code = %q, want invalid_state (body %v)", got, payload)
		}
		status, got := client.getRound(t, "r")
		if stringField(t, got, "status") != "planned" {
			t.Errorf("round status = %q, want planned", got["status"])
		}
	})

	t.Run("complete twice is 409", func(t *testing.T) {
		client, _ := newTestClient(t)
		client.create(t, "r", []string{"c1", "c2"}, "fedavg", 0, 0, 2, nil)
		for _, clientID := range []string{"c1", "c2"} {
			if status, payload := client.update(t, "r", clientID, []float64{1, 2}); status != 202 {
				t.Fatalf("update %s: status %d body %v", clientID, status, payload)
			}
		}
		if status, payload := client.complete(t, "r"); status != 200 {
			t.Fatalf("complete: status %d body %v", status, payload)
		}
		status, payload := client.complete(t, "r")
		if status != 409 {
			t.Errorf("second complete: status %d, want 409 (body %v)", status, payload)
		}
	})
}

func TestHTTPMethodsAndUnknownRoutes(t *testing.T) {
	client, _ := newTestClient(t)
	client.create(t, "r", []string{"c1", "c2"}, "fedavg", 0, 0, 1, nil)

	status, payload := client.do("POST", "/v1/federation/status", []byte("{}"))
	if status != 405 {
		t.Errorf("POST /status: status %d, want 405 (body %v)", status, payload)
	}
	if code := stringField(t, payload, "error"); code != "method_not_allowed" {
		t.Errorf("POST /status error code = %q, want method_not_allowed", code)
	}

	status, payload = client.do("GET", "/v1/federation/rounds/r/updates", nil)
	if status != 405 {
		t.Errorf("GET updates: status %d, want 405 (body %v)", status, payload)
	}

	status, payload = client.do("GET", "/v1/not-a-route", nil)
	if status != 404 {
		t.Errorf("unknown route: status %d, want 404 (body %v)", status, payload)
	}
	if code := stringField(t, payload, "error"); code != "not_found" {
		t.Errorf("unknown route error code = %q, want not_found", code)
	}

	status, payload = client.do("DELETE", "/v1/federation/rounds/r", nil)
	if status != 405 {
		t.Errorf("DELETE round: status %d, want 405 (body %v)", status, payload)
	}
}

func TestHTTPConcurrentUpdates(t *testing.T) {
	client, _ := newTestClient(t)
	client.create(t, "r", []string{"c1", "c2", "c3", "c4", "c5"}, "fedavg", 0, 0, 2, nil)
	vectors := map[string][]float64{
		"c1": {1, 2}, "c2": {3, 4}, "c3": {5, 6}, "c4": {7, 8}, "c5": {9, 10},
	}
	type result struct {
		client string
		status int
		body   map[string]any
	}
	results := make([]result, 5)
	clientIDs := make([]string, 0, len(vectors))
	for clientID := range vectors {
		clientIDs = append(clientIDs, clientID)
	}
	var wg sync.WaitGroup
	for i, clientID := range clientIDs {
		wg.Add(1)
		go func(index int, clientID string) {
			defer wg.Done()
			status, payload := client.update(t, "r", clientID, vectors[clientID])
			results[index] = result{client: clientID, status: status, body: payload}
		}(i, clientID)
	}
	wg.Wait()
	for _, res := range results {
		if res.status != 202 {
			t.Errorf("update %s: status %d body %v", res.client, res.status, res.body)
		}
		if got := intField(t, res.body, "accepted"); got < 1 || got > 5 {
			t.Errorf("update %s accepted = %d, want 1..5", res.client, got)
		}
	}
	status, complete := client.complete(t, "r")
	if status != 200 {
		t.Fatalf("complete: status %d body %v", status, complete)
	}
	assertClose(t, floatSlice(t, complete, "aggregate"), []float64{5, 6}, 1e-12, "concurrent aggregate")
	if got := intField(t, complete, "accepted"); got != 5 {
		t.Errorf("complete accepted = %d, want 5", got)
	}
}

func TestHTTPDeterminism(t *testing.T) {
	vectors := [][]float64{{0.25, -1.5}, {2.5, 0.75}, {-1.25, 3.0}}
	run := func(roundID string) map[string]any {
		client, _ := newTestClient(t)
		client.create(t, roundID, []string{"c1", "c2", "c3"}, "fedavg", 0, 0, 2, nil)
		for i, clientID := range []string{"c1", "c2", "c3"} {
			if status, payload := client.update(t, roundID, clientID, vectors[i]); status != 202 {
				t.Fatalf("update %s: status %d body %v", clientID, status, payload)
			}
		}
		status, complete := client.complete(t, roundID)
		if status != 200 {
			t.Fatalf("complete: status %d body %v", status, complete)
		}
		return complete
	}
	first := run("r1")
	second := run("r2")
	if got := stringField(t, first, "digest"); got != stringField(t, second, "digest") {
		t.Errorf("digest differs: %s != %s", got, stringField(t, second, "digest"))
	}
	assertClose(t, floatSlice(t, first, "aggregate"), floatSlice(t, second, "aggregate"), 0, "deterministic aggregate")
	if got := intSlice(t, first, "selected"); !reflect.DeepEqual(got, intSlice(t, second, "selected")) {
		t.Errorf("selected differs: %v != %v", got, intSlice(t, second, "selected"))
	}
}

func TestHTTPCreateDefaultsAndOmissions(t *testing.T) {
	client, _ := newTestClient(t)
	// f and m omitted default to 0; the response echoes them.
	status, payload := client.do("POST", "/v1/federation/rounds", mustJSON(t, map[string]any{
		"round_id": "r", "participants": []string{"c1", "c2"}, "strategy": "fedavg",
		"base_model": "b", "dimension": 1,
	}))
	if status != 201 {
		t.Fatalf("status = %d, body %v", status, payload)
	}
	if got := intField(t, payload, "f"); got != 0 {
		t.Errorf("f = %d, want 0", got)
	}
	if got := intField(t, payload, "m"); got != 0 {
		t.Errorf("m = %d, want 0", got)
	}
	// adapter_shape omitted is echoed as null, which is valid.
	if shape, exists := payload["adapter_shape"]; exists && shape != nil {
		t.Errorf("adapter_shape = %#v, want null when omitted", shape)
	}
	// A null adapter_shape is accepted.
	status, payload = client.do("POST", "/v1/federation/rounds", mustJSON(t, map[string]any{
		"round_id": "r2", "participants": []string{"c1", "c2"}, "strategy": "fedavg",
		"base_model": "b", "dimension": 1, "adapter_shape": nil,
	}))
	if status != 201 {
		t.Fatalf("null adapter_shape: status %d body %v", status, payload)
	}
}

func TestHTTPCreateIntegralFloatNumbers(t *testing.T) {
	client, _ := newTestClient(t)
	// 2.0 / 0.0 are integral JSON numbers and must be accepted as ints.
	status, payload := client.do("POST", "/v1/federation/rounds", []byte(
		`{"round_id":"r","participants":["c1","c2"],"strategy":"fedavg",`+
			`"base_model":"b","dimension":2.0,"f":0.0,"m":0.0}`))
	if status != 201 {
		t.Fatalf("integral floats: status %d body %v", status, payload)
	}
	if got := intField(t, payload, "dimension"); got != 2 {
		t.Errorf("dimension = %d, want 2", got)
	}
	if got := intField(t, payload, "f"); got != 0 {
		t.Errorf("f = %d, want 0", got)
	}
	if got := intField(t, payload, "m"); got != 0 {
		t.Errorf("m = %d, want 0", got)
	}

	// A non-integral value is rejected with 400.
	status, payload = client.do("POST", "/v1/federation/rounds", []byte(
		`{"round_id":"r2","participants":["c1","c2"],"strategy":"fedavg",`+
			`"base_model":"b","dimension":2.5,"f":0,"m":0}`))
	if status != 400 {
		t.Errorf("non-integral dimension: status %d, want 400 (body %v)", status, payload)
	}

	// An omitted dimension is still invalid (the coordinator requires > 0).
	status, payload = client.do("POST", "/v1/federation/rounds", []byte(
		`{"round_id":"r3","participants":["c1","c2"],"strategy":"fedavg",`+
			`"base_model":"b","f":0,"m":0}`))
	if status != 400 {
		t.Errorf("omitted dimension: status %d, want 400 (body %v)", status, payload)
	}
}

// ---------------------------------------------------------------------------
// helpers for the auth/metrics/TLS tests
// ---------------------------------------------------------------------------

func jsonEqual(t *testing.T, got, want any) bool {
	t.Helper()
	gotJSON, err := json.Marshal(got)
	if err != nil {
		t.Fatalf("marshal actual: %v", err)
	}
	wantJSON, err := json.Marshal(want)
	if err != nil {
		t.Fatalf("marshal expected: %v", err)
	}
	return string(gotJSON) == string(wantJSON)
}

func sortedKeysAny(values map[string]any) []string {
	keys := make([]string, 0, len(values))
	for key := range values {
		keys = append(keys, key)
	}
	for i := 0; i < len(keys); i++ {
		for j := i + 1; j < len(keys); j++ {
			if keys[j] < keys[i] {
				keys[i], keys[j] = keys[j], keys[i]
			}
		}
	}
	return keys
}

// startPublishedRound creates a 3-client FedAvg round with adapter_a, submits
// three updates, completes it, and returns the published artifact.
func startPublishedRound(t *testing.T, client *testClient, token, roundID string, adapterA [][]float64, vectors [][]float64) map[string]any {
	t.Helper()
	if len(vectors) != 3 {
		t.Fatalf("helper wants 3 vectors, got %d", len(vectors))
	}
	rows := len(adapterA)
	columns := len(adapterA[0])
	body := map[string]any{
		"round_id":      roundID,
		"participants":  []string{"c1", "c2", "c3"},
		"strategy":      "fedavg",
		"base_model":    "tests/fixtures/fl-tiny-llama",
		"dimension":     len(vectors[0]),
		"f":             0,
		"m":             0,
		"adapter_shape": map[string]any{"a": []int{rows, columns}, "b": []int{columns, rows}},
		"adapter_a":     adapterA,
	}
	headers := map[string]string{}
	if token != "" {
		headers["Authorization"] = "Bearer " + token
	}
	status, created := client.doHeaders("POST", "/v1/federation/rounds", mustBody(t, body), headers)
	if status != 201 {
		t.Fatalf("create round: status %d body %v", status, created)
	}
	if !jsonEqual(t, created["adapter_a"], adapterA) {
		t.Errorf("start response adapter_a = %v, want %v", created["adapter_a"], adapterA)
	}
	for index, vector := range vectors {
		status, payload := client.doHeaders("POST",
			fmt.Sprintf("/v1/federation/rounds/%s/updates", roundID),
			mustBody(t, map[string]any{
				"client_id": fmt.Sprintf("c%d", index+1),
				"vector":    vector,
				"digest":    httpDigest(t, vector),
			}), headers)
		if status != 202 {
			t.Fatalf("submit c%d: status %d body %v", index+1, status, payload)
		}
	}
	status, complete := client.doHeaders("POST", fmt.Sprintf("/v1/federation/rounds/%s/complete", roundID), nil, headers)
	if status != 200 {
		t.Fatalf("complete: status %d body %v", status, complete)
	}
	if complete["status"] != "aggregated" {
		t.Fatalf("complete status = %v, want aggregated", complete["status"])
	}
	status, artifact := client.doHeaders("POST", fmt.Sprintf("/v1/federation/rounds/%s/publish", roundID), nil, headers)
	if status != 200 {
		t.Fatalf("publish: status %d body %v", status, artifact)
	}
	// The publish response is the artifact object itself (with signature fields).
	return artifact
}

// verifyArtifactSignatureInTest checks the HMAC, key_id, and that the decoded
// canonical payload equals the artifact minus the signature fields.
func verifyArtifactSignatureInTest(t *testing.T, artifact map[string]any, key []byte) {
	t.Helper()
	payloadText, ok := artifact["signature_payload"].(string)
	if !ok {
		t.Fatalf("artifact missing signature_payload")
	}
	signature, ok := artifact["signature"].(string)
	if !ok {
		t.Fatalf("artifact missing signature")
	}
	keyID, ok := artifact["key_id"].(string)
	if !ok {
		t.Fatalf("artifact missing key_id")
	}
	sum := sha256.Sum256(key)
	wantKeyID := hex.EncodeToString(sum[:])[:16]
	if keyID != wantKeyID {
		t.Errorf("key_id = %q, want %q", keyID, wantKeyID)
	}
	payload, err := base64.URLEncoding.DecodeString(payloadText)
	if err != nil {
		t.Fatalf("signature_payload is not base64url: %v", err)
	}
	mac := hmac.New(sha256.New, key)
	mac.Write(payload)
	if got := hex.EncodeToString(mac.Sum(nil)); got != signature {
		t.Errorf("HMAC(signature_payload) = %s, want signature %s", got, signature)
	}
	var decoded map[string]any
	if err := json.Unmarshal(payload, &decoded); err != nil {
		t.Fatalf("decoding signature_payload: %v", err)
	}
	subset := make(map[string]any, len(artifact))
	for key, value := range artifact {
		subset[key] = value
	}
	delete(subset, "signature")
	delete(subset, "key_id")
	delete(subset, "signature_payload")
	if !reflect.DeepEqual(decoded, subset) {
		t.Errorf("decoded payload object != artifact minus signature fields")
	}
}

func waitForHTTPS(t *testing.T, url string, client *http.Client) {
	t.Helper()
	deadline := time.Now().Add(5 * time.Second)
	for time.Now().Before(deadline) {
		resp, err := client.Get(url)
		if err == nil {
			resp.Body.Close()
			if resp.StatusCode == http.StatusOK {
				return
			}
		}
		time.Sleep(20 * time.Millisecond)
	}
	t.Fatalf("server did not become ready at %s", url)
}

// ---------------------------------------------------------------------------
// Auth: /health public, everything under /v1/federation/* bearer-protected
// ---------------------------------------------------------------------------

func TestHTTPAuthAndPublicHealth(t *testing.T) {
	coordinator := federation.NewCoordinator()
	client := newConfiguredClient(t, coordinator, serverConfig{
		authToken: "s3cret-token",
		metrics:   newMetrics(),
		logger:    discardLogger(),
	})
	authorize := map[string]string{"Authorization": "Bearer s3cret-token"}

	// /health is public even when a token is configured, and a wrong token
	// must not lock it down either.
	for _, headers := range []map[string]string{nil, {"Authorization": "Bearer wrong-token"}} {
		status, payload := client.doHeaders("GET", "/health", nil, headers)
		if status != 200 || payload["status"] != "ok" {
			t.Errorf("GET /health with %v: status %d body %v, want 200 ok", headers, status, payload)
		}
	}
	// Every federation endpoint requires the token, including metrics.
	for _, method := range []string{"GET", "POST"} {
		for _, path := range []string{"/v1/federation/status", "/v1/federation/metrics", "/v1/federation/rounds"} {
			status, payload := client.doHeaders(method, path, nil, nil)
			if status != 401 || payload["error"] != "unauthorized" {
				t.Errorf("%s %s without token: status %d body %v, want 401 unauthorized", method, path, status, payload)
			}
			status, payload = client.doHeaders(method, path, nil, map[string]string{"Authorization": "Bearer wrong-token"})
			if status != 401 || payload["error"] != "unauthorized" {
				t.Errorf("%s %s with wrong token: status %d body %v, want 401 unauthorized", method, path, status, payload)
			}
		}
	}
	// Correct token (and the lowercase scheme) works.
	for _, header := range []string{"Bearer s3cret-token", "bearer s3cret-token"} {
		status, payload := client.doHeaders("GET", "/v1/federation/status", nil, map[string]string{"Authorization": header})
		if status != 200 || payload["status"] != "ok" {
			t.Errorf("GET /v1/federation/status with %q: status %d body %v, want 200 ok", header, status, payload)
		}
	}
	// Malformed authorization headers are rejected.
	for _, header := range []string{"Token s3cret-token", "Bearer", "Basic s3cret-token", ""} {
		status, _ := client.doHeaders("GET", "/v1/federation/status", nil, map[string]string{"Authorization": header})
		if status != 401 {
			t.Errorf("GET /v1/federation/status with Authorization %q: status %d, want 401", header, status)
		}
	}
	// Mutations are protected too: create without a token is 401, with it 201.
	body := mustBody(t, map[string]any{
		"round_id": "auth-001", "participants": []string{"c1", "c2"}, "strategy": "fedavg",
		"base_model": "b", "dimension": 2,
		"adapter_shape": map[string]any{"a": []int{2, 2}, "b": []int{1, 2}},
	})
	if status, payload := client.do("POST", "/v1/federation/rounds", body); status != 401 {
		t.Errorf("create without token: status %d body %v, want 401", status, payload)
	}
	if status, payload := client.doHeaders("POST", "/v1/federation/rounds", body, authorize); status != 201 {
		t.Errorf("create with token: status %d body %v, want 201", status, payload)
	}
}

// ---------------------------------------------------------------------------
// Metrics counters
// ---------------------------------------------------------------------------

func TestHTTPMetricsCounters(t *testing.T) {
	coordinator := federation.NewCoordinator()
	metrics := newMetrics()
	client := newConfiguredClient(t, coordinator, serverConfig{metrics: metrics, logger: discardLogger()})

	status, payload := client.do("GET", "/v1/federation/metrics", nil)
	if status != 200 {
		t.Fatalf("GET metrics: status %d body %v", status, payload)
	}
	// The counters start at zero (the metrics request itself does not bump them).
	for _, key := range []string{"rounds_started", "rounds_completed", "rounds_published", "updates_accepted", "updates_rejected", "publishes", "errors"} {
		if payload[key] != float64(0) {
			t.Errorf("initial %s = %v, want 0", key, payload[key])
		}
	}
	if _, ok := payload["requests"]; !ok {
		t.Errorf("metrics response missing requests counter: %v", payload)
	}

	// Round 1: three updates, complete, publish.
	status, created := client.do("POST", "/v1/federation/rounds", mustBody(t, map[string]any{
		"round_id": "m-1", "participants": []string{"c1", "c2", "c3"}, "strategy": "fedavg",
		"base_model": "b", "dimension": 2,
		"adapter_shape": map[string]any{"a": []int{2, 2}, "b": []int{1, 2}},
	}))
	if status != 201 {
		t.Fatalf("create m-1: status %d body %v", status, created)
	}
	for index, vector := range [][]float64{{0.5, 0.25}, {-0.5, 1.0}, {1.5, -0.25}} {
		status, payload = client.do("POST", fmt.Sprintf("/v1/federation/rounds/m-1/updates"), mustBody(t, map[string]any{
			"client_id": fmt.Sprintf("c%d", index+1), "vector": vector, "digest": httpDigest(t, vector),
		}))
		if status != 202 {
			t.Fatalf("submit m-1 c%d: status %d body %v", index+1, status, payload)
		}
	}
	if status, payload = client.do("POST", "/v1/federation/rounds/m-1/complete", nil); status != 200 {
		t.Fatalf("complete m-1: status %d body %v", status, payload)
	}
	if status, payload = client.do("POST", "/v1/federation/rounds/m-1/publish", nil); status != 200 {
		t.Fatalf("publish m-1: status %d body %v", status, payload)
	}

	// Round 2: two valid updates then a duplicate (409, counted as an error).
	status, created = client.do("POST", "/v1/federation/rounds", mustBody(t, map[string]any{
		"round_id": "m-2", "participants": []string{"c1", "c2"}, "strategy": "fedavg",
		"base_model": "b", "dimension": 2,
		"adapter_shape": map[string]any{"a": []int{2, 2}, "b": []int{1, 2}},
	}))
	if status != 201 {
		t.Fatalf("create m-2: status %d body %v", status, created)
	}
	for index, vector := range [][]float64{{1.0, 2.0}, {3.0, 4.0}} {
		status, payload = client.do("POST", fmt.Sprintf("/v1/federation/rounds/m-2/updates"), mustBody(t, map[string]any{
			"client_id": fmt.Sprintf("c%d", index+1), "vector": vector, "digest": httpDigest(t, vector),
		}))
		if status != 202 {
			t.Fatalf("submit m-2 c%d: status %d body %v", index+1, status, payload)
		}
	}
	status, payload = client.do("POST", "/v1/federation/rounds/m-2/updates", mustBody(t, map[string]any{
		"client_id": "c2", "vector": []float64{9, 9}, "digest": httpDigest(t, []float64{9, 9}),
	}))
	if status != 409 {
		t.Errorf("duplicate m-2 c2: status %d body %v, want 409", status, payload)
	}

	// Round 3: a valid update then a digest mismatch (422, also an error).
	status, created = client.do("POST", "/v1/federation/rounds", mustBody(t, map[string]any{
		"round_id": "m-3", "participants": []string{"c1", "c2"}, "strategy": "fedavg",
		"base_model": "b", "dimension": 2,
		"adapter_shape": map[string]any{"a": []int{2, 2}, "b": []int{1, 2}},
	}))
	if status != 201 {
		t.Fatalf("create m-3: status %d body %v", status, created)
	}
	status, payload = client.do("POST", "/v1/federation/rounds/m-3/updates", mustBody(t, map[string]any{
		"client_id": "c1", "vector": []float64{1, 2}, "digest": httpDigest(t, []float64{1, 2}),
	}))
	if status != 202 {
		t.Fatalf("submit m-3 c1: status %d body %v", status, payload)
	}
	status, payload = client.do("POST", "/v1/federation/rounds/m-3/updates", mustBody(t, map[string]any{
		"client_id": "c2", "vector": []float64{1, 2}, "digest": "sha256:" + strings.Repeat("0", 64),
	}))
	if status != 409 {
		t.Errorf("bad digest m-3 c2: status %d body %v, want 409 digest_mismatch", status, payload)
	} else if payload["error"] != "digest_mismatch" {
		t.Errorf("bad digest m-3 c2 error = %v, want digest_mismatch", payload["error"])
	}

	status, payload = client.do("GET", "/v1/federation/metrics", nil)
	if status != 200 {
		t.Fatalf("GET metrics after lifecycle: status %d body %v", status, payload)
	}
	checks := map[string]float64{
		"rounds_started":   3,
		"rounds_completed": 1,
		"rounds_published": 1,
		"updates_accepted": 6,
		"updates_rejected": 2,
		"publishes":        1,
		"errors":           2,
	}
	for key, want := range checks {
		if got := payload[key]; got != want {
			t.Errorf("metrics %s = %v, want %v (full metrics: %v)", key, got, want, payload)
		}
	}
}

// ---------------------------------------------------------------------------
// adapter_a over HTTP with signing, persistence, and restart
// ---------------------------------------------------------------------------

func TestHTTPAdapterASigningEndToEnd(t *testing.T) {
	key := []byte("http-signing-key-123")
	coordinator, err := federation.NewCoordinatorWithOptions(federation.Options{ArtifactKey: key})
	if err != nil {
		t.Fatalf("NewCoordinatorWithOptions: %v", err)
	}
	client := newConfiguredClient(t, coordinator, serverConfig{metrics: newMetrics(), logger: discardLogger()})

	adapterA := httpAdapterA()
	vectors := [][]float64{httpVector(64, 0.1), httpVector(64, -0.2), httpVector(64, 0.3)}
	artifact := startPublishedRound(t, client, "", "http-real-001", adapterA, vectors)

	// Base keys plus adapter_a and the three signature fields.
	wantKeys := []string{
		"schema", "round_id", "strategy", "base_model", "dimension", "adapter_shape",
		"adapter_a", "selected", "vector", "digest", "created_at",
		"signature", "key_id", "signature_payload",
	}
	if len(artifact) != len(wantKeys) {
		t.Errorf("artifact has %d keys (%v), want %d", len(artifact), sortedKeysAny(artifact), len(wantKeys))
	}
	for _, key := range wantKeys {
		if _, ok := artifact[key]; !ok {
			t.Errorf("artifact missing key %q", key)
		}
	}
	if _, ok := artifact["adapter_a"]; !ok {
		t.Errorf("published artifact lacks adapter_a")
	}
	verifyArtifactSignatureInTest(t, artifact, key)

	// The GET round returns the same artifact, signature included.
	status, got := client.do("GET", "/v1/federation/rounds/http-real-001", nil)
	if status != 200 {
		t.Fatalf("GET round: status %d body %v", status, got)
	}
	roundArtifact, ok := got["artifact"].(map[string]any)
	if !ok {
		t.Fatalf("GET round has no artifact object: %v", got)
	}
	for _, key := range []string{"signature", "key_id", "signature_payload", "adapter_a", "vector", "digest"} {
		if !jsonEqual(t, roundArtifact[key], artifact[key]) {
			t.Errorf("GET round artifact[%q] differs from the published artifact", key)
		}
	}
	// Re-publishing is still rejected after the artifact is signed.
	if status, payload := client.do("POST", "/v1/federation/rounds/http-real-001/publish", nil); status != 409 {
		t.Errorf("re-publish: status %d body %v, want 409", status, payload)
	}
}

func TestHTTP2DArtifactKeySetWithoutAdapterA(t *testing.T) {
	// A key is configured but a 2D-style request omits adapter_a: the artifact
	// has the 10 base keys plus the 3 signature fields and no adapter_a.
	key := []byte("2d-key")
	coordinator, err := federation.NewCoordinatorWithOptions(federation.Options{ArtifactKey: key})
	if err != nil {
		t.Fatalf("NewCoordinatorWithOptions: %v", err)
	}
	client := newConfiguredClient(t, coordinator, serverConfig{metrics: newMetrics(), logger: discardLogger()})

	body := map[string]any{
		"round_id":      "2d-001",
		"participants":  []string{"c1", "c2"},
		"strategy":      "fedavg",
		"base_model":    "tiny-lora-v0",
		"dimension":     2,
		"adapter_shape": map[string]any{"a": []int{2, 2}, "b": []int{1, 2}},
	}
	status, created := client.do("POST", "/v1/federation/rounds", mustBody(t, body))
	if status != 201 {
		t.Fatalf("create 2D round: status %d body %v", status, created)
	}
	if _, ok := created["adapter_a"]; ok {
		t.Errorf("start response has adapter_a for a 2D round")
	}
	for index, vector := range [][]float64{{0.5, -0.25}, {1.5, 0.75}} {
		status, payload := client.do("POST", fmt.Sprintf("/v1/federation/rounds/2d-001/updates"), mustBody(t, map[string]any{
			"client_id": fmt.Sprintf("c%d", index+1), "vector": vector, "digest": httpDigest(t, vector),
		}))
		if status != 202 {
			t.Fatalf("submit 2D c%d: status %d body %v", index+1, status, payload)
		}
	}
	if status, payload := client.do("POST", "/v1/federation/rounds/2d-001/complete", nil); status != 200 {
		t.Fatalf("complete 2D: status %d body %v", status, payload)
	}
	status, published := client.do("POST", "/v1/federation/rounds/2d-001/publish", nil)
	if status != 200 {
		t.Fatalf("publish 2D: status %d body %v", status, published)
	}
	// The publish response is the artifact object itself.
	artifact := published
	if _, ok := artifact["adapter_a"]; ok {
		t.Errorf("2D artifact has adapter_a")
	}
	for _, key := range []string{"schema", "round_id", "strategy", "base_model", "dimension", "adapter_shape", "selected", "vector", "digest", "created_at", "signature", "key_id", "signature_payload"} {
		if _, ok := artifact[key]; !ok {
			t.Errorf("2D artifact missing key %q", key)
		}
	}
	if len(artifact) != 13 {
		t.Errorf("2D signed artifact has %d keys (%v), want 13", len(artifact), sortedKeysAny(artifact))
	}
	verifyArtifactSignatureInTest(t, artifact, key)
}

func TestHTTPRestartPersistsPublishedArtifact(t *testing.T) {
	dir := t.TempDir()
	key := []byte("http-restart-key")
	newCoordinator := func() (*federation.Coordinator, error) {
		return federation.NewCoordinatorWithOptions(federation.Options{StateDir: dir, ArtifactKey: key})
	}

	coordinator1, err := newCoordinator()
	if err != nil {
		t.Fatalf("first coordinator: %v", err)
	}
	server1, client1 := newConfiguredServer(t, coordinator1, serverConfig{metrics: newMetrics(), logger: discardLogger()})
	adapterA := httpAdapterA()
	vectors := [][]float64{httpVector(64, 0.1), httpVector(64, -0.1), httpVector(64, 0.2)}
	artifact1 := startPublishedRound(t, client1, "", "http-restart-001", adapterA, vectors)
	verifyArtifactSignatureInTest(t, artifact1, key)
	server1.Close()

	// Restart with the same state dir and key: the published round and its
	// signature survive, and re-publishing is still 409.
	coordinator2, err := newCoordinator()
	if err != nil {
		t.Fatalf("reload coordinator: %v", err)
	}
	server2, client2 := newConfiguredServer(t, coordinator2, serverConfig{metrics: newMetrics(), logger: discardLogger()})
	defer server2.Close()

	status, got := client2.do("GET", "/v1/federation/rounds/http-restart-001", nil)
	if status != 200 {
		t.Fatalf("GET round after restart: status %d body %v", status, got)
	}
	roundArtifact, ok := got["artifact"].(map[string]any)
	if !ok {
		t.Fatalf("GET round after restart has no artifact: %v", got)
	}
	for _, key := range []string{"signature", "key_id", "signature_payload", "adapter_a", "vector", "digest"} {
		if !jsonEqual(t, roundArtifact[key], artifact1[key]) {
			t.Errorf("GET round after restart artifact[%q] differs from before restart", key)
		}
	}
	if roundArtifact["adapter_shape"] == nil {
		t.Errorf("GET round after restart lost adapter_shape")
	}
	verifyArtifactSignatureInTest(t, roundArtifact, key)

	if status, payload := client2.do("POST", "/v1/federation/rounds/http-restart-001/publish", nil); status != 409 {
		t.Errorf("re-publish after restart: status %d body %v, want 409", status, payload)
	}
	// The metrics endpoint works after restart with a fresh in-memory counter set.
	status, metrics := client2.do("GET", "/v1/federation/metrics", nil)
	if status != 200 {
		t.Fatalf("GET metrics after restart: status %d body %v", status, metrics)
	}
	if metrics["rounds_started"] != float64(0) || metrics["rounds_published"] != float64(0) {
		t.Errorf("metrics after restart = %v, want in-memory counters reset", metrics)
	}
}

func TestHTTPDimensionMustMatchAdapterBProduct(t *testing.T) {
	client := newConfiguredClient(t, federation.NewCoordinator(), serverConfig{metrics: newMetrics(), logger: discardLogger()})
	body := mustBody(t, map[string]any{
		"round_id": "dim-http", "participants": []string{"c1", "c2"}, "strategy": "fedavg",
		"base_model": "b", "dimension": 32,
		"adapter_shape": map[string]any{"a": []int{4, 16}, "b": []int{16, 4}},
		"adapter_a":     httpAdapterA(),
	})
	if status, payload := client.do("POST", "/v1/federation/rounds", body); status != 400 {
		t.Errorf("dimension mismatch: status %d body %v, want 400", status, payload)
	}
	// The consistent 64-dim real path still works end to end.
	vectors := [][]float64{httpVector(64, 0.1), httpVector(64, -0.1), httpVector(64, 0.2)}
	artifact := startPublishedRound(t, client, "", "dim-http-ok", httpAdapterA(), vectors)
	if artifact["dimension"] != float64(64) {
		t.Errorf("published dimension = %v, want 64", artifact["dimension"])
	}
}

// ---------------------------------------------------------------------------
// TLS smoke (FL_TLS_CERT + FL_TLS_KEY -> ServeTLS)
// ---------------------------------------------------------------------------

func TestTLSSmoke(t *testing.T) {
	certPath, keyPath := writeSelfSignedCert(t)
	key := []byte("tls-signing-key")
	coordinator, err := federation.NewCoordinatorWithOptions(federation.Options{ArtifactKey: key})
	if err != nil {
		t.Fatalf("NewCoordinatorWithOptions: %v", err)
	}
	addr := fmt.Sprintf("127.0.0.1:%d", freeTCPPort(t))
	cfg := serverConfig{
		addr:        addr,
		authToken:   "tls-token",
		artifactKey: key,
		metrics:     newMetrics(),
		logger:      discardLogger(),
		tlsCert:     certPath,
		tlsKey:      keyPath,
		verbose:     false,
	}
	ctx, cancel := context.WithCancel(context.Background())
	defer cancel()
	serveErr := make(chan error, 1)
	go func() { serveErr <- serve(ctx, cfg, coordinator) }()

	client := &http.Client{
		Timeout: 5 * time.Second,
		Transport: &http.Transport{
			TLSClientConfig: &tls.Config{InsecureSkipVerify: true},
		},
	}
	base := "https://" + addr
	waitForHTTPS(t, base+"/health", client)

	status, payload, err := doTLS(client, base, "GET", "/v1/federation/status", nil, map[string]string{"Authorization": "Bearer tls-token"})
	if err != nil {
		t.Fatalf("GET status over TLS: %v", err)
	}
	if status != 200 || payload["status"] != "ok" {
		t.Errorf("GET status over TLS: status %d body %v", status, payload)
	}
	if status, payload, err := doTLS(client, base, "GET", "/v1/federation/status", nil, nil); err != nil || status != 401 {
		t.Errorf("GET status over TLS without token: status %d body %v err %v, want 401", status, payload, err)
	}

	adapterA := httpAdapterA()
	vectors := [][]float64{httpVector(64, 0.2), httpVector(64, -0.4), httpVector(64, 0.6)}
	artifact := startPublishedRound(t, &testClient{t: t, base: base, http: client}, "tls-token", "tls-001", adapterA, vectors)
	verifyArtifactSignatureInTest(t, artifact, key)

	// The metrics endpoint is reachable over TLS with auth.
	status, payload, err = doTLS(client, base, "GET", "/v1/federation/metrics", nil, map[string]string{"Authorization": "Bearer tls-token"})
	if err != nil || status != 200 {
		t.Errorf("GET metrics over TLS: status %d body %v err %v, want 200", status, payload, err)
	}

	cancel()
	client.CloseIdleConnections()
	select {
	case err := <-serveErr:
		if err != nil {
			t.Errorf("serve returned %v after shutdown, want nil", err)
		}
	case <-time.After(12 * time.Second):
		t.Errorf("serve did not shut down after context cancellation")
	}
}

// doTLS performs an HTTPS request and decodes the JSON body.
func doTLS(client *http.Client, base, method, path string, body []byte, headers map[string]string) (int, map[string]any, error) {
	var reader io.Reader
	if body != nil {
		reader = bytes.NewReader(body)
	}
	req, err := http.NewRequest(method, base+path, reader)
	if err != nil {
		return 0, nil, err
	}
	req.Header.Set("Content-Type", "application/json")
	for key, value := range headers {
		req.Header.Set(key, value)
	}
	resp, err := client.Do(req)
	if err != nil {
		return 0, nil, err
	}
	defer resp.Body.Close()
	raw, err := io.ReadAll(resp.Body)
	if err != nil {
		return 0, nil, err
	}
	var payload map[string]any
	if err := json.Unmarshal(raw, &payload); err != nil {
		return 0, nil, fmt.Errorf("invalid JSON %q: %w", raw, err)
	}
	return resp.StatusCode, payload, nil
}

// ---------------------------------------------------------------------------
// Request logging must not record bodies, headers, tokens, or vectors
// ---------------------------------------------------------------------------

func TestRequestLoggingHasNoSecrets(t *testing.T) {
	var logBuffer bytes.Buffer
	coordinator := federation.NewCoordinator()
	client := newConfiguredClient(t, coordinator, serverConfig{
		authToken: "super-secret-token",
		metrics:   newMetrics(),
		logger:    log.New(&logBuffer, "", 0),
	})
	authorize := map[string]string{"Authorization": "Bearer super-secret-token"}

	body := mustBody(t, map[string]any{
		"round_id": "log-round", "participants": []string{"c1", "c2"}, "strategy": "fedavg",
		"base_model": "b", "dimension": 2,
		"adapter_shape": map[string]any{"a": []int{2, 2}, "b": []int{1, 2}},
	})
	if status, payload := client.doHeaders("POST", "/v1/federation/rounds", body, authorize); status != 201 {
		t.Fatalf("create log-round: status %d body %v", status, payload)
	}
	vector := []float64{3.14159265358979, 2.718281828459045}
	if status, payload := client.doHeaders("POST", "/v1/federation/rounds/log-round/updates", mustBody(t, map[string]any{
		"client_id": "c1", "vector": vector, "digest": httpDigest(t, vector),
	}), authorize); status != 202 {
		t.Fatalf("submit log-round c1: status %d body %v", status, payload)
	}

	logs := logBuffer.String()
	for _, needle := range []string{"super-secret-token", "3.14159265358979", "2.718281828459045", "Authorization"} {
		if strings.Contains(logs, needle) {
			t.Errorf("request log leaks %q:\n%s", needle, logs)
		}
	}
	for _, needle := range []string{"log-round", "status=201", "status=202"} {
		if !strings.Contains(logs, needle) {
			t.Errorf("request log missing %q:\n%s", needle, logs)
		}
	}
}

// ---------------------------------------------------------------------------
// Configuration: TLS flags, defaults, and empty artifact key
// ---------------------------------------------------------------------------

func TestLoadConfigTLSAndEnv(t *testing.T) {
	t.Setenv("FL_TLS_CERT", "cert.pem")
	t.Setenv("FL_TLS_KEY", "")
	if _, err := loadConfig(); err == nil {
		t.Errorf("one-sided FL_TLS_CERT/FL_TLS_KEY accepted")
	}
	t.Setenv("FL_TLS_CERT", "")
	t.Setenv("FL_TLS_KEY", "key.pem")
	if _, err := loadConfig(); err == nil {
		t.Errorf("one-sided FL_TLS_KEY/FL_TLS_CERT accepted")
	}
	t.Setenv("FL_TLS_CERT", "cert.pem")
	t.Setenv("FL_TLS_KEY", "key.pem")
	cfg, err := loadConfig()
	if err != nil {
		t.Fatalf("loadConfig with both TLS files: %v", err)
	}
	if cfg.tlsCert != "cert.pem" || cfg.tlsKey != "key.pem" {
		t.Errorf("TLS paths = %q/%q, want cert.pem/key.pem", cfg.tlsCert, cfg.tlsKey)
	}

	t.Setenv("FL_ADDR", "127.0.0.1:9099")
	t.Setenv("FL_STATE_DIR", "/tmp/fl-state-test")
	t.Setenv("FL_AUTH_TOKEN", "tok")
	t.Setenv("FL_ARTIFACT_KEY", "secret")
	t.Setenv("FL_TLS_CERT", "")
	t.Setenv("FL_TLS_KEY", "")
	cfg, err = loadConfig()
	if err != nil {
		t.Fatalf("loadConfig: %v", err)
	}
	if cfg.addr != "127.0.0.1:9099" {
		t.Errorf("addr = %q, want 127.0.0.1:9099", cfg.addr)
	}
	if cfg.stateDir != "/tmp/fl-state-test" {
		t.Errorf("stateDir = %q, want /tmp/fl-state-test", cfg.stateDir)
	}
	if cfg.authToken != "tok" {
		t.Errorf("authToken = %q, want tok", cfg.authToken)
	}
	if string(cfg.artifactKey) != "secret" {
		t.Errorf("artifactKey = %q, want secret", cfg.artifactKey)
	}

	// An empty FL_ARTIFACT_KEY means unsigned artifacts.
	t.Setenv("FL_ARTIFACT_KEY", "")
	cfg, err = loadConfig()
	if err != nil {
		t.Fatalf("loadConfig with empty key: %v", err)
	}
	if cfg.artifactKey != nil {
		t.Errorf("artifactKey = %q for an empty FL_ARTIFACT_KEY, want nil", cfg.artifactKey)
	}
}
