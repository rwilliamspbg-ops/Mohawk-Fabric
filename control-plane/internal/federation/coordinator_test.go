package federation

import (
	"bytes"
	"crypto/hmac"
	"crypto/sha256"
	"encoding/base64"
	"encoding/binary"
	"encoding/hex"
	"encoding/json"
	"errors"
	"fmt"
	"math"
	"os"
	"path/filepath"
	"reflect"
	"strings"
	"sync"
	"testing"
	"time"

	"mohawk-fabric/control-plane/internal/flagg"
)

// referenceDigest recomputes the contract digest independently (sha256 over
// little-endian float64 bytes) so the Digest test is not self-referential.
func referenceDigest(vector []float64) string {
	sum := sha256.New()
	for _, value := range vector {
		var buf [8]byte
		binary.LittleEndian.PutUint64(buf[:], math.Float64bits(value))
		_, _ = sum.Write(buf[:])
	}
	return "sha256:" + hex.EncodeToString(sum.Sum(nil))
}

func referenceDigestBigEndian(vector []float64) string {
	sum := sha256.New()
	for _, value := range vector {
		var buf [8]byte
		binary.BigEndian.PutUint64(buf[:], math.Float64bits(value))
		_, _ = sum.Write(buf[:])
	}
	return "sha256:" + hex.EncodeToString(sum.Sum(nil))
}

func TestDigestMatchesLittleEndianFloat64(t *testing.T) {
	vector := []float64{0.1, -0.2, 3.5, math.Copysign(0, -1), 1e300, -2.5e-10}
	if got, want := Digest(vector), referenceDigest(vector); got != want {
		t.Fatalf("Digest(%v) = %s, want %s", vector, got, want)
	}
	if got := Digest(vector); got != referenceDigest(vector) {
		t.Fatalf("Digest not deterministic: %s != %s", got, referenceDigest(vector))
	}
	if big := referenceDigestBigEndian(vector); big == Digest(vector) {
		t.Fatal("Digest equals the big-endian encoding; little-endian ordering not exercised")
	}
	if got := Digest([]float64{1, 2, 3}); got != referenceDigest([]float64{1, 2, 3}) {
		t.Fatalf("Digest([1,2,3]) = %s, want %s", got, referenceDigest([]float64{1, 2, 3}))
	}
	// Empty vector digests the empty byte string.
	if got, want := Digest(nil), "sha256:"+hex.EncodeToString(func() []byte {
		h := sha256.Sum256(nil)
		return h[:]
	}()); got != want {
		t.Fatalf("Digest(nil) = %s, want %s", got, want)
	}
	// -0.0 and 0.0 have different float64 bit patterns and must digest
	// differently: the contract hashes the bytes, not the numeric value.
	if Digest([]float64{0}) == Digest([]float64{math.Copysign(0, -1)}) {
		t.Fatal("Digest did not distinguish +0.0 from -0.0")
	}
}

func mustStart(t *testing.T, coordinator *Coordinator, id string, participants []string, strategy Strategy, f, m, dimension int) *Round {
	t.Helper()
	round, err := coordinator.StartRound(StartRoundRequest{
		RoundID:      id,
		Participants: participants,
		Strategy:     string(strategy),
		BaseModel:    "tiny-lora-v0",
		Dimension:    dimension,
		F:            f,
		M:            m,
		// Keep the B shape consistent with the vector length: the flattened
		// adapter_shape.b product must equal dimension.
		AdapterShape: json.RawMessage(fmt.Sprintf(`{"a":[2,2],"b":[1,%d]}`, dimension)),
	})
	if err != nil {
		t.Fatalf("StartRound(%q): %v", id, err)
	}
	return round
}

func submitUpdate(t *testing.T, coordinator *Coordinator, roundID, clientID string, vector []float64) (*UpdateResult, error) {
	t.Helper()
	return coordinator.SubmitUpdate(roundID, SubmitUpdateRequest{
		ClientID: clientID,
		Vector:   append([]float64(nil), vector...),
		Digest:   Digest(vector),
	})
}

func submitBadDigest(t *testing.T, coordinator *Coordinator, roundID, clientID string, vector []float64) (*UpdateResult, error) {
	t.Helper()
	return coordinator.SubmitUpdate(roundID, SubmitUpdateRequest{
		ClientID: clientID,
		Vector:   append([]float64(nil), vector...),
		Digest:   "sha256:" + strings.Repeat("0", 64),
	})
}

func assertAPIError(t *testing.T, err error, status int, code string) *APIError {
	t.Helper()
	if err == nil {
		t.Fatalf("expected error status=%d code=%s, got nil", status, code)
	}
	apiErr, ok := err.(*APIError)
	if !ok {
		t.Fatalf("error type %T (%v), want *APIError", err, err)
	}
	if apiErr.Status != status {
		t.Errorf("status = %d, want %d (code %s)", apiErr.Status, status, apiErr.Code)
	}
	if apiErr.Code != code {
		t.Errorf("code = %q, want %q (status %d)", apiErr.Code, code, apiErr.Status)
	}
	if apiErr.Message == "" {
		t.Error("error message must not be empty")
	}
	return apiErr
}

func TestStartRoundValidation(t *testing.T) {
	tests := []struct {
		name       string
		req        StartRoundRequest
		wantStatus int
		wantCode   string
	}{
		{
			name:       "empty round id",
			req:        StartRoundRequest{Participants: []string{"c1", "c2"}, Strategy: "fedavg", BaseModel: "b", Dimension: 2},
			wantStatus: 400,
			wantCode:   CodeInvalidRequest,
		},
		{
			name:       "empty participants",
			req:        StartRoundRequest{RoundID: "r", Participants: nil, Strategy: "fedavg", BaseModel: "b", Dimension: 2},
			wantStatus: 400,
			wantCode:   CodeInvalidParticipants,
		},
		{
			name:       "single participant",
			req:        StartRoundRequest{RoundID: "r", Participants: []string{"c1"}, Strategy: "fedavg", BaseModel: "b", Dimension: 2},
			wantStatus: 400,
			wantCode:   CodeInvalidParticipants,
		},
		{
			name:       "six participants",
			req:        StartRoundRequest{RoundID: "r", Participants: []string{"c1", "c2", "c3", "c4", "c5", "c6"}, Strategy: "fedavg", BaseModel: "b", Dimension: 2},
			wantStatus: 400,
			wantCode:   CodeInvalidParticipants,
		},
		{
			name:       "duplicate participants",
			req:        StartRoundRequest{RoundID: "r", Participants: []string{"c1", "c2", "c1"}, Strategy: "fedavg", BaseModel: "b", Dimension: 2},
			wantStatus: 400,
			wantCode:   CodeInvalidParticipants,
		},
		{
			name:       "empty participant id",
			req:        StartRoundRequest{RoundID: "r", Participants: []string{"c1", ""}, Strategy: "fedavg", BaseModel: "b", Dimension: 2},
			wantStatus: 400,
			wantCode:   CodeInvalidParticipants,
		},
		{
			name:       "invalid strategy",
			req:        StartRoundRequest{RoundID: "r", Participants: []string{"c1", "c2"}, Strategy: "bogus", BaseModel: "b", Dimension: 2},
			wantStatus: 400,
			wantCode:   CodeInvalidStrategy,
		},
		{
			name:       "zero dimension",
			req:        StartRoundRequest{RoundID: "r", Participants: []string{"c1", "c2"}, Strategy: "fedavg", BaseModel: "b", Dimension: 0},
			wantStatus: 400,
			wantCode:   CodeInvalidParameters,
		},
		{
			name:       "negative dimension",
			req:        StartRoundRequest{RoundID: "r", Participants: []string{"c1", "c2"}, Strategy: "fedavg", BaseModel: "b", Dimension: -1},
			wantStatus: 400,
			wantCode:   CodeInvalidParameters,
		},
		{
			name:       "negative f",
			req:        StartRoundRequest{RoundID: "r", Participants: []string{"c1", "c2"}, Strategy: "median", BaseModel: "b", Dimension: 2, F: -1},
			wantStatus: 400,
			wantCode:   CodeInvalidParameters,
		},
		{
			name:       "negative m",
			req:        StartRoundRequest{RoundID: "r", Participants: []string{"c1", "c2", "c3"}, Strategy: "multikrum", BaseModel: "b", Dimension: 2, M: -1},
			wantStatus: 400,
			wantCode:   CodeInvalidParameters,
		},
		{
			name:       "m exceeds participants",
			req:        StartRoundRequest{RoundID: "r", Participants: []string{"c1", "c2", "c3"}, Strategy: "multikrum", BaseModel: "b", Dimension: 2, M: 4},
			wantStatus: 400,
			wantCode:   CodeInvalidParameters,
		},
		{
			name:       "empty base model",
			req:        StartRoundRequest{RoundID: "r", Participants: []string{"c1", "c2"}, Strategy: "fedavg", BaseModel: " ", Dimension: 2},
			wantStatus: 400,
			wantCode:   CodeInvalidRequest,
		},
		{
			name:       "adapter shape is not an object",
			req:        StartRoundRequest{RoundID: "r", Participants: []string{"c1", "c2"}, Strategy: "fedavg", BaseModel: "b", Dimension: 2, AdapterShape: json.RawMessage(`[2,2]`)},
			wantStatus: 400,
			wantCode:   CodeInvalidRequest,
		},
		{
			name: "duplicate round id",
			req:  StartRoundRequest{RoundID: "dup", Participants: []string{"c1", "c2"}, Strategy: "fedavg", BaseModel: "b", Dimension: 2},
		},
	}

	coordinator := NewCoordinator()
	if _, err := coordinator.StartRound(StartRoundRequest{
		RoundID: "dup", Participants: []string{"c1", "c2"}, Strategy: "fedavg", BaseModel: "b", Dimension: 2,
	}); err != nil {
		t.Fatalf("setup round: %v", err)
	}

	for _, tt := range tests {
		t.Run(tt.name, func(t *testing.T) {
			if tt.name == "duplicate round id" {
				_, err := coordinator.StartRound(tt.req)
				assertAPIError(t, err, 409, CodeDuplicateRoundID)
				return
			}
			_, err := coordinator.StartRound(tt.req)
			assertAPIError(t, err, tt.wantStatus, tt.wantCode)
		})
	}
}

