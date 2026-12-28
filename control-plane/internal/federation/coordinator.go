// Package federation implements the in-memory coordinator for the Phase 3 FL
// Beta harness slice described in docs/PHASE3_FL_CONTRACT.md.
//
// The coordinator never receives training data: it stores only each
// participant's update vector, its SHA-256 digest, and the resulting aggregate
// or published adapter artifact. All state is in memory; nothing is persisted,
// signed, or transported. The HTTP layer lives in
// control-plane/cmd/federationd and maps the errors returned here to status
// codes and JSON error bodies.
package federation

import (
	"bytes"
	"crypto/sha256"
	"crypto/subtle"
	"encoding/binary"
	"encoding/hex"
	"encoding/json"
	"errors"
	"fmt"
	"math"
	"sort"
	"strings"
	"sync"
	"time"

	"mohawk-fabric/control-plane/internal/flagg"
)

// Wire schemas.
const (
	// SchemaRound is the schema of a created round / internal round state.
	SchemaRound = "mohawk.federated_round"
	// SchemaAdapter is the schema of a published adapter artifact.
	SchemaAdapter = "mohawk.federated_adapter.beta"
)

// Strategy is an aggregation strategy. The accepted values are exactly the
// ones documented in the Phase 3 FL Beta contract.
type Strategy string

const (
	StrategyFedAvg      Strategy = "fedavg"
	StrategyMedian      Strategy = "median"
	StrategyTrimmedMean Strategy = "trimmed_mean"
	StrategyMultiKrum   Strategy = "multikrum"
)

// validStrategies is the closed set of accepted strategy names.
var validStrategies = map[Strategy]struct{}{
	StrategyFedAvg:      {},
	StrategyMedian:      {},
	StrategyTrimmedMean: {},
	StrategyMultiKrum:   {},
}

// Status is the lifecycle state of a round. Transitions are
// planned -> running (first accepted update) -> aggregated (complete) ->
// published (publish); any fatal validation or aggregation failure moves the
// round to failed, which is terminal for that round.
type Status string

const (
	StatusPlanned    Status = "planned"
	StatusRunning    Status = "running"
	StatusAggregated Status = "aggregated"
	StatusPublished  Status = "published"
	StatusFailed     Status = "failed"
)

// Error codes surfaced in JSON error bodies as the "error" field. The HTTP
// status lives on APIError.Status; the command maps the code/message pair to
// the documented {"error": "<code>", "message": "..."} body.
const (
	CodeInvalidRequest      = "invalid_request"
	CodeInvalidParticipants = "invalid_participants"
	CodeInvalidStrategy     = "invalid_strategy"
	CodeInvalidParameters   = "invalid_parameters"
	CodeRoundNotFound       = "round_not_found"
	CodeDuplicateRoundID    = "duplicate_round_id"
	CodeInvalidState        = "invalid_state"
	CodeUnknownParticipant  = "unknown_participant"
	CodeDuplicateClient     = "duplicate_client"
	CodeDimensionMismatch   = "dimension_mismatch"
	CodeNonFiniteValue      = "non_finite_value"
	CodeDigestMismatch      = "digest_mismatch"
	CodeMissingUpdates      = "missing_updates"
	CodeNonFiniteAggregate  = "non_finite_aggregate"
	CodeInvalidMultikrum    = "invalid_multikrum_parameters"
	CodeAggregationFailed   = "aggregation_failed"
	CodeAlreadyPublished    = "already_published"
)

// APIError is a typed, HTTP-mappable coordinator error. The command writes it
// as {"error": Code, "message": Message} with Status.
type APIError struct {
	Code    string
	Message string
	Status  int
}

func (e *APIError) Error() string { return e.Code + ": " + e.Message }

func newAPIError(code, message string, status int) *APIError {
	return &APIError{Code: code, Message: message, Status: status}
}

// Participant is one member of a round. The internal API carries only the
// client id; the published contract adds update digests/bytes later.
type Participant struct {
	ClientID string `json:"client_id"`
}

// AdapterArtifact is the published LoRA-style adapter artifact. It contains
// the aggregated update vector and its digest plus the round metadata; it
// never contains training data.
type AdapterArtifact struct {
	Schema       string          `json:"schema"`
	RoundID      string          `json:"round_id"`
	Strategy     Strategy        `json:"strategy"`
	BaseModel    string          `json:"base_model"`
	Dimension    int             `json:"dimension"`
	AdapterShape json.RawMessage `json:"adapter_shape"`
	Selected     []int           `json:"selected"`
	Vector       []float64       `json:"vector"`
	Digest       string          `json:"digest"`
	CreatedAt    time.Time       `json:"created_at"`
}

