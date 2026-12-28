package federation

import (
	"crypto/sha256"
	"encoding/binary"
	"encoding/hex"
	"encoding/json"
	"math"
	"reflect"
	"strings"
	"sync"
	"testing"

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
		AdapterShape: json.RawMessage(`{"a":[2,2],"b":[1,2]}`),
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