func TestStartRoundSuccess(t *testing.T) {
	coordinator := NewCoordinator()
	round := mustStart(t, coordinator, "fl-001", []string{"c3", "c1", "c2"}, StrategyFedAvg, 0, 0, 2)
	if round.Status != StatusPlanned {
		t.Errorf("status = %q, want planned", round.Status)
	}
	if round.RoundID != "fl-001" || round.Dimension != 2 || round.F != 0 || round.M != 0 {
		t.Errorf("unexpected round metadata: %+v", round)
	}
	if round.BaseModel != "tiny-lora-v0" {
		t.Errorf("base_model = %q", round.BaseModel)
	}
	got := make([]string, len(round.Participants))
	for i, p := range round.Participants {
		got[i] = p.ClientID
	}
	if !reflect.DeepEqual(got, []string{"c3", "c1", "c2"}) {
		t.Errorf("participants = %v, want request order preserved", got)
	}
	if string(round.AdapterShape) != `{"a":[2,2],"b":[1,2]}` {
		t.Errorf("adapter_shape = %s, want the echoed object", round.AdapterShape)
	}
	if round.Accepted != 0 || round.Expected != 3 {
		t.Errorf("accepted/expected = %d/%d, want 0/3", round.Accepted, round.Expected)
	}
	if round.Aggregate != nil || round.Digest != "" || round.Artifact != nil {
		t.Errorf("planned round should not carry an aggregate or artifact: %+v", round)
	}
}

func TestSubmitUpdateValidation(t *testing.T) {
	newRound := func(t *testing.T, id string, strategy Strategy, dimension int) *Coordinator {
		t.Helper()
		coordinator := NewCoordinator()
		mustStart(t, coordinator, id, []string{"c1", "c2", "c3"}, strategy, 0, 0, dimension)
		return coordinator
	}

	t.Run("unknown participant is 409 and does not fail the round", func(t *testing.T) {
		coordinator := newRound(t, "r", StrategyFedAvg, 2)
		_, err := coordinator.SubmitUpdate("r", SubmitUpdateRequest{
			ClientID: "cX", Vector: []float64{1, 2}, Digest: Digest([]float64{1, 2}),
		})
		assertAPIError(t, err, 409, CodeUnknownParticipant)
		round, err := coordinator.GetRound("r")
		if err != nil {
			t.Fatalf("GetRound: %v", err)
		}
		if round.Status != StatusPlanned || round.Accepted != 0 {
			t.Errorf("round = %s accepted=%d, want planned/0", round.Status, round.Accepted)
		}
	})

	t.Run("duplicate client is 409 and does not fail the round", func(t *testing.T) {
		coordinator := newRound(t, "r", StrategyFedAvg, 2)
		if _, err := submitUpdate(t, coordinator, "r", "c1", []float64{1, 2}); err != nil {
			t.Fatalf("first update: %v", err)
		}
		_, err := submitUpdate(t, coordinator, "r", "c1", []float64{3, 4})
		assertAPIError(t, err, 409, CodeDuplicateClient)
		round, _ := coordinator.GetRound("r")
		if round.Status != StatusRunning || round.Accepted != 1 {
			t.Errorf("round = %s accepted=%d, want running/1", round.Status, round.Accepted)
		}
	})

	t.Run("dimension mismatch is 422 and fails the round", func(t *testing.T) {
		coordinator := newRound(t, "r", StrategyFedAvg, 2)
		_, err := coordinator.SubmitUpdate("r", SubmitUpdateRequest{
			ClientID: "c2", Vector: []float64{1, 2, 3}, Digest: Digest([]float64{1, 2, 3}),
		})
		assertAPIError(t, err, 422, CodeDimensionMismatch)
		round, _ := coordinator.GetRound("r")
		if round.Status != StatusFailed || round.Error == "" {
			t.Errorf("round = %s error=%q, want failed with an error message", round.Status, round.Error)
		}
		if round.Artifact != nil || round.Aggregate != nil {
			t.Error("failed round must not publish an aggregate or artifact")
		}
	})

	t.Run("NaN is 422 and fails the round", func(t *testing.T) {
		coordinator := newRound(t, "r", StrategyFedAvg, 2)
		_, err := coordinator.SubmitUpdate("r", SubmitUpdateRequest{
			ClientID: "c1", Vector: []float64{math.NaN(), 1}, Digest: Digest([]float64{math.NaN(), 1}),
		})
		assertAPIError(t, err, 422, CodeNonFiniteValue)
		round, _ := coordinator.GetRound("r")
		if round.Status != StatusFailed {
			t.Errorf("status = %q, want failed", round.Status)
		}
	})

	t.Run("+Inf and -Inf are 422 and fail the round", func(t *testing.T) {
		for i, value := range []float64{math.Inf(1), math.Inf(-1)} {
			coordinator := newRound(t, "r", StrategyMedian, 2)
			vector := []float64{1, 2}
			vector[i%2] = value
			_, err := coordinator.SubmitUpdate("r", SubmitUpdateRequest{
				ClientID: "c1", Vector: vector, Digest: Digest(vector),
			})
			assertAPIError(t, err, 422, CodeNonFiniteValue)
			round, _ := coordinator.GetRound("r")
			if round.Status != StatusFailed {
				t.Errorf("value %v: status = %q, want failed", value, round.Status)
			}
		}
	})

	t.Run("digest mismatch is 409 and fails the round", func(t *testing.T) {
		coordinator := newRound(t, "r", StrategyFedAvg, 2)
		_, err := submitBadDigest(t, coordinator, "r", "c1", []float64{1, 2})
		assertAPIError(t, err, 409, CodeDigestMismatch)
		round, _ := coordinator.GetRound("r")
		if round.Status != StatusFailed {
			t.Errorf("status = %q, want failed", round.Status)
		}
		if round.Artifact != nil {
			t.Error("failed round must not have an artifact")
		}
	})

	t.Run("missing digest is 400 invalid_request", func(t *testing.T) {
		coordinator := newRound(t, "r", StrategyFedAvg, 2)
		_, err := coordinator.SubmitUpdate("r", SubmitUpdateRequest{ClientID: "c1", Vector: []float64{1, 2}})
		assertAPIError(t, err, 400, CodeInvalidRequest)
	})

	t.Run("updates after completion are rejected", func(t *testing.T) {
		coordinator := newRound(t, "r", StrategyFedAvg, 2)
		for _, client := range []string{"c1", "c2", "c3"} {
			if _, err := submitUpdate(t, coordinator, "r", client, []float64{1, 1}); err != nil {
				t.Fatalf("update %s: %v", client, err)
			}
		}
		if _, err := coordinator.CompleteRound("r"); err != nil {
			t.Fatalf("complete: %v", err)
		}
		_, err := submitUpdate(t, coordinator, "r", "c1", []float64{9, 9})
		assertAPIError(t, err, 409, CodeInvalidState)
		round, _ := coordinator.GetRound("r")
		if round.Status != StatusAggregated {
			t.Errorf("status = %q, want aggregated", round.Status)
		}
	})

	t.Run("updates on a failed round are rejected", func(t *testing.T) {
		coordinator := newRound(t, "r", StrategyFedAvg, 2)
		if _, err := submitBadDigest(t, coordinator, "r", "c1", []float64{1, 2}); err == nil {
			t.Fatal("expected digest mismatch")
		}
		_, err := submitUpdate(t, coordinator, "r", "c2", []float64{3, 4})
		assertAPIError(t, err, 409, CodeInvalidState)
	})
}

func TestFedAvg(t *testing.T) {
	coordinator := NewCoordinator()
	mustStart(t, coordinator, "r", []string{"c1", "c2", "c3"}, StrategyFedAvg, 0, 0, 2)
	vectors := map[string][]float64{
		"c1": {1, 2},
		"c2": {3, 4},
		"c3": {5, 6},
	}
	for _, client := range []string{"c1", "c2", "c3"} {
		result, err := submitUpdate(t, coordinator, "r", client, vectors[client])
		if err != nil {
			t.Fatalf("update %s: %v", client, err)
		}
		if result.Status != StatusRunning || result.Accepted != map[string]int{"c1": 1, "c2": 2, "c3": 3}[client] {
			t.Errorf("update %s result = %+v", client, result)
		}
	}
	round, err := coordinator.CompleteRound("r")
	if err != nil {
		t.Fatalf("complete: %v", err)
	}
	if round.Status != StatusAggregated {
		t.Errorf("status = %q, want aggregated", round.Status)
	}
	if !reflect.DeepEqual(round.Aggregate, []float64{3, 4}) {
		t.Errorf("aggregate = %v, want [3 4]", round.Aggregate)
	}
	if !reflect.DeepEqual(round.Selected, []int{0, 1, 2}) {
		t.Errorf("selected = %v, want [0 1 2]", round.Selected)
	}
	if round.Digest != referenceDigest([]float64{3, 4}) {
		t.Errorf("digest = %s, want %s", round.Digest, referenceDigest([]float64{3, 4}))
	}
	if round.Accepted != 3 || round.Expected != 3 {
		t.Errorf("accepted/expected = %d/%d", round.Accepted, round.Expected)
	}
}

func TestMedian(t *testing.T) {
	t.Run("odd count with outlier", func(t *testing.T) {
		coordinator := NewCoordinator()
		mustStart(t, coordinator, "r", []string{"c1", "c2", "c3"}, StrategyMedian, 0, 0, 2)
		vectors := map[string][]float64{
			"c1": {1, 10},
			"c2": {2, 20},
			"c3": {1000, 10000},
		}
		for _, client := range []string{"c1", "c2", "c3"} {
			if _, err := submitUpdate(t, coordinator, "r", client, vectors[client]); err != nil {
				t.Fatalf("update %s: %v", client, err)
			}
		}
		round, err := coordinator.CompleteRound("r")
		if err != nil {
			t.Fatalf("complete: %v", err)
		}
		if !reflect.DeepEqual(round.Aggregate, []float64{2, 20}) {
			t.Errorf("aggregate = %v, want [2 20] (outlier excluded by coordinate median)", round.Aggregate)
		}
		if !reflect.DeepEqual(round.Selected, []int{0, 1, 2}) {
			t.Errorf("selected = %v, want all indices for median", round.Selected)
		}
	})

	t.Run("even count averages middle two", func(t *testing.T) {
		coordinator := NewCoordinator()
		mustStart(t, coordinator, "r", []string{"c1", "c2", "c3", "c4"}, StrategyMedian, 0, 0, 1)
		vectors := [][]float64{{0}, {10}, {20}, {30}}
		for i, client := range []string{"c1", "c2", "c3", "c4"} {
			if _, err := submitUpdate(t, coordinator, "r", client, vectors[i]); err != nil {
				t.Fatalf("update %s: %v", client, err)
			}
		}
		round, err := coordinator.CompleteRound("r")
		if err != nil {
			t.Fatalf("complete: %v", err)
		}
		if !reflect.DeepEqual(round.Aggregate, []float64{15}) {
			t.Errorf("aggregate = %v, want [15] (average of 10 and 20)", round.Aggregate)
		}
	})

	t.Run("f is ignored by median", func(t *testing.T) {
		coordinator := NewCoordinator()
		mustStart(t, coordinator, "r", []string{"c1", "c2", "c3"}, StrategyMedian, 2, 0, 1)
		for i, client := range []string{"c1", "c2", "c3"} {
			if _, err := submitUpdate(t, coordinator, "r", client, []float64{float64(i + 1)}); err != nil {
				t.Fatalf("update %s: %v", client, err)
			}
		}
		round, err := coordinator.CompleteRound("r")
		if err != nil {
			t.Fatalf("complete: %v", err)
		}
		if !reflect.DeepEqual(round.Aggregate, []float64{2}) {
			t.Errorf("aggregate = %v, want [2]", round.Aggregate)
		}
	})
}