// Round is the JSON-friendly view of a round used by GET
// /v1/federation/rounds/{round_id}. It never exposes the individual update
// vectors, only the aggregate/artifact once those exist.
type Round struct {
	RoundID      string           `json:"round_id"`
	Status       Status           `json:"status"`
	Strategy     Strategy         `json:"strategy"`
	BaseModel    string           `json:"base_model"`
	Dimension    int              `json:"dimension"`
	F            int              `json:"f"`
	M            int              `json:"m"`
	Participants []Participant    `json:"participants"`
	Accepted     int              `json:"accepted"`
	Expected     int              `json:"expected"`
	Selected     []int            `json:"selected,omitempty"`
	Aggregate    []float64        `json:"aggregate,omitempty"`
	Digest       string           `json:"digest,omitempty"`
	Artifact     *AdapterArtifact `json:"artifact,omitempty"`
	AdapterShape json.RawMessage  `json:"adapter_shape,omitempty"`
	CreatedAt    time.Time        `json:"created_at"`
	UpdatedAt    time.Time        `json:"updated_at"`
	Error        string           `json:"error,omitempty"`
}

// StartRoundRequest is the body of POST /v1/federation/rounds.
type StartRoundRequest struct {
	RoundID      string          `json:"round_id"`
	Participants []string        `json:"participants"`
	Strategy     string          `json:"strategy"`
	BaseModel    string          `json:"base_model"`
	Dimension    int             `json:"dimension"`
	F            int             `json:"f"`
	M            int             `json:"m"`
	AdapterShape json.RawMessage `json:"adapter_shape"`
}

// SubmitUpdateRequest is the body of POST .../updates. Vector is stored only
// as an update; no data fields are accepted by the coordinator.
type SubmitUpdateRequest struct {
	ClientID string    `json:"client_id"`
	Vector   []float64 `json:"vector"`
	Digest   string    `json:"digest"`
}

// UpdateResult is the body of a successful update submission.
type UpdateResult struct {
	RoundID  string `json:"round_id"`
	Status   Status `json:"status"`
	Accepted int    `json:"accepted"`
	Expected int    `json:"expected"`
}

// CompleteResponse is the body of a successful complete request.
type CompleteResponse struct {
	RoundID   string    `json:"round_id"`
	Status    Status    `json:"status"`
	Strategy  Strategy  `json:"strategy"`
	Accepted  int       `json:"accepted"`
	Selected  []int     `json:"selected"`
	Aggregate []float64 `json:"aggregate"`
	Digest    string    `json:"digest"`
}

// Coordinator owns all rounds. It is safe for concurrent use: every mutation
// and read takes the same lock, so the in-memory state cannot be observed
// mid-transition.
type Coordinator struct {
	mu     sync.RWMutex
	rounds map[string]*round
}

// round is the internal state for one round. It is never exposed directly;
// snapshotRoundLocked copies it into a Round value.
type round struct {
	id              string
	strategy        Strategy
	baseModel       string
	dimension       int
	f               int
	m               int
	adapterShape    json.RawMessage
	participants    []string
	createdAt       time.Time
	updatedAt       time.Time
	status          Status
	updates         map[string][]float64
	selected        []int
	aggregate       []float64
	aggregateDigest string
	artifact        *AdapterArtifact
	failure         string
}

// NewCoordinator returns an empty coordinator. Rounds live only in memory.
func NewCoordinator() *Coordinator {
	return &Coordinator{rounds: make(map[string]*round)}
}