func TestTrimmedMean(t *testing.T) {
	t.Run("drops f lowest and f highest per coordinate", func(t *testing.T) {
		coordinator := NewCoordinator()
		mustStart(t, coordinator, "r", []string{"c1", "c2", "c3", "c4", "c5"}, StrategyTrimmedMean, 2, 0, 2)
		vectors := [][]float64{{1, 10}, {2, 20}, {3, 30}, {4, 40}, {5, 50}}
		for i, client := range []string{"c1", "c2", "c3", "c4", "c5"} {
			if _, err := submitUpdate(t, coordinator, "r", client, vectors[i]); err != nil {
				t.Fatalf("update %s: %v", client, err)
			}
		}
		round, err := coordinator.CompleteRound("r")
		if err != nil {
			t.Fatalf("complete: %v", err)
		}
		if !reflect.DeepEqual(round.Aggregate, []float64{3, 30}) {
			t.Errorf("aggregate = %v, want [3 30] (middle three per coordinate)", round.Aggregate)
		}
		// Contract default for non-MultiKrum strategies is all indices;
		// trimmed_mean may report retained indices, but all is allowed.
		if !reflect.DeepEqual(round.Selected, []int{0, 1, 2, 3, 4}) {
			t.Errorf("selected = %v, want all indices", round.Selected)
		}
	})

	t.Run("n must be at least 2f+1", func(t *testing.T) {
		coordinator := NewCoordinator()
		mustStart(t, coordinator, "r", []string{"c1", "c2", "c3"}, StrategyTrimmedMean, 2, 0, 1)
		for i, client := range []string{"c1", "c2", "c3"} {
			if _, err := submitUpdate(t, coordinator, "r", client, []float64{float64(i + 1)}); err != nil {
				t.Fatalf("update %s: %v", client, err)
			}
		}
		_, err := coordinator.CompleteRound("r")
		assertAPIError(t, err, 422, CodeInvalidParameters)
		round, _ := coordinator.GetRound("r")
		if round.Status != StatusFailed {
			t.Errorf("status = %q, want failed", round.Status)
		}
	})
}

func TestMultiKrum(t *testing.T) {
	newFiveClientRound := func(t *testing.T, f, m int) *Coordinator {
		t.Helper()
		coordinator := NewCoordinator()
		mustStart(t, coordinator, "r", []string{"c1", "c2", "c3", "c4", "c5"}, StrategyMultiKrum, f, m, 2)
		return coordinator
	}

	t.Run("n=5 f=1 default m selects two and excludes an extreme outlier", func(t *testing.T) {
		coordinator := newFiveClientRound(t, 1, 0)
		good := map[string][]float64{
			"c1": {1.0, 0.0},
			"c2": {1.1, 0.1},
			"c3": {0.9, -0.1},
			"c4": {1.05, 0.05},
		}
		for _, client := range []string{"c1", "c2", "c3", "c4"} {
			if _, err := submitUpdate(t, coordinator, "r", client, good[client]); err != nil {
				t.Fatalf("update %s: %v", client, err)
			}
		}
		// Index 4 in participant order is the outlier.
		if _, err := submitUpdate(t, coordinator, "r", "c5", []float64{1000, 1000}); err != nil {
			t.Fatalf("update c5: %v", err)
		}
		round, err := coordinator.CompleteRound("r")
		if err != nil {
			t.Fatalf("complete: %v", err)
		}
		if len(round.Selected) != 2 {
			t.Fatalf("selected = %v, want 2 indices (default m=n-f-2)", round.Selected)
		}
		if containsInt(round.Selected, 4) {
			t.Errorf("selected = %v, want outlier index 4 excluded", round.Selected)
		}
		if !reflect.DeepEqual(round.Selected, sortInts(round.Selected)) {
			t.Errorf("selected = %v, want ascending participant order", round.Selected)
		}
		goodMean := make([]float64, 2)
		for _, client := range []string{"c1", "c2", "c3", "c4"} {
			for j := 0; j < 2; j++ {
				goodMean[j] += good[client][j]
			}
		}
		for j := range goodMean {
			goodMean[j] /= 4
		}
		for j := range goodMean {
			if math.Abs(round.Aggregate[j]-goodMean[j]) > 0.5 {
				t.Errorf("aggregate[%d] = %v, far from good mean %v", j, round.Aggregate[j], goodMean)
			}
		}
		if round.Digest != referenceDigest(round.Aggregate) {
			t.Errorf("digest = %s, want digest of aggregate %v", round.Digest, round.Aggregate)
		}
	})

	t.Run("explicit m=3 selects three good updates", func(t *testing.T) {
		coordinator := newFiveClientRound(t, 1, 3)
		good := map[string][]float64{
			"c1": {1.0, 0.0},
			"c2": {1.1, 0.1},
			"c3": {0.9, -0.1},
			"c4": {1.05, 0.05},
		}
		for _, client := range []string{"c1", "c2", "c3", "c4"} {
			if _, err := submitUpdate(t, coordinator, "r", client, good[client]); err != nil {
				t.Fatalf("update %s: %v", client, err)
			}
		}
		if _, err := submitUpdate(t, coordinator, "r", "c5", []float64{1000, 1000}); err != nil {
			t.Fatalf("update c5: %v", err)
		}
		round, err := coordinator.CompleteRound("r")
		if err != nil {
			t.Fatalf("complete: %v", err)
		}
		if len(round.Selected) != 3 {
			t.Errorf("selected = %v, want 3 indices", round.Selected)
		}
		if containsInt(round.Selected, 4) {
			t.Errorf("selected = %v, want outlier excluded", round.Selected)
		}
	})

	t.Run("requires n > 2f+2", func(t *testing.T) {
		coordinator := NewCoordinator()
		mustStart(t, coordinator, "r", []string{"c1", "c2", "c3"}, StrategyMultiKrum, 1, 0, 2)
		for i, client := range []string{"c1", "c2", "c3"} {
			if _, err := submitUpdate(t, coordinator, "r", client, []float64{float64(i + 1), float64(i + 2)}); err != nil {
				t.Fatalf("update %s: %v", client, err)
			}
		}
		_, err := coordinator.CompleteRound("r")
		assertAPIError(t, err, 422, CodeInvalidMultikrum)
		round, _ := coordinator.GetRound("r")
		if round.Status != StatusFailed {
			t.Errorf("status = %q, want failed", round.Status)
		}
	})

	t.Run("m greater than n-f is rejected", func(t *testing.T) {
		coordinator := newFiveClientRound(t, 1, 5) // n-f = 4
		for i, client := range []string{"c1", "c2", "c3", "c4", "c5"} {
			if _, err := submitUpdate(t, coordinator, "r", client, []float64{float64(i + 1), float64(i + 2)}); err != nil {
				t.Fatalf("update %s: %v", client, err)
			}
		}
		_, err := coordinator.CompleteRound("r")
		assertAPIError(t, err, 422, CodeInvalidMultikrum)
		round, _ := coordinator.GetRound("r")
		if round.Status != StatusFailed {
			t.Errorf("status = %q, want failed", round.Status)
		}
	})

	t.Run("uses flagg.MultiKrumAggregate for selection and mean", func(t *testing.T) {
		coordinator := newFiveClientRound(t, 1, 0)
		vectors := [][]float64{{1.0, 0.0}, {1.1, 0.1}, {0.9, -0.1}, {1.05, 0.05}, {1000, 1000}}
		for i, client := range []string{"c1", "c2", "c3", "c4", "c5"} {
			if _, err := submitUpdate(t, coordinator, "r", client, vectors[i]); err != nil {
				t.Fatalf("update %s: %v", client, err)
			}
		}
		round, err := coordinator.CompleteRound("r")
		if err != nil {
			t.Fatalf("complete: %v", err)
		}
		flaggMean, flaggSelected, _, err := flagg.MultiKrumAggregate(vectors, 1, 0)
		if err != nil {
			t.Fatalf("flagg.MultiKrumAggregate: %v", err)
		}
		if !equalIntSet(round.Selected, flaggSelected) {
			t.Errorf("selected = %v, flagg selected = %v", round.Selected, flaggSelected)
		}
		if !reflect.DeepEqual(round.Aggregate, flaggMean) {
			t.Errorf("aggregate = %v, flagg mean = %v", round.Aggregate, flaggMean)
		}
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

func equalIntSet(a, b []int) bool {
	if len(a) != len(b) {
		return false
	}
	seen := make(map[int]int, len(a))
	for _, value := range a {
		seen[value]++
	}
	for _, value := range b {
		if seen[value] == 0 {
			return false
		}
		seen[value]--
	}
	return true
}

func sortInts(values []int) []int {
	cloned := append([]int(nil), values...)
	for i := 1; i < len(cloned); i++ {
		for j := i; j > 0 && cloned[j] < cloned[j-1]; j-- {
			cloned[j], cloned[j-1] = cloned[j-1], cloned[j]
		}
	}
	return cloned
}

func TestCompleteMissingUpdates(t *testing.T) {
	t.Run("missing one participant", func(t *testing.T) {
		coordinator := NewCoordinator()
		mustStart(t, coordinator, "r", []string{"c1", "c2", "c3"}, StrategyFedAvg, 0, 0, 2)
		if _, err := submitUpdate(t, coordinator, "r", "c1", []float64{1, 2}); err != nil {
			t.Fatalf("update c1: %v", err)
		}
		if _, err := submitUpdate(t, coordinator, "r", "c2", []float64{3, 4}); err != nil {
			t.Fatalf("update c2: %v", err)
		}
		_, err := coordinator.CompleteRound("r")
		assertAPIError(t, err, 409, CodeMissingUpdates)
		round, _ := coordinator.GetRound("r")
		if round.Status != StatusFailed {
			t.Errorf("status = %q, want failed", round.Status)
		}
		if !strings.Contains(round.Error, "c3") {
			t.Errorf("error = %q, want it to name the missing client c3", round.Error)
		}
		if round.Artifact != nil || round.Aggregate != nil {
			t.Error("failed round must not have an aggregate or artifact")
		}
	})

	t.Run("no updates at all", func(t *testing.T) {
		coordinator := NewCoordinator()
		mustStart(t, coordinator, "r", []string{"c1", "c2"}, StrategyFedAvg, 0, 0, 1)
		_, err := coordinator.CompleteRound("r")
		assertAPIError(t, err, 409, CodeMissingUpdates)
		round, _ := coordinator.GetRound("r")
		if round.Status != StatusFailed {
			t.Errorf("status = %q, want failed", round.Status)
		}
	})

	t.Run("completing twice is a conflict", func(t *testing.T) {
		coordinator := NewCoordinator()
		mustStart(t, coordinator, "r", []string{"c1", "c2"}, StrategyFedAvg, 0, 0, 2)
		for _, client := range []string{"c1", "c2"} {
			if _, err := submitUpdate(t, coordinator, "r", client, []float64{1, 2}); err != nil {
				t.Fatalf("update %s: %v", client, err)
			}
		}
		if _, err := coordinator.CompleteRound("r"); err != nil {
			t.Fatalf("complete: %v", err)
		}
		_, err := coordinator.CompleteRound("r")
		assertAPIError(t, err, 409, CodeInvalidState)
		round, _ := coordinator.GetRound("r")
		if round.Status != StatusAggregated {
			t.Errorf("status = %q, want aggregated", round.Status)
		}
	})
}

func TestNonFiniteAggregateFailsClosed(t *testing.T) {
	coordinator := NewCoordinator()
	mustStart(t, coordinator, "r", []string{"c1", "c2"}, StrategyFedAvg, 0, 0, 1)
	// Each update is finite, but the sum overflows float64, so the aggregate
	// must be rejected with 422 and the round failed rather than published.
	for _, client := range []string{"c1", "c2"} {
		vector := []float64{math.MaxFloat64}
		if _, err := submitUpdate(t, coordinator, "r", client, vector); err != nil {
			t.Fatalf("update %s: %v", client, err)
		}
	}
	_, err := coordinator.CompleteRound("r")
	assertAPIError(t, err, 422, CodeNonFiniteAggregate)
	round, _ := coordinator.GetRound("r")
	if round.Status != StatusFailed {
		t.Errorf("status = %q, want failed", round.Status)
	}
	if round.Artifact != nil {
		t.Error("non-finite aggregate must not produce an artifact")
	}
}

func TestPublishLifecycle(t *testing.T) {
	newAggregatedRound := func(t *testing.T) (*Coordinator, *Round) {
		t.Helper()
		coordinator := NewCoordinator()
		mustStart(t, coordinator, "r", []string{"c1", "c2", "c3"}, StrategyFedAvg, 0, 0, 2)
		vectors := map[string][]float64{"c1": {0.5, -0.5}, "c2": {1.5, 0.5}, "c3": {-0.5, 1.0}}
		for _, client := range []string{"c1", "c2", "c3"} {
			if _, err := submitUpdate(t, coordinator, "r", client, vectors[client]); err != nil {
				t.Fatalf("update %s: %v", client, err)
			}
		}
		round, err := coordinator.CompleteRound("r")
		if err != nil {
			t.Fatalf("complete: %v", err)
		}
		return coordinator, round
	}

	t.Run("publish before complete is rejected", func(t *testing.T) {
		coordinator := NewCoordinator()
		mustStart(t, coordinator, "r", []string{"c1", "c2"}, StrategyFedAvg, 0, 0, 1)
		_, err := coordinator.PublishRound("r")
		assertAPIError(t, err, 409, CodeInvalidState)
	})

	t.Run("publish succeeds and builds the artifact", func(t *testing.T) {
		coordinator, round := newAggregatedRound(t)
		artifact, err := coordinator.PublishRound("r")
		if err != nil {
			t.Fatalf("publish: %v", err)
		}
		if artifact.Schema != SchemaAdapter {
			t.Errorf("schema = %q, want %q", artifact.Schema, SchemaAdapter)
		}
		if artifact.RoundID != "r" || artifact.Strategy != StrategyFedAvg || artifact.BaseModel != "tiny-lora-v0" || artifact.Dimension != 2 {
			t.Errorf("unexpected artifact metadata: %+v", artifact)
		}
		if !reflect.DeepEqual(artifact.Vector, round.Aggregate) {
			t.Errorf("artifact vector = %v, want aggregate %v", artifact.Vector, round.Aggregate)
		}
		if artifact.Digest != round.Digest || artifact.Digest != referenceDigest(artifact.Vector) {
			t.Errorf("artifact digest = %s, want %s", artifact.Digest, round.Digest)
		}
		if !reflect.DeepEqual(artifact.Selected, []int{0, 1, 2}) {
			t.Errorf("artifact selected = %v, want [0 1 2]", artifact.Selected)
		}
		if string(artifact.AdapterShape) != `{"a":[2,2],"b":[1,2]}` {
			t.Errorf("artifact adapter_shape = %s", artifact.AdapterShape)
		}
		if artifact.CreatedAt.IsZero() {
			t.Error("artifact created_at must be set")
		}
		published, err := coordinator.GetRound("r")
		if err != nil {
			t.Fatalf("GetRound: %v", err)
		}
		if published.Status != StatusPublished {
			t.Errorf("status = %q, want published", published.Status)
		}
		if published.Artifact == nil || !reflect.DeepEqual(published.Artifact.Vector, artifact.Vector) {
			t.Error("round does not expose the published artifact")
		}
	})

	t.Run("publishing twice is 409", func(t *testing.T) {
		coordinator, _ := newAggregatedRound(t)
		if _, err := coordinator.PublishRound("r"); err != nil {
			t.Fatalf("first publish: %v", err)
		}
		_, err := coordinator.PublishRound("r")
		assertAPIError(t, err, 409, CodeAlreadyPublished)
	})

	t.Run("publish after failure is 409", func(t *testing.T) {
		coordinator := NewCoordinator()
		mustStart(t, coordinator, "r", []string{"c1", "c2", "c3"}, StrategyFedAvg, 0, 0, 1)
		if _, err := submitBadDigest(t, coordinator, "r", "c1", []float64{1}); err == nil {
			t.Fatal("expected digest mismatch")
		}
		_, err := coordinator.PublishRound("r")
		assertAPIError(t, err, 409, CodeInvalidState)
	})
}

func TestGetRound(t *testing.T) {
	coordinator := NewCoordinator()
	mustStart(t, coordinator, "r", []string{"c1", "c2", "c3"}, StrategyFedAvg, 0, 0, 2)

	if _, err := coordinator.GetRound("missing"); err == nil {
		t.Fatal("GetRound(missing) = nil error, want 404")
	} else {
		assertAPIError(t, err, 404, CodeRoundNotFound)
	}

	planned, err := coordinator.GetRound("r")
	if err != nil {
		t.Fatalf("GetRound: %v", err)
	}
	if planned.Status != StatusPlanned || planned.Accepted != 0 || planned.Expected != 3 {
		t.Errorf("planned round = %+v", planned)
	}
	if planned.Aggregate != nil || planned.Digest != "" || planned.Artifact != nil || planned.Selected != nil {
		t.Errorf("planned round should not carry aggregate/digest/artifact/selected: %+v", planned)
	}

	if _, err := submitUpdate(t, coordinator, "r", "c1", []float64{0.123456789, -0.987654321}); err != nil {
		t.Fatalf("update: %v", err)
	}
	running, err := coordinator.GetRound("r")
	if err != nil {
		t.Fatalf("GetRound: %v", err)
	}
	if running.Status != StatusRunning || running.Accepted != 1 {
		t.Errorf("running round = %s accepted=%d, want running/1", running.Status, running.Accepted)
	}
	// The individual update vector must not be exposed by the round view.
	encoded, err := json.Marshal(running)
	if err != nil {
		t.Fatalf("marshal round: %v", err)
	}
	for _, forbidden := range []string{`"updates"`, "0.123456789", "-0.987654321"} {
		if strings.Contains(string(encoded), forbidden) {
			t.Errorf("round JSON leaks update data (%s): %s", forbidden, encoded)
		}
	}

	if _, err := submitUpdate(t, coordinator, "r", "c2", []float64{1, 2}); err != nil {
		t.Fatalf("update c2: %v", err)
	}
	if _, err := submitUpdate(t, coordinator, "r", "c3", []float64{3, 4}); err != nil {
		t.Fatalf("update c3: %v", err)
	}
	if _, err := coordinator.CompleteRound("r"); err != nil {
		t.Fatalf("complete: %v", err)
	}
	if _, err := coordinator.PublishRound("r"); err != nil {
		t.Fatalf("publish: %v", err)
	}
	published, err := coordinator.GetRound("r")
	if err != nil {
		t.Fatalf("GetRound: %v", err)
	}
	if published.Status != StatusPublished || published.Artifact == nil {
		t.Fatalf("published round = %+v", published)
	}
	if published.Accepted != 3 || published.Expected != 3 {
		t.Errorf("accepted/expected = %d/%d, want 3/3", published.Accepted, published.Expected)
	}
	if !reflect.DeepEqual(published.Aggregate, published.Artifact.Vector) {
		t.Errorf("round aggregate = %v, artifact vector = %v", published.Aggregate, published.Artifact.Vector)
	}
	if published.Digest != published.Artifact.Digest {
		t.Errorf("round digest = %s, artifact digest = %s", published.Digest, published.Artifact.Digest)
	}
	if !reflect.DeepEqual(published.Selected, []int{0, 1, 2}) {
		t.Errorf("selected = %v, want [0 1 2]", published.Selected)
	}
}

func TestDeterminism(t *testing.T) {
	vectors := [][]float64{{0.25, -1.5}, {2.5, 0.75}, {-1.25, 3.0}}
	run := func() *Round {
		coordinator := NewCoordinator()
		mustStart(t, coordinator, "r", []string{"c1", "c2", "c3"}, StrategyFedAvg, 0, 0, 2)
		for i, client := range []string{"c1", "c2", "c3"} {
			if _, err := submitUpdate(t, coordinator, "r", client, vectors[i]); err != nil {
				t.Fatalf("update %s: %v", client, err)
			}
		}
		round, err := coordinator.CompleteRound("r")
		if err != nil {
			t.Fatalf("complete: %v", err)
		}
		if _, err := coordinator.PublishRound("r"); err != nil {
			t.Fatalf("publish: %v", err)
		}
		return round
	}
	first := run()
	second := run()
	if !reflect.DeepEqual(first.Aggregate, second.Aggregate) {
		t.Errorf("aggregate differs: %v != %v", first.Aggregate, second.Aggregate)
	}
	if !reflect.DeepEqual(first.Selected, second.Selected) {
		t.Errorf("selected differs: %v != %v", first.Selected, second.Selected)
	}
	if first.Digest != second.Digest {
		t.Errorf("digest differs: %s != %s", first.Digest, second.Digest)
	}
}

func TestConcurrentUpdates(t *testing.T) {
	t.Run("five clients submit concurrently", func(t *testing.T) {
		coordinator := NewCoordinator()
		mustStart(t, coordinator, "r", []string{"c1", "c2", "c3", "c4", "c5"}, StrategyFedAvg, 0, 0, 2)
		vectors := map[string][]float64{
			"c1": {1, 2}, "c2": {3, 4}, "c3": {5, 6}, "c4": {7, 8}, "c5": {9, 10},
		}
		results := make([]error, 5)
		clientIDs := []string{"c1", "c2", "c3", "c4", "c5"}
		var wg sync.WaitGroup
		for i, client := range clientIDs {
			wg.Add(1)
			go func(index int, client string) {
				defer wg.Done()
				_, err := submitUpdate(t, coordinator, "r", client, vectors[client])
				results[index] = err
			}(i, client)
		}
		wg.Wait()
		for i, err := range results {
			if err != nil {
				t.Errorf("update %s: %v", clientIDs[i], err)
			}
		}
		round, err := coordinator.CompleteRound("r")
		if err != nil {
			t.Fatalf("complete: %v", err)
		}
		want := []float64{5, 6} // mean of 1..9 in each coordinate
		if !reflect.DeepEqual(round.Aggregate, want) {
			t.Errorf("aggregate = %v, want %v", round.Aggregate, want)
		}
		if round.Accepted != 5 {
			t.Errorf("accepted = %d, want 5", round.Accepted)
		}
	})

	t.Run("duplicate submissions race to a single acceptance", func(t *testing.T) {
		coordinator := NewCoordinator()
		mustStart(t, coordinator, "r", []string{"c1", "c2"}, StrategyFedAvg, 0, 0, 1)
		const attempts = 32
		statuses := make([]int, attempts)
		var wg sync.WaitGroup
		for i := 0; i < attempts; i++ {
			wg.Add(1)
			go func(index int) {
				defer wg.Done()
				_, err := submitUpdate(t, coordinator, "r", "c1", []float64{1})
				if err != nil {
					if apiErr, ok := err.(*APIError); ok {
						statuses[index] = apiErr.Status
						return
					}
					statuses[index] = -1
					return
				}
				statuses[index] = 202
			}(i)
		}
		wg.Wait()
		accepted := 0
		conflicts := 0
		for _, status := range statuses {
			switch status {
			case 202:
				accepted++
			case 409:
				conflicts++
			default:
				t.Errorf("unexpected status %d", status)
			}
		}
		if accepted != 1 || conflicts != attempts-1 {
			t.Errorf("accepted=%d conflicts=%d, want 1/%d", accepted, conflicts, attempts-1)
		}
		round, err := coordinator.GetRound("r")
		if err != nil {
			t.Fatalf("GetRound: %v", err)
		}
		if round.Accepted != 1 || round.Status != StatusRunning {
			t.Errorf("round = %s accepted=%d, want running/1", round.Status, round.Accepted)
		}
	})
}

// ---------------------------------------------------------------------------
// adapter_a: storage, shape validation, and artifact inclusion
// ---------------------------------------------------------------------------

func mustJSON(t *testing.T, value any) []byte {
	t.Helper()
	raw, err := json.Marshal(value)
	if err != nil {
		t.Fatalf("marshal %v: %v", value, err)
	}
	return raw
}

func testMatrix(rows, cols int, start float64) [][]float64 {
	matrix := make([][]float64, rows)
	for i := range matrix {
		matrix[i] = make([]float64, cols)
		for j := range matrix[i] {
			matrix[i][j] = start + float64(i*cols+j)/17.0
		}
	}
	return matrix
}

func adapterARaw(t *testing.T, matrix [][]float64) json.RawMessage {
	t.Helper()
	return json.RawMessage(mustJSON(t, matrix))
}

func makeVector(dim int, base float64) []float64 {
	vector := make([]float64, dim)
	for i := range vector {
		vector[i] = base + float64(i)/1000.0
	}
	return vector
}

func startWithAdapterA(t *testing.T, coordinator *Coordinator, roundID string, adapterA [][]float64) *Round {
	t.Helper()
	round, err := coordinator.StartRound(StartRoundRequest{
		RoundID:      roundID,
		Participants: []string{"c1", "c2", "c3"},
		Strategy:     string(StrategyFedAvg),
		BaseModel:    "tests/fixtures/fl-tiny-llama",
		Dimension:    64,
		AdapterShape: json.RawMessage(`{"a":[4,16],"b":[16,4]}`),
		AdapterA:     adapterARaw(t, adapterA),
	})
	if err != nil {
		t.Fatalf("StartRound(%q): %v", roundID, err)
	}
	return round
}

func submitVectorsFor(t *testing.T, coordinator *Coordinator, roundID string, participants []string, vectors [][]float64) {
	t.Helper()
	if err := submitVectorsForErr(coordinator, roundID, participants, vectors); err != nil {
		t.Fatalf("%v", err)
	}
}

func submitVectorsForErr(coordinator *Coordinator, roundID string, participants []string, vectors [][]float64) error {
	if len(participants) != len(vectors) {
		return fmt.Errorf("participants/vectors length mismatch: %d/%d", len(participants), len(vectors))
	}
	for index, clientID := range participants {
		if _, err := coordinator.SubmitUpdate(roundID, SubmitUpdateRequest{
			ClientID: clientID,
			Vector:   vectors[index],
			Digest:   Digest(vectors[index]),
		}); err != nil {
			return fmt.Errorf("submit %s: %w", clientID, err)
		}
	}
	return nil
}

func TestAdapterAInRoundAndArtifact(t *testing.T) {
	coordinator := NewCoordinator()
	adapterA := testMatrix(4, 16, 0.5)
	adapterShape := json.RawMessage(`{"a":[4,16],"b":[16,4]}`)
	wantAdapterA := adapterARaw(t, adapterA)

	round, err := coordinator.StartRound(StartRoundRequest{
		RoundID:      "real-001",
		Participants: []string{"c1", "c2", "c3"},
		Strategy:     string(StrategyFedAvg),
		BaseModel:    "tests/fixtures/fl-tiny-llama",
		Dimension:    64,
		AdapterShape: adapterShape,
		AdapterA:     wantAdapterA,
	})
	if err != nil {
		t.Fatalf("StartRound: %v", err)
	}
	if string(round.AdapterA) != string(wantAdapterA) {
		t.Errorf("round adapter_a = %s, want %s", round.AdapterA, wantAdapterA)
	}
	if !equalJSONRaw(round.AdapterShape, adapterShape) {
		t.Errorf("round adapter_shape = %s, want %s", round.AdapterShape, adapterShape)
	}

	vectors := [][]float64{makeVector(64, 0.01), makeVector(64, -0.02), makeVector(64, 0.03)}
	submitVectorsFor(t, coordinator, "real-001", []string{"c1", "c2", "c3"}, vectors)

	completed, err := coordinator.CompleteRound("real-001")
	if err != nil {
		t.Fatalf("CompleteRound: %v", err)
	}
	want := make([]float64, 64)
	for j := range want {
		for _, vector := range vectors {
			want[j] += vector[j]
		}
		want[j] /= 3
	}
	if !equalFloatSlices(completed.Aggregate, want) {
		t.Errorf("aggregate does not equal the FedAvg mean")
	}

	artifact, err := coordinator.PublishRound("real-001")
	if err != nil {
		t.Fatalf("PublishRound: %v", err)
	}
	if string(artifact.AdapterA) != string(wantAdapterA) {
		t.Errorf("artifact adapter_a = %s, want %s", artifact.AdapterA, wantAdapterA)
	}
	if !equalFloatSlices(artifact.Vector, want) {
		t.Errorf("artifact vector does not equal the aggregate")
	}
	if artifact.Digest != Digest(want) {
		t.Errorf("artifact digest = %s, want %s", artifact.Digest, Digest(want))
	}

	got, err := coordinator.GetRound("real-001")
	if err != nil {
		t.Fatalf("GetRound: %v", err)
	}
	if string(got.AdapterA) != string(wantAdapterA) {
		t.Errorf("GET round adapter_a = %s, want %s", got.AdapterA, wantAdapterA)
	}
	if got.Artifact == nil || string(got.Artifact.AdapterA) != string(wantAdapterA) {
		t.Fatalf("GET round artifact adapter_a missing/different")
	}
	if !equalFloatSlices(got.Artifact.Vector, want) || got.Artifact.Digest != artifact.Digest {
		t.Errorf("GET round artifact vector/digest mismatch")
	}

	// JSON round-trips keep adapter_a in both the round and the artifact.
	encoded := mustJSON(t, got)
	var decoded Round
	if err := json.Unmarshal(encoded, &decoded); err != nil {
		t.Fatalf("unmarshal round: %v", err)
	}
	if string(decoded.AdapterA) != string(wantAdapterA) {
		t.Errorf("JSON round-trip lost round adapter_a: %s", decoded.AdapterA)
	}
	if decoded.Artifact == nil || string(decoded.Artifact.AdapterA) != string(wantAdapterA) {
		t.Errorf("JSON round-trip lost artifact adapter_a")
	}
	if !bytes.Contains(encoded, []byte(`"adapter_a"`)) {
		t.Errorf("encoded round does not contain adapter_a")
	}
}

func TestAdapterARejections(t *testing.T) {
	cases := []struct {
		name         string
		adapterA     json.RawMessage
		adapterShape json.RawMessage
	}{
		{"row count mismatch", json.RawMessage(`[[1,2,3]]`), json.RawMessage(`{"a":[4,16],"b":[16,4]}`)},
		{"column count mismatch", json.RawMessage(`[[1,2,3,4,5,6,7,8,9,10,11,12,13,14,15]]`), json.RawMessage(`{"a":[4,16],"b":[16,4]}`)},
		{"non rectangular", json.RawMessage(`[[1,2,3],[4,5]]`), json.RawMessage(`{"a":[2,3],"b":[3,2]}`)},
		{"flat instead of nested", json.RawMessage(`[1,2,3]`), json.RawMessage(`{"a":[1,3],"b":[3,1]}`)},
		{"empty row", json.RawMessage(`[[]]`), json.RawMessage(`{"a":[1,1],"b":[1,1]}`)},
		{"missing adapter_shape.a", json.RawMessage(`[[1,2]]`), json.RawMessage(`{"b":[2,1]}`)},
		{"adapter_shape null", json.RawMessage(`[[1,2]]`), json.RawMessage(`null`)},
		{"adapter_shape not object", json.RawMessage(`[[1,2]]`), json.RawMessage(`[2,2]`)},
		{"non positive shape dim", json.RawMessage(`[[1,2]]`), json.RawMessage(`{"a":[0,2],"b":[2,0]}`)},
		{"non integral shape dim", json.RawMessage(`[[1,2]]`), json.RawMessage(`{"a":[2.5,2],"b":[2,2.5]}`)},
		{"NaN in adapter_a", json.RawMessage(`[[1,NaN]]`), json.RawMessage(`{"a":[1,2],"b":[2,1]}`)},
		{"Infinity in adapter_a", json.RawMessage(`[[1,Infinity]]`), json.RawMessage(`{"a":[1,2],"b":[2,1]}`)},
		{"out of range number", json.RawMessage(`[[1e400]]`), json.RawMessage(`{"a":[1,1],"b":[1,1]}`)},
	}

	for _, tc := range cases {
		t.Run(tc.name, func(t *testing.T) {
			coordinator := NewCoordinator()
			_, err := coordinator.StartRound(StartRoundRequest{
				RoundID:      "bad",
				Participants: []string{"c1", "c2"},
				Strategy:     string(StrategyFedAvg),
				BaseModel:    "b",
				Dimension:    2,
				AdapterShape: tc.adapterShape,
				AdapterA:     tc.adapterA,
			})
			assertAPIError(t, err, 400, CodeInvalidRequest)
			if _, err := coordinator.GetRound("bad"); err == nil {
				t.Error("invalid start_round created a round")
			}
		})
	}
}

func TestDimensionMustMatchAdapterBProduct(t *testing.T) {
	coordinator := NewCoordinator()
	start := func(roundID string, dimension int, shape, adapterA json.RawMessage) error {
		_, err := coordinator.StartRound(StartRoundRequest{
			RoundID:      roundID,
			Participants: []string{"c1", "c2"},
			Strategy:     string(StrategyFedAvg),
			BaseModel:    "b",
			Dimension:    dimension,
			AdapterShape: shape,
			AdapterA:     adapterA,
		})
		return err
	}
	if err := start("dim-ok", 64, json.RawMessage(`{"a":[4,16],"b":[16,4]}`), adapterARaw(t, testMatrix(4, 16, 0))); err != nil {
		t.Errorf("consistent 64-dim shape rejected: %v", err)
	}
	err := start("dim-mismatch", 32, json.RawMessage(`{"a":[4,16],"b":[16,4]}`), adapterARaw(t, testMatrix(4, 16, 0)))
	assertAPIError(t, err, 400, CodeInvalidRequest)
	if err != nil && !strings.Contains(err.Error(), "flattened") {
		t.Errorf("dimension mismatch error = %v, want a flattened-shape message", err)
	}
	// A shape without b is invalid (the contract's shape always has both tensors).
	if err := start("dim-no-b", 4, json.RawMessage(`{"a":[2,2]}`), adapterARaw(t, testMatrix(2, 2, 0))); err == nil {
		t.Errorf("adapter_shape without b accepted")
	}
}

func TestAdapterAAcceptedWithExtraShapeKeys(t *testing.T) {
	coordinator := NewCoordinator()
	adapterA := testMatrix(2, 2, 1.0)
	round, err := coordinator.StartRound(StartRoundRequest{
		RoundID:      "extra-shape",
		Participants: []string{"c1", "c2"},
		Strategy:     string(StrategyFedAvg),
		BaseModel:    "b",
		Dimension:    4,
		AdapterShape: json.RawMessage(`{"a":[2,2],"b":[2,2],"extra":[1,1]}`),
		AdapterA:     adapterARaw(t, adapterA),
	})
	if err != nil {
		t.Fatalf("StartRound with extra adapter_shape keys: %v", err)
	}
	if string(round.AdapterA) != string(adapterARaw(t, adapterA)) {
		t.Errorf("round adapter_a = %s, want %s", round.AdapterA, adapterARaw(t, adapterA))
	}
}

func TestAdapterAOmmittedWhenNotProvided(t *testing.T) {
	// The 2D harness sends adapter_shape but no adapter_a: the round and the
	// published artifact must omit adapter_a entirely.
	coordinator := NewCoordinator()
	round, err := coordinator.StartRound(StartRoundRequest{
		RoundID:      "r2d",
		Participants: []string{"c1", "c2"},
		Strategy:     string(StrategyFedAvg),
		BaseModel:    "tiny-lora-v0",
		Dimension:    2,
		AdapterShape: json.RawMessage(`{"a":[2,2],"b":[1,2]}`),
	})
	if err != nil {
		t.Fatalf("StartRound: %v", err)
	}
	if round.AdapterA != nil {
		t.Errorf("round adapter_a = %s, want omitted/null", round.AdapterA)
	}
	submitVectorsFor(t, coordinator, "r2d", []string{"c1", "c2"}, [][]float64{{0.5, -0.25}, {1.5, 0.75}})
	if _, err := coordinator.CompleteRound("r2d"); err != nil {
		t.Fatalf("CompleteRound: %v", err)
	}
	artifact, err := coordinator.PublishRound("r2d")
	if err != nil {
		t.Fatalf("PublishRound: %v", err)
	}
	if artifact.AdapterA != nil {
		t.Errorf("artifact adapter_a = %s, want omitted", artifact.AdapterA)
	}
	if bytes.Contains(mustJSON(t, artifact), []byte(`"adapter_a"`)) {
		t.Errorf("artifact JSON contains adapter_a for a 2D round: %s", mustJSON(t, artifact))
	}

	// And the published artifact has exactly the documented 2D key set.
	var keys map[string]json.RawMessage
	if err := json.Unmarshal(mustJSON(t, artifact), &keys); err != nil {
		t.Fatalf("unmarshal artifact: %v", err)
	}
	wantKeys := map[string]struct{}{
		"schema": {}, "round_id": {}, "strategy": {}, "base_model": {}, "dimension": {},
		"adapter_shape": {}, "selected": {}, "vector": {}, "digest": {}, "created_at": {},
	}
	if len(keys) != len(wantKeys) {
		t.Errorf("artifact keys = %v, want exactly the 10 documented 2D keys", sortedKeyStrings(keys))
	}
	for key := range wantKeys {
		if _, ok := keys[key]; !ok {
			t.Errorf("artifact missing key %q", key)
		}
	}
	for key := range keys {
		if _, ok := wantKeys[key]; !ok {
			t.Errorf("artifact has unexpected key %q", key)
		}
	}
}

func sortedKeyStrings(object map[string]json.RawMessage) []string {
	keys := make([]string, 0, len(object))
	for key := range object {
		keys = append(keys, key)
	}
	// Deterministic failure output only.
	for i := 0; i < len(keys); i++ {
		for j := i + 1; j < len(keys); j++ {
			if keys[j] < keys[i] {
				keys[i], keys[j] = keys[j], keys[i]
			}
		}
	}
	return keys
}

// ---------------------------------------------------------------------------
// Persistence (FL_STATE_DIR): restart, atomic writes, permissions, corrupt state
// ---------------------------------------------------------------------------

func newPersistentCoordinator(t *testing.T, key []byte) (*Coordinator, string) {
	t.Helper()
	dir := t.TempDir()
	coordinator, err := NewCoordinatorWithOptions(Options{StateDir: dir, ArtifactKey: key})
	if err != nil {
		t.Fatalf("NewCoordinatorWithOptions: %v", err)
	}
	return coordinator, dir
}

func stateFilePath(dir string) string {
	return filepath.Join(dir, stateFileName)
}

func assertNoTempStateFiles(t *testing.T, dir string) {
	t.Helper()
	entries, err := os.ReadDir(dir)
	if err != nil {
		t.Fatalf("read state dir: %v", err)
	}
	for _, entry := range entries {
		if strings.HasPrefix(entry.Name(), ".state-") && strings.HasSuffix(entry.Name(), ".tmp") {
			t.Errorf("leftover temp state file %q", entry.Name())
		}
	}
}

func TestPersistenceRestartPublishedRoundSurvives(t *testing.T) {
	key := []byte("persist-key")
	coordinator, dir := newPersistentCoordinator(t, key)
	adapterA := testMatrix(4, 16, 0.25)
	startWithAdapterA(t, coordinator, "persist-001", adapterA)

	vectors := [][]float64{makeVector(64, 0.1), makeVector(64, -0.1), makeVector(64, 0.2)}
	submitVectorsFor(t, coordinator, "persist-001", []string{"c1", "c2", "c3"}, vectors)
	if _, err := coordinator.CompleteRound("persist-001"); err != nil {
		t.Fatalf("CompleteRound: %v", err)
	}
	published, err := coordinator.PublishRound("persist-001")
	if err != nil {
		t.Fatalf("PublishRound: %v", err)
	}

	// State file: permissions, atomicity leftovers, schema, and content.
	info, err := os.Stat(stateFilePath(dir))
	if err != nil {
		t.Fatalf("stat state file: %v", err)
	}
	if mode := info.Mode().Perm(); mode != 0o600 {
		t.Errorf("state file mode = %o, want 0600", mode)
	}
	dirInfo, err := os.Stat(dir)
	if err != nil {
		t.Fatalf("stat state dir: %v", err)
	}
	if mode := dirInfo.Mode().Perm(); mode != 0o700 {
		t.Errorf("state dir mode = %o, want 0700", mode)
	}
	assertNoTempStateFiles(t, dir)

	raw, err := os.ReadFile(stateFilePath(dir))
	if err != nil {
		t.Fatalf("read state: %v", err)
	}
	var stored stateFile
	if err := json.Unmarshal(raw, &stored); err != nil {
		t.Fatalf("state file is not valid JSON: %v", err)
	}
	if stored.Schema != stateSchema || stored.Version != stateVersion {
		t.Errorf("state schema/version = %q/%d, want %q/%d", stored.Schema, stored.Version, stateSchema, stateVersion)
	}
	if len(stored.Rounds) != 1 || stored.Rounds[0].Status != string(StatusPublished) {
		t.Fatalf("stored rounds = %d, want one published round", len(stored.Rounds))
	}
	if !equalJSONRaw(stored.Rounds[0].AdapterA, published.AdapterA) {
		t.Errorf("stored adapter_a does not match the published artifact")
	}

	// Restart with the same state dir and key: the running/published round and
	// its signature must survive byte-for-byte.
	reloaded, err := NewCoordinatorWithOptions(Options{StateDir: dir, ArtifactKey: key})
	if err != nil {
		t.Fatalf("reload: %v", err)
	}
	got, err := reloaded.GetRound("persist-001")
	if err != nil {
		t.Fatalf("GET round after restart: %v", err)
	}
	if got.Status != StatusPublished {
		t.Errorf("status after restart = %s, want published", got.Status)
	}
	if string(got.AdapterA) != string(published.AdapterA) {
		t.Errorf("adapter_a did not survive restart")
	}
	if got.Artifact == nil {
		t.Fatalf("artifact missing after restart")
	}
	if string(got.Artifact.AdapterA) != string(published.AdapterA) {
		t.Errorf("artifact adapter_a did not survive restart")
	}
	if !equalFloatSlices(got.Artifact.Vector, published.Vector) || got.Artifact.Digest != published.Digest {
		t.Errorf("artifact vector/digest did not survive restart")
	}
	if got.Artifact.Signature != published.Signature ||
		got.Artifact.KeyID != published.KeyID ||
		got.Artifact.SignaturePayload != published.SignaturePayload {
		t.Errorf("signature fields did not survive restart")
	}
	if !got.Artifact.CreatedAt.Equal(published.CreatedAt) {
		t.Errorf("created_at did not survive restart: %s != %s", got.Artifact.CreatedAt, published.CreatedAt)
	}
	if err := verifyArtifactSignature(got.Artifact, key); err != nil {
		t.Errorf("reloaded artifact signature is invalid: %v", err)
	}
	// Re-publishing after restart must still be rejected.
	if _, err := reloaded.PublishRound("persist-001"); err == nil {
		t.Errorf("re-publish after restart succeeded, want 409")
	} else if apiErr, ok := err.(*APIError); !ok || apiErr.Status != 409 {
		t.Errorf("re-publish error = %v, want 409", err)
	}
}

func TestPersistenceRestartRunningRoundSurvives(t *testing.T) {
	coordinator, dir := newPersistentCoordinator(t, nil)
	adapterA := testMatrix(4, 16, 3.0)
	startWithAdapterA(t, coordinator, "running-001", adapterA)

	first := makeVector(64, 0.5)
	if _, err := coordinator.SubmitUpdate("running-001", SubmitUpdateRequest{
		ClientID: "c1", Vector: first, Digest: Digest(first),
	}); err != nil {
		t.Fatalf("submit c1: %v", err)
	}

	reloaded, err := NewCoordinatorWithOptions(Options{StateDir: dir})
	if err != nil {
		t.Fatalf("reload: %v", err)
	}
	got, err := reloaded.GetRound("running-001")
	if err != nil {
		t.Fatalf("GET running round after restart: %v", err)
	}
	if got.Status != StatusRunning || got.Accepted != 1 {
		t.Errorf("after restart: status=%s accepted=%d, want running/1", got.Status, got.Accepted)
	}
	if string(got.AdapterA) != string(adapterARaw(t, adapterA)) {
		t.Errorf("adapter_a did not survive restart")
	}

	second := makeVector(64, -0.5)
	third := makeVector(64, 1.5)
	submitVectorsFor(t, reloaded, "running-001", []string{"c2", "c3"}, [][]float64{second, third})
	completed, err := reloaded.CompleteRound("running-001")
	if err != nil {
		t.Fatalf("CompleteRound after restart: %v", err)
	}
	want := make([]float64, 64)
	for _, vector := range [][]float64{first, second, third} {
		for j := range want {
			want[j] += vector[j]
		}
	}
	for j := range want {
		want[j] /= 3
	}
	if !equalFloatSlices(completed.Aggregate, want) {
		t.Errorf("aggregate after restart = %v, want %v", completed.Aggregate, want)
	}
	artifact, err := reloaded.PublishRound("running-001")
	if err != nil {
		t.Fatalf("PublishRound after restart: %v", err)
	}
	if !equalFloatSlices(artifact.Vector, want) || artifact.Digest != Digest(want) {
		t.Errorf("published artifact after restart is wrong")
	}

	// A fresh reload sees the published result too.
	reloaded2, err := NewCoordinatorWithOptions(Options{StateDir: dir})
	if err != nil {
		t.Fatalf("reload 2: %v", err)
	}
	final, err := reloaded2.GetRound("running-001")
	if err != nil {
		t.Fatalf("GET after second restart: %v", err)
	}
	if final.Status != StatusPublished || final.Artifact == nil || !equalFloatSlices(final.Artifact.Vector, want) {
		t.Errorf("round after second restart = %+v, want published with the right aggregate", final.Status)
	}
}

func TestPersistenceConcurrentRounds(t *testing.T) {
	const roundCount = 6
	coordinator, dir := newPersistentCoordinator(t, []byte("concurrency-key"))
	type outcome struct {
		id  string
		err error
	}
	outcomes := make(chan outcome, roundCount)
	var wg sync.WaitGroup
	for index := 0; index < roundCount; index++ {
		wg.Add(1)
		go func(index int) {
			defer wg.Done()
			roundID := fmt.Sprintf("conc-%02d", index)
			adapterA := testMatrix(2, 2, float64(index))
			if _, err := coordinator.StartRound(StartRoundRequest{
				RoundID:      roundID,
				Participants: []string{"c1", "c2"},
				Strategy:     string(StrategyFedAvg),
				BaseModel:    "b",
				Dimension:    4,
				AdapterShape: json.RawMessage(`{"a":[2,2],"b":[2,2]}`),
				AdapterA:     adapterARaw(t, adapterA),
			}); err != nil {
				outcomes <- outcome{roundID, err}
				return
			}
			vectors := [][]float64{makeVector(4, float64(index)), makeVector(4, -float64(index))}
			if err := submitVectorsForErr(coordinator, roundID, []string{"c1", "c2"}, vectors); err != nil {
				outcomes <- outcome{roundID, err}
				return
			}
			if _, err := coordinator.CompleteRound(roundID); err != nil {
				outcomes <- outcome{roundID, err}
				return
			}
			if _, err := coordinator.PublishRound(roundID); err != nil {
				outcomes <- outcome{roundID, err}
				return
			}
			outcomes <- outcome{roundID, nil}
		}(index)
	}
	wg.Wait()
	close(outcomes)
	for result := range outcomes {
		if result.err != nil {
			t.Errorf("round %s: %v", result.id, result.err)
		}
	}

	reloaded, err := NewCoordinatorWithOptions(Options{StateDir: dir, ArtifactKey: []byte("concurrency-key")})
	if err != nil {
		t.Fatalf("reload after concurrent writes: %v", err)
	}
	for index := 0; index < roundCount; index++ {
		roundID := fmt.Sprintf("conc-%02d", index)
		round, err := reloaded.GetRound(roundID)
		if err != nil {
			t.Errorf("GET %s after restart: %v", roundID, err)
			continue
		}
		if round.Status != StatusPublished || round.Artifact == nil {
			t.Errorf("%s after restart = %s with artifact %v, want published", roundID, round.Status, round.Artifact != nil)
		}
	}
	assertNoTempStateFiles(t, dir)

	raw, err := os.ReadFile(stateFilePath(dir))
	if err != nil {
		t.Fatalf("read state: %v", err)
	}
	var stored stateFile
	if err := json.Unmarshal(raw, &stored); err != nil {
		t.Fatalf("state file is not valid JSON after concurrent writes: %v", err)
	}
	if len(stored.Rounds) != roundCount {
		t.Errorf("state has %d rounds, want %d", len(stored.Rounds), roundCount)
	}
}

func TestCorruptStateFailsClosed(t *testing.T) {
	key := []byte("corrupt-key")
	coordinator, dir := newPersistentCoordinator(t, key)
	startWithAdapterA(t, coordinator, "corrupt-001", testMatrix(4, 16, 0.125))
	submitVectorsFor(t, coordinator, "corrupt-001", []string{"c1", "c2", "c3"},
		[][]float64{makeVector(64, 0.1), makeVector(64, -0.2), makeVector(64, 0.3)})
	if _, err := coordinator.CompleteRound("corrupt-001"); err != nil {
		t.Fatalf("CompleteRound: %v", err)
	}
	if _, err := coordinator.PublishRound("corrupt-001"); err != nil {
		t.Fatalf("PublishRound: %v", err)
	}

	path := stateFilePath(dir)
	original, err := os.ReadFile(path)
	if err != nil {
		t.Fatalf("read state: %v", err)
	}
	reload := func(mutate func(*stateFile)) error {
		var state stateFile
		if err := json.Unmarshal(original, &state); err != nil {
			t.Fatalf("seed state: %v", err)
		}
		if mutate != nil {
			mutate(&state)
		}
		encoded, err := json.Marshal(state)
		if err != nil {
			t.Fatalf("marshal mutated state: %v", err)
		}
		if err := os.WriteFile(path, encoded, 0o600); err != nil {
			t.Fatalf("write mutated state: %v", err)
		}
		_, loadErr := NewCoordinatorWithOptions(Options{StateDir: dir, ArtifactKey: key})
		return loadErr
	}
	reloadRaw := func(content string) error {
		if err := os.WriteFile(path, []byte(content), 0o600); err != nil {
			t.Fatalf("write raw state: %v", err)
		}
		_, loadErr := NewCoordinatorWithOptions(Options{StateDir: dir, ArtifactKey: key})
		return loadErr
	}

	cases := []struct {
		name string
		load func() error
		want string
	}{
		{"invalid JSON", func() error { return reloadRaw("{ not json") }, "corrupt"},
		{"empty state file", func() error { return reloadRaw("") }, "corrupt"},
		{"not an object", func() error { return reloadRaw(`[]`) }, "parse state"},
		{"wrong schema", func() error {
			return reload(func(state *stateFile) { state.Schema = "something.else" })
		}, "schema"},
		{"wrong version", func() error {
			return reload(func(state *stateFile) { state.Version = 999 })
		}, "version"},
		{"unknown status", func() error {
			return reload(func(state *stateFile) { state.Rounds[0].Status = "bogus" })
		}, "unknown status"},
		{"planned round with updates", func() error {
			return reload(func(state *stateFile) { state.Rounds[0].Status = string(StatusPlanned) })
		}, "planned round must not contain updates"},
		{"running round missing update", func() error {
			return reload(func(state *stateFile) {
				state.Rounds[0].Status = string(StatusAggregated)
				delete(state.Rounds[0].Updates, "c3")
			})
		}, "missing update"},
		{"unknown update client", func() error {
			return reload(func(state *stateFile) {
				state.Rounds[0].Updates["c9"] = []float64{0, 0, 0, 0}
			})
		}, "unknown client"},
		{"stale aggregate digest", func() error {
			return reload(func(state *stateFile) { state.Rounds[0].AggregateDigest = "sha256:" + strings.Repeat("0", 64) })
		}, "aggregate digest does not match"},
		{"published without artifact", func() error {
			return reload(func(state *stateFile) { state.Rounds[0].Artifact = nil })
		}, "no artifact"},
		{"aggregated with artifact", func() error {
			return reload(func(state *stateFile) { state.Rounds[0].Status = string(StatusAggregated) })
		}, "must not contain an artifact"},
		{"tampered artifact digest", func() error {
			return reload(func(state *stateFile) { state.Rounds[0].Artifact.Vector[0] += 1 })
		}, "artifact digest does not match"},
		{"tampered artifact signature", func() error {
			return reload(func(state *stateFile) { state.Rounds[0].Artifact.Signature = strings.Repeat("0", 64) })
		}, "signature"},
		{"tampered signed created_at", func() error {
			return reload(func(state *stateFile) {
				state.Rounds[0].Artifact.CreatedAt = state.Rounds[0].Artifact.CreatedAt.Add(time.Second)
			})
		}, "signature"},
		{"tampered adapter_a", func() error {
			return reload(func(state *stateFile) { state.Rounds[0].AdapterA = json.RawMessage(`[[1,2,3]]`) })
		}, "adapter_a has shape"},
		{"signed artifact without key", func() error {
			_, err := NewCoordinatorWithOptions(Options{StateDir: dir})
			return err
		}, "FL_ARTIFACT_KEY is not configured"},
		{"wrong signing key", func() error {
			_, err := NewCoordinatorWithOptions(Options{StateDir: dir, ArtifactKey: []byte("wrong-key")})
			return err
		}, "key_id"},
	}

	for _, tc := range cases {
		t.Run(tc.name, func(t *testing.T) {
			// Restore the valid state before each case.
			if err := os.WriteFile(path, original, 0o600); err != nil {
				t.Fatalf("restore state: %v", err)
			}
			err := tc.load()
			if err == nil {
				t.Fatalf("expected a startup error, got nil")
			}
			if !strings.Contains(err.Error(), tc.want) {
				t.Errorf("error = %v, want substring %q", err, tc.want)
			}
			if !strings.Contains(err.Error(), "state") {
				t.Errorf("error = %v, want it to name the state file", err)
			}
		})
	}

	// The valid state must still load after all the corrupt cases.
	if err := os.WriteFile(path, original, 0o600); err != nil {
		t.Fatalf("restore state: %v", err)
	}
	if _, err := NewCoordinatorWithOptions(Options{StateDir: dir, ArtifactKey: key}); err != nil {
		t.Errorf("valid state failed to reload after corrupt cases: %v", err)
	}
}

// ---------------------------------------------------------------------------
// Artifact signing (FL_ARTIFACT_KEY)
// ---------------------------------------------------------------------------

func TestArtifactSigningAndTamperDetection(t *testing.T) {
	key := []byte("unit-signing-key-123")
	coordinator, err := NewCoordinatorWithOptions(Options{ArtifactKey: key})
	if err != nil {
		t.Fatalf("NewCoordinatorWithOptions: %v", err)
	}
	startWithAdapterA(t, coordinator, "sign-001", testMatrix(4, 16, 0.75))
	submitVectorsFor(t, coordinator, "sign-001", []string{"c1", "c2", "c3"},
		[][]float64{makeVector(64, 0.2), makeVector(64, -0.3), makeVector(64, 0.4)})
	if _, err := coordinator.CompleteRound("sign-001"); err != nil {
		t.Fatalf("CompleteRound: %v", err)
	}
	artifact, err := coordinator.PublishRound("sign-001")
	if err != nil {
		t.Fatalf("PublishRound: %v", err)
	}

	if artifact.KeyID != artifactKeyID(key) {
		t.Errorf("key_id = %s, want %s", artifact.KeyID, artifactKeyID(key))
	}
	if artifact.Signature == "" || artifact.SignaturePayload == "" {
		t.Fatalf("signed artifact is missing signature/signature_payload")
	}

	// Independent verification: HMAC the decoded payload and compare, and check
	// that the decoded object equals the artifact minus the signature fields.
	payload, err := base64.URLEncoding.DecodeString(artifact.SignaturePayload)
	if err != nil {
		t.Fatalf("signature_payload is not base64url: %v", err)
	}
	mac := hmac.New(sha256.New, key)
	mac.Write(payload)
	if got, want := hex.EncodeToString(mac.Sum(nil)), artifact.Signature; got != want {
		t.Errorf("HMAC(payload) = %s, want signature %s", got, want)
	}
	var decoded map[string]any
	if err := json.Unmarshal(payload, &decoded); err != nil {
		t.Fatalf("decoding signature_payload: %v", err)
	}
	var full map[string]any
	if err := json.Unmarshal(mustJSON(t, artifact), &full); err != nil {
		t.Fatalf("unmarshal artifact: %v", err)
	}
	delete(full, "signature")
	delete(full, "key_id")
	delete(full, "signature_payload")
	if !reflect.DeepEqual(decoded, full) {
		t.Errorf("decoded payload object != artifact minus signature fields")
	}

	// Canonical bytes are stable, omit the signature fields, and have sorted
	// top-level keys.
	canonical, err := canonicalArtifactJSON(artifact)
	if err != nil {
		t.Fatalf("canonicalArtifactJSON: %v", err)
	}
	again, err := canonicalArtifactJSON(artifact)
	if err != nil {
		t.Fatalf("second canonicalArtifactJSON: %v", err)
	}
	if !bytes.Equal(canonical, again) {
		t.Errorf("canonical JSON is not stable")
	}
	if bytes.Contains(canonical, []byte(`"signature"`)) {
		t.Errorf("canonical JSON contains signature fields: %s", canonical)
	}
	typeOrder := []string{
		`"adapter_a"`, `"adapter_shape"`, `"base_model"`, `"created_at"`, `"digest"`,
		`"dimension"`, `"round_id"`, `"schema"`, `"selected"`, `"strategy"`, `"vector"`,
	}
	last := -1
	for _, needle := range typeOrder {
		index := bytes.Index(canonical, []byte(needle))
		if index < 0 {
			t.Errorf("canonical JSON missing %s", needle)
			continue
		}
		if index < last {
			t.Errorf("canonical JSON keys are not sorted at %s (index %d < %d)", needle, index, last)
		}
		last = index
	}

	// Tampered artifacts must not verify.
	tamperedVector := cloneArtifact(artifact)
	tamperedVector.Vector[0] += 1
	if err := verifyArtifactSignature(tamperedVector, key); err == nil {
		t.Errorf("tampered vector verified")
	}
	tamperedCreated := cloneArtifact(artifact)
	tamperedCreated.CreatedAt = tamperedCreated.CreatedAt.Add(time.Second)
	if err := verifyArtifactSignature(tamperedCreated, key); err == nil {
		t.Errorf("tampered created_at verified")
	}
	tamperedSignature := cloneArtifact(artifact)
	tamperedSignature.Signature = strings.Repeat("0", 64)
	if err := verifyArtifactSignature(tamperedSignature, key); err == nil {
		t.Errorf("tampered signature verified")
	}
	tamperedPayload := cloneArtifact(artifact)
	tamperedPayload.SignaturePayload = strings.TrimSuffix(artifact.SignaturePayload, "=") + "A"
	if err := verifyArtifactSignature(tamperedPayload, key); err == nil {
		t.Errorf("tampered payload verified")
	}
	if err := verifyArtifactSignature(artifact, []byte("wrong-key")); err == nil {
		t.Errorf("artifact verified with the wrong key")
	}
	if err := verifyArtifactSignature(artifact, nil); err == nil {
		t.Errorf("artifact verified with no key")
	}

	// GET must reject a tampered in-memory artifact with 409.
	coordinator.mu.Lock()
	coordinator.rounds["sign-001"].artifact.Vector[0] += 1
	coordinator.mu.Unlock()
	if _, err := coordinator.GetRound("sign-001"); err == nil {
		t.Errorf("GET accepted a tampered artifact")
	} else {
		var apiErr *APIError
		if !errors.As(err, &apiErr) || apiErr.Status != 409 || apiErr.Code != CodeInvalidSignature {
			t.Errorf("GET tamper error = %v, want 409 invalid_signature", err)
		}
	}
}

func TestKeylessArtifactHasNoSignatureFields(t *testing.T) {
	coordinator := NewCoordinator()
	unsignedRound, err := coordinator.StartRound(StartRoundRequest{
		RoundID:      "unsigned-001",
		Participants: []string{"c1", "c2"},
		Strategy:     string(StrategyFedAvg),
		BaseModel:    "b",
		Dimension:    4,
		AdapterShape: json.RawMessage(`{"a":[2,2],"b":[2,2]}`),
		AdapterA:     adapterARaw(t, testMatrix(2, 2, 0.0)),
	})
	if err != nil {
		t.Fatalf("StartRound: %v", err)
	}
	if unsignedRound.AdapterA == nil {
		t.Fatalf("round adapter_a is nil, want the signed-out 2x2 matrix")
	}
	submitVectorsFor(t, coordinator, "unsigned-001", []string{"c1", "c2"},
		[][]float64{{1, 2, 3, 4}, {5, 6, 7, 8}})
	if _, err := coordinator.CompleteRound("unsigned-001"); err != nil {
		t.Fatalf("CompleteRound: %v", err)
	}
	artifact, err := coordinator.PublishRound("unsigned-001")
	if err != nil {
		t.Fatalf("PublishRound: %v", err)
	}
	if artifact.Signature != "" || artifact.KeyID != "" || artifact.SignaturePayload != "" {
		t.Errorf("keyless artifact has signature fields: %q %q %q", artifact.Signature, artifact.KeyID, artifact.SignaturePayload)
	}
	if bytes.Contains(mustJSON(t, artifact), []byte(`"signature"`)) {
		t.Errorf("keyless artifact JSON contains signature fields: %s", mustJSON(t, artifact))
	}
	if err := verifyArtifactSignature(artifact, nil); err == nil {
		t.Errorf("unsigned artifact verified without a key")
	}
	// A 2D-style artifact (no adapter_a, no key) also omits signature fields.
	if twoDRound := mustStart(t, coordinator, "unsigned-2d", []string{"c1", "c2"}, StrategyFedAvg, 0, 0, 2); twoDRound == nil {
		t.Fatalf("2D round was not created")
	}
	submitVectorsFor(t, coordinator, "unsigned-2d", []string{"c1", "c2"}, [][]float64{{1, 2}, {3, 4}})
	if _, err := coordinator.CompleteRound("unsigned-2d"); err != nil {
		t.Fatalf("CompleteRound: %v", err)
	}
	twoD, err := coordinator.PublishRound("unsigned-2d")
	if err != nil {
		t.Fatalf("PublishRound 2D: %v", err)
	}
	if twoD.AdapterA != nil || twoD.Signature != "" || twoD.KeyID != "" || twoD.SignaturePayload != "" {
		t.Errorf("2D artifact carries adapter_a/signature fields: %+v", twoD)
	}
}