// StartRound validates a start-round request and creates the round in the
// planned state. A duplicate round_id is rejected with 409; invalid bodies,
// strategies, participants, dimensions, and parameters are 400.
func (c *Coordinator) StartRound(req StartRoundRequest) (*Round, error) {
	if strings.TrimSpace(req.RoundID) == "" {
		return nil, newAPIError(CodeInvalidRequest, "round_id is required", 400)
	}
	if len(req.Participants) == 0 {
		return nil, newAPIError(CodeInvalidParticipants, "participants must contain between 2 and 5 client ids", 400)
	}
	if len(req.Participants) < 2 || len(req.Participants) > 5 {
		return nil, newAPIError(CodeInvalidParticipants,
			fmt.Sprintf("participants must contain between 2 and 5 client ids, got %d", len(req.Participants)), 400)
	}
	seen := make(map[string]struct{}, len(req.Participants))
	for _, id := range req.Participants {
		if strings.TrimSpace(id) == "" {
			return nil, newAPIError(CodeInvalidParticipants, "participants must be non-empty client ids", 400)
		}
		if _, exists := seen[id]; exists {
			return nil, newAPIError(CodeInvalidParticipants, fmt.Sprintf("duplicate participant %q", id), 400)
		}
		seen[id] = struct{}{}
	}

	strategy, err := parseStrategy(req.Strategy)
	if err != nil {
		return nil, err
	}
	if strings.TrimSpace(req.BaseModel) == "" {
		return nil, newAPIError(CodeInvalidRequest, "base_model is required", 400)
	}
	if req.Dimension <= 0 {
		return nil, newAPIError(CodeInvalidParameters, fmt.Sprintf("dimension must be a positive integer, got %d", req.Dimension), 400)
	}
	if req.F < 0 {
		return nil, newAPIError(CodeInvalidParameters, fmt.Sprintf("f must be non-negative, got %d", req.F), 400)
	}
	if req.M < 0 {
		return nil, newAPIError(CodeInvalidParameters, fmt.Sprintf("m must be non-negative, got %d", req.M), 400)
	}
	if req.M > len(req.Participants) {
		return nil, newAPIError(CodeInvalidParameters,
			fmt.Sprintf("m must not exceed the number of participants (%d), got %d", len(req.Participants), req.M), 400)
	}
	if err := validateAdapterShape(req.AdapterShape); err != nil {
		return nil, err
	}

	c.mu.Lock()
	defer c.mu.Unlock()
	if _, exists := c.rounds[req.RoundID]; exists {
		return nil, newAPIError(CodeDuplicateRoundID, fmt.Sprintf("round %q already exists", req.RoundID), 409)
	}

	now := time.Now().UTC()
	participants := append([]string(nil), req.Participants...)
	r := &round{
		id:           req.RoundID,
		strategy:     strategy,
		baseModel:    req.BaseModel,
		dimension:    req.Dimension,
		f:            req.F,
		m:            req.M,
		adapterShape: append(json.RawMessage(nil), req.AdapterShape...),
		participants: participants,
		createdAt:    now,
		updatedAt:    now,
		status:       StatusPlanned,
		updates:      make(map[string][]float64, len(participants)),
	}
	c.rounds[req.RoundID] = r
	return c.snapshotRoundLocked(r), nil
}

// SubmitUpdate validates and stores one update. The first accepted update
// moves the round from planned to running. Dimension mismatches and
// non-finite values return 422 and fail the round; digest mismatches return
// 409 and fail the round (tamper/replay guard). Duplicate clients and unknown
// participants return 409 without failing the round: they are rejected
// requests, not corrupting state.
func (c *Coordinator) SubmitUpdate(roundID string, req SubmitUpdateRequest) (*UpdateResult, error) {
	if strings.TrimSpace(req.ClientID) == "" {
		return nil, newAPIError(CodeInvalidRequest, "client_id is required", 400)
	}
	if req.Vector == nil {
		return nil, newAPIError(CodeInvalidRequest, "vector is required", 400)
	}
	if strings.TrimSpace(req.Digest) == "" {
		return nil, newAPIError(CodeInvalidRequest, "digest is required", 400)
	}

	c.mu.Lock()
	defer c.mu.Unlock()

	r, ok := c.rounds[roundID]
	if !ok {
		return nil, newAPIError(CodeRoundNotFound, fmt.Sprintf("round %q not found", roundID), 404)
	}
	if r.status != StatusPlanned && r.status != StatusRunning {
		return nil, newAPIError(CodeInvalidState,
			fmt.Sprintf("round %q is %s; updates are not accepted", roundID, r.status), 409)
	}
	if _, exists := r.updates[req.ClientID]; exists {
		return nil, newAPIError(CodeDuplicateClient,
			fmt.Sprintf("client %q already submitted an update to round %q", req.ClientID, roundID), 409)
	}
	participant := false
	for _, id := range r.participants {
		if id == req.ClientID {
			participant = true
			break
		}
	}
	if !participant {
		return nil, newAPIError(CodeUnknownParticipant,
			fmt.Sprintf("client %q is not a participant of round %q", req.ClientID, roundID), 409)
	}
	if len(req.Vector) != r.dimension {
		r.failLocked(fmt.Sprintf("update from client %q has dimension %d, want %d", req.ClientID, len(req.Vector), r.dimension))
		return nil, newAPIError(CodeDimensionMismatch,
			fmt.Sprintf("update from client %q has dimension %d, want %d", req.ClientID, len(req.Vector), r.dimension), 422)
	}
	for i, value := range req.Vector {
		if math.IsNaN(value) || math.IsInf(value, 0) {
			r.failLocked(fmt.Sprintf("update from client %q has non-finite value at index %d", req.ClientID, i))
			return nil, newAPIError(CodeNonFiniteValue,
				fmt.Sprintf("update from client %q contains a non-finite value at index %d", req.ClientID, i), 422)
		}
	}
	expected := Digest(req.Vector)
	if subtle.ConstantTimeCompare([]byte(strings.ToLower(req.Digest)), []byte(expected)) != 1 {
		r.failLocked(fmt.Sprintf("digest mismatch for client %q in round %q", req.ClientID, roundID))
		return nil, newAPIError(CodeDigestMismatch,
			fmt.Sprintf("digest mismatch for client %q in round %q", req.ClientID, roundID), 409)
	}

	r.updates[req.ClientID] = append([]float64(nil), req.Vector...)
	if r.status == StatusPlanned {
		r.status = StatusRunning
	}
	r.updatedAt = time.Now().UTC()
	return &UpdateResult{
		RoundID:  roundID,
		Status:   r.status,
		Accepted: len(r.updates),
		Expected: len(r.participants),
	}, nil
}

// CompleteRound requires an update from every participant, computes the
// aggregate with the round strategy, and transitions the round to aggregated.
// Missing updates return 409 and fail the round; a non-finite aggregate or an
// invalid MultiKrum configuration returns 422 and fails the round.
func (c *Coordinator) CompleteRound(roundID string) (*Round, error) {
	c.mu.Lock()
	defer c.mu.Unlock()

	r, ok := c.rounds[roundID]
	if !ok {
		return nil, newAPIError(CodeRoundNotFound, fmt.Sprintf("round %q not found", roundID), 404)
	}
	switch r.status {
	case StatusAggregated, StatusPublished:
		return nil, newAPIError(CodeInvalidState,
			fmt.Sprintf("round %q is %s; complete requires planned or running", roundID, r.status), 409)
	case StatusFailed:
		return nil, newAPIError(CodeInvalidState, fmt.Sprintf("round %q has failed", roundID), 409)
	}

	for _, clientID := range r.participants {
		if _, ok := r.updates[clientID]; !ok {
			r.failLocked(fmt.Sprintf("missing update from client %q", clientID))
			return nil, newAPIError(CodeMissingUpdates,
				fmt.Sprintf("round %q cannot complete: missing update from client %q", roundID, clientID), 409)
		}
	}

	updates := make([][]float64, len(r.participants))
	for i, clientID := range r.participants {
		updates[i] = r.updates[clientID]
	}
	aggregate, selected, err := aggregateRound(r.strategy, updates, r.f, r.m)
	if err != nil {
		var apiErr *APIError
		if errors.As(err, &apiErr) {
			r.failLocked(apiErr.Message)
			return nil, apiErr
		}
		r.failLocked(err.Error())
		return nil, newAPIError(CodeAggregationFailed, err.Error(), 422)
	}

	r.aggregate = aggregate
	r.selected = selected
	r.aggregateDigest = Digest(aggregate)
	r.status = StatusAggregated
	r.updatedAt = time.Now().UTC()
	return c.snapshotRoundLocked(r), nil
}

// PublishRound builds the adapter artifact from the aggregated update and
// transitions the round to published. Publishing requires status aggregated;
// publishing twice returns 409.
func (c *Coordinator) PublishRound(roundID string) (*AdapterArtifact, error) {
	c.mu.Lock()
	defer c.mu.Unlock()

	r, ok := c.rounds[roundID]
	if !ok {
		return nil, newAPIError(CodeRoundNotFound, fmt.Sprintf("round %q not found", roundID), 404)
	}
	if r.artifact != nil {
		return nil, newAPIError(CodeAlreadyPublished, fmt.Sprintf("round %q has already been published", roundID), 409)
	}
	if r.status != StatusAggregated {
		return nil, newAPIError(CodeInvalidState,
			fmt.Sprintf("round %q is %s; publish requires status aggregated", roundID, r.status), 409)
	}

	created := time.Now().UTC()
	artifact := &AdapterArtifact{
		Schema:       SchemaAdapter,
		RoundID:      r.id,
		Strategy:     r.strategy,
		BaseModel:    r.baseModel,
		Dimension:    r.dimension,
		AdapterShape: append(json.RawMessage(nil), r.adapterShape...),
		Selected:     append([]int(nil), r.selected...),
		Vector:       append([]float64(nil), r.aggregate...),
		Digest:       r.aggregateDigest,
		CreatedAt:    created,
	}
	r.artifact = artifact
	r.status = StatusPublished
	r.updatedAt = created
	return cloneArtifact(artifact), nil
}

// GetRound returns a snapshot of the round state, or 404 when the round does
// not exist. The individual update vectors are never included.
func (c *Coordinator) GetRound(roundID string) (*Round, error) {
	c.mu.RLock()
	defer c.mu.RUnlock()
	r, ok := c.rounds[roundID]
	if !ok {
		return nil, newAPIError(CodeRoundNotFound, fmt.Sprintf("round %q not found", roundID), 404)
	}
	return c.snapshotRoundLocked(r), nil
}

// Digest returns the contract digest for vector: "sha256:" followed by the
// lowercase hex SHA-256 over the little-endian float64 bytes of each element,
// in order (8 bytes per element).
func Digest(vector []float64) string {
	sum := sha256.New()
	for _, value := range vector {
		var buf [8]byte
		binary.LittleEndian.PutUint64(buf[:], math.Float64bits(value))
		_, _ = sum.Write(buf[:])
	}
	return "sha256:" + hex.EncodeToString(sum.Sum(nil))
}

func parseStrategy(raw string) (Strategy, error) {
	strategy := Strategy(raw)
	if _, ok := validStrategies[strategy]; !ok {
		return "", newAPIError(CodeInvalidStrategy,
			fmt.Sprintf("strategy must be one of fedavg, median, trimmed_mean, multikrum, got %q", raw), 400)
	}
	return strategy, nil
}

func validateAdapterShape(raw json.RawMessage) error {
	if len(raw) == 0 {
		return nil
	}
	trimmed := bytes.TrimSpace(raw)
	if string(trimmed) == "null" {
		return nil
	}
	var shape map[string]json.RawMessage
	if err := json.Unmarshal(trimmed, &shape); err != nil {
		return newAPIError(CodeInvalidRequest, "adapter_shape must be a JSON object of tensor shapes", 400)
	}
	return nil
}

// aggregateRound computes the strategy aggregate over updates ordered by the
// round's participant order. It returns the aggregate vector and the selected
// indices (participant-order indices). For MultiKrum the selection comes from
// flagg.MultiKrumAggregate; trimmed_mean reports all indices because the
// contract's default for non-MultiKrum strategies is all indices (it permits
// retained indices, but all is the documented default and avoids per-coordinate
// tie ambiguity).
func aggregateRound(strategy Strategy, updates [][]float64, f, m int) ([]float64, []int, error) {
	n := len(updates)
	if n == 0 {
		return nil, nil, newAPIError(CodeInvalidState, "cannot aggregate an empty round", 422)
	}
	dim := len(updates[0])
	for i, update := range updates {
		if len(update) != dim {
			return nil, nil, newAPIError(CodeDimensionMismatch,
				fmt.Sprintf("update %d has dimension %d, want %d", i, len(update), dim), 422)
		}
	}

	switch strategy {
	case StrategyFedAvg:
		aggregate := make([]float64, dim)
		for _, update := range updates {
			for j, value := range update {
				aggregate[j] += value
			}
		}
		for j := range aggregate {
			aggregate[j] /= float64(n)
		}
		if !allFinite(aggregate) {
			return nil, nil, newAPIError(CodeNonFiniteAggregate, "fedavg produced a non-finite aggregate", 422)
		}
		return aggregate, allIndices(n), nil

	case StrategyMedian:
		aggregate := make([]float64, dim)
		for j := 0; j < dim; j++ {
			values := make([]float64, n)
			for i, update := range updates {
				values[i] = update[j]
			}
			sort.Float64s(values)
			if n%2 == 1 {
				aggregate[j] = values[n/2]
			} else {
				// Contract: average the two middle values for even n.
				aggregate[j] = (values[n/2-1] + values[n/2]) / 2
			}
		}
		if !allFinite(aggregate) {
			return nil, nil, newAPIError(CodeNonFiniteAggregate, "median produced a non-finite aggregate", 422)
		}
		return aggregate, allIndices(n), nil

	case StrategyTrimmedMean:
		if n < 2*f+1 {
			return nil, nil, newAPIError(CodeInvalidParameters,
				fmt.Sprintf("trimmed_mean requires n >= 2f+1 (n=%d f=%d)", n, f), 422)
		}
		aggregate := make([]float64, dim)
		retained := n - 2*f
		for j := 0; j < dim; j++ {
			values := make([]float64, n)
			for i, update := range updates {
				values[i] = update[j]
			}
			sort.Float64s(values)
			sum := 0.0
			for _, value := range values[f : n-f] {
				sum += value
			}
			aggregate[j] = sum / float64(retained)
		}
		if !allFinite(aggregate) {
			return nil, nil, newAPIError(CodeNonFiniteAggregate, "trimmed_mean produced a non-finite aggregate", 422)
		}
		return aggregate, allIndices(n), nil

	case StrategyMultiKrum:
		if n <= 2*f+2 {
			return nil, nil, newAPIError(CodeInvalidMultikrum,
				fmt.Sprintf("multikrum requires n > 2f+2 (n=%d f=%d)", n, f), 422)
		}
		if m != 0 && m > n-f {
			return nil, nil, newAPIError(CodeInvalidMultikrum,
				fmt.Sprintf("multikrum m=%d is invalid: it must be 0 (default n-f-2=%d) or at most n-f=%d",
					m, n-f-2, n-f), 422)
		}
		mean, selected, _, err := flagg.MultiKrumAggregate(updates, f, m)
		if err != nil {
			return nil, nil, newAPIError(CodeInvalidMultikrum,
				fmt.Sprintf("multikrum aggregation failed: %v", err), 422)
		}
		if !allFinite(mean) {
			return nil, nil, newAPIError(CodeNonFiniteAggregate, "multikrum produced a non-finite aggregate", 422)
		}
		// Report selected indices in ascending participant order; the aggregate
		// is the mean over exactly that set.
		sorted := append([]int(nil), selected...)
		sort.Ints(sorted)
		return mean, sorted, nil

	default:
		return nil, nil, newAPIError(CodeInvalidStrategy, fmt.Sprintf("unsupported strategy %q", strategy), 400)
	}
}

func allFinite(values []float64) bool {
	for _, value := range values {
		if math.IsNaN(value) || math.IsInf(value, 0) {
			return false
		}
	}
	return true
}

func allIndices(n int) []int {
	indices := make([]int, n)
	for i := range indices {
		indices[i] = i
	}
	return indices
}

func (c *Coordinator) snapshotRoundLocked(r *round) *Round {
	participants := make([]Participant, len(r.participants))
	for i, clientID := range r.participants {
		participants[i] = Participant{ClientID: clientID}
	}
	artifact := (*AdapterArtifact)(nil)
	if r.artifact != nil {
		artifact = cloneArtifact(r.artifact)
	}
	return &Round{
		RoundID:      r.id,
		Status:       r.status,
		Strategy:     r.strategy,
		BaseModel:    r.baseModel,
		Dimension:    r.dimension,
		F:            r.f,
		M:            r.m,
		Participants: participants,
		Accepted:     len(r.updates),
		Expected:     len(r.participants),
		Selected:     append([]int(nil), r.selected...),
		Aggregate:    append([]float64(nil), r.aggregate...),
		Digest:       r.aggregateDigest,
		Artifact:     artifact,
		AdapterShape: append(json.RawMessage(nil), r.adapterShape...),
		CreatedAt:    r.createdAt,
		UpdatedAt:    r.updatedAt,
		Error:        r.failure,
	}
}

func (r *round) failLocked(message string) {
	r.status = StatusFailed
	r.failure = message
	r.updatedAt = time.Now().UTC()
}

func cloneArtifact(artifact *AdapterArtifact) *AdapterArtifact {
	if artifact == nil {
		return nil
	}
	clone := *artifact
	clone.Selected = append([]int(nil), artifact.Selected...)
	clone.Vector = append([]float64(nil), artifact.Vector...)
	clone.AdapterShape = append(json.RawMessage(nil), artifact.AdapterShape...)
	return &clone
}
