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
	"crypto/hmac"
	"crypto/sha256"
	"crypto/subtle"
	"encoding/base64"
	"encoding/binary"
	"encoding/hex"
	"encoding/json"
	"errors"
	"fmt"
	"math"
	"net/http"
	"os"
	"path/filepath"
	"sort"
	"strconv"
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
	CodeInvalidSignature    = "invalid_signature"
	CodePersistenceFailed   = "persistence_failed"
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
// never contains training data. When FL_ARTIFACT_KEY is set the artifact also
// carries signature_payload/signature/key_id (see signArtifact); when it is
// unset those fields are omitted so the 2D harness artifact shape is unchanged.
type AdapterArtifact struct {
	Schema       string          `json:"schema"`
	RoundID      string          `json:"round_id"`
	Strategy     Strategy        `json:"strategy"`
	BaseModel    string          `json:"base_model"`
	Dimension    int             `json:"dimension"`
	AdapterShape json.RawMessage `json:"adapter_shape"`
	AdapterA     json.RawMessage `json:"adapter_a,omitempty"`
	Selected     []int           `json:"selected"`
	Vector       []float64       `json:"vector"`
	Digest       string          `json:"digest"`
	CreatedAt    time.Time       `json:"created_at"`
	Signature    string          `json:"signature,omitempty"`
	KeyID        string          `json:"key_id,omitempty"`
	// SignaturePayload is the base64url encoding of the exact canonical JSON
	// bytes that were signed (the artifact with the three signature fields
	// omitted). It lets an external verifier HMAC the signed bytes and compare
	// the decoded object with the artifact.
	SignaturePayload string `json:"signature_payload,omitempty"`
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
	AdapterA     json.RawMessage  `json:"adapter_a,omitempty"`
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
	// AdapterA is the nested 4x16 (or adapter_shape.a-shaped) shared LoRA
	// A matrix. Optional for the 2D harness, required by the real path; when
	// present it must be finite, rectangular, and shaped exactly adapter_shape.a.
	AdapterA json.RawMessage `json:"adapter_a"`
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
	adapterA        json.RawMessage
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

// Coordinator owns all rounds. It is safe for concurrent use: every mutation
// and read takes the same lock, so the in-memory state cannot be observed
// mid-transition.
//
// store may be nil for pure in-memory mode (the 2D harness default). When set,
// every state change is written atomically and the rounds are loaded on the
// next NewCoordinatorWithOptions call. artifactKey enables HMAC signing of
// published artifacts; when nil/empty artifacts are unsigned and the signature
// fields are omitted.
type Coordinator struct {
	mu          sync.RWMutex
	rounds      map[string]*round
	store       *stateStore
	artifactKey []byte
}

// NewCoordinator returns an empty, in-memory, unsigned coordinator. Rounds
// live only in memory. Use NewCoordinatorWithOptions for persistence/signing.
func NewCoordinator() *Coordinator {
	return &Coordinator{rounds: make(map[string]*round)}
}

// Options configures a coordinator. StateDir enables durable JSON snapshots;
// ArtifactKey enables HMAC-SHA256 artifact signing. Empty values disable that
// feature (the 2D harness runs with both empty).
type Options struct {
	StateDir    string
	ArtifactKey []byte
}

// NewCoordinatorWithOptions returns a coordinator loaded from opts.StateDir (or
// empty when unset) and configured with opts.ArtifactKey. A corrupt or invalid
// state file is a hard error so a restart fails closed instead of silently
// dropping published rounds. When StateDir is set but empty/absent the store is
// created and an initial snapshot is written with mode 0600 inside a 0700 dir.
func NewCoordinatorWithOptions(opts Options) (*Coordinator, error) {
	coordinator := &Coordinator{
		rounds:      make(map[string]*round),
		artifactKey: append([]byte(nil), opts.ArtifactKey...),
	}
	if opts.StateDir == "" {
		return coordinator, nil
	}
	store, err := openStateStore(opts.StateDir)
	if err != nil {
		return nil, err
	}
	state, err := store.load(opts.ArtifactKey)
	if err != nil {
		return nil, err
	}
	if err := coordinator.restoreStateLocked(state); err != nil {
		return nil, err
	}
	coordinator.store = store
	if _, err := os.Stat(store.path); errors.Is(err, os.ErrNotExist) {
		// Establish the durable file (and its 0600 permissions) even when the
		// restored state is empty.
		if err := store.save(state); err != nil {
			return nil, fmt.Errorf("persist initial state: %w", err)
		}
	}
	return coordinator, nil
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
	if product, ok, err := adapterShapeProduct(req.AdapterShape); err != nil {
		return nil, err
	} else if ok && product != req.Dimension {
		return nil, newAPIError(CodeInvalidRequest,
			fmt.Sprintf("dimension %d does not match flattened adapter_shape.b length %d", req.Dimension, product), 400)
	}
	adapterA, err := validateAdapterA(req.AdapterA, req.AdapterShape)
	if err != nil {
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
		adapterA:     adapterA,
		participants: participants,
		createdAt:    now,
		updatedAt:    now,
		status:       StatusPlanned,
		updates:      make(map[string][]float64, len(participants)),
	}
	c.rounds[req.RoundID] = r
	if err := c.saveStateLocked(); err != nil {
		delete(c.rounds, req.RoundID)
		return nil, newAPIError(CodePersistenceFailed, err.Error(), http.StatusInternalServerError)
	}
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

	before := cloneRound(r)
	r.updates[req.ClientID] = append([]float64(nil), req.Vector...)
	if r.status == StatusPlanned {
		r.status = StatusRunning
	}
	r.updatedAt = time.Now().UTC()
	if err := c.saveStateLocked(); err != nil {
		c.rounds[roundID] = before
		return nil, newAPIError(CodePersistenceFailed, err.Error(), http.StatusInternalServerError)
	}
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
	before := cloneRound(r)
	aggregate, selected, err := aggregateRound(r.strategy, updates, r.f, r.m)
	if err != nil {
		var apiErr *APIError
		if errors.As(err, &apiErr) {
			r.failLocked(apiErr.Message)
			if saveErr := c.saveStateLocked(); saveErr != nil {
				c.rounds[roundID] = before
				return nil, newAPIError(CodePersistenceFailed, saveErr.Error(), http.StatusInternalServerError)
			}
			return nil, apiErr
		}
		r.failLocked(err.Error())
		if saveErr := c.saveStateLocked(); saveErr != nil {
			c.rounds[roundID] = before
			return nil, newAPIError(CodePersistenceFailed, saveErr.Error(), http.StatusInternalServerError)
		}
		return nil, newAPIError(CodeAggregationFailed, err.Error(), 422)
	}

	r.aggregate = aggregate
	r.selected = selected
	r.aggregateDigest = Digest(aggregate)
	r.status = StatusAggregated
	r.updatedAt = time.Now().UTC()
	if err := c.saveStateLocked(); err != nil {
		c.rounds[roundID] = before
		return nil, newAPIError(CodePersistenceFailed, err.Error(), http.StatusInternalServerError)
	}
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
		AdapterA:     append(json.RawMessage(nil), r.adapterA...),
		Selected:     append([]int(nil), r.selected...),
		Vector:       append([]float64(nil), r.aggregate...),
		Digest:       r.aggregateDigest,
		CreatedAt:    created,
	}
	if len(c.artifactKey) > 0 {
		payload, signature, keyID, err := signArtifact(artifact, c.artifactKey)
		if err != nil {
			return nil, newAPIError(CodeAggregationFailed, "cannot sign artifact: "+err.Error(), http.StatusInternalServerError)
		}
		artifact.SignaturePayload = payload
		artifact.Signature = signature
		artifact.KeyID = keyID
	}
	before := cloneRound(r)
	r.artifact = artifact
	r.status = StatusPublished
	r.updatedAt = created
	if err := c.saveStateLocked(); err != nil {
		c.rounds[roundID] = before
		return nil, newAPIError(CodePersistenceFailed, err.Error(), http.StatusInternalServerError)
	}
	return cloneArtifact(artifact), nil
}

// GetRound returns a snapshot of the round state, or 404 when the round does
// not exist. The individual update vectors are never included. When a publish
// key is configured, a published artifact's signature is re-verified here so a
// corrupted or tampered artifact cannot be read back as valid.
func (c *Coordinator) GetRound(roundID string) (*Round, error) {
	c.mu.RLock()
	defer c.mu.RUnlock()
	r, ok := c.rounds[roundID]
	if !ok {
		return nil, newAPIError(CodeRoundNotFound, fmt.Sprintf("round %q not found", roundID), 404)
	}
	if err := c.verifyStoredArtifactLocked(r); err != nil {
		return nil, err
	}
	return c.snapshotRoundLocked(r), nil
}

// verifyStoredArtifactLocked checks a published artifact against the
// coordinator's signing key (or rejects a signed artifact when no key is
// configured). The caller must hold c.mu.
func (c *Coordinator) verifyStoredArtifactLocked(r *round) error {
	if r.artifact == nil {
		return nil
	}
	if len(c.artifactKey) > 0 {
		return verifyArtifactSignature(r.artifact, c.artifactKey)
	}
	if r.artifact.Signature != "" || r.artifact.KeyID != "" || r.artifact.SignaturePayload != "" {
		return newAPIError(CodeInvalidSignature,
			fmt.Sprintf("round %q contains a signed artifact but FL_ARTIFACT_KEY is not configured", r.id),
			http.StatusConflict)
	}
	return nil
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
		AdapterA:     append(json.RawMessage(nil), r.adapterA...),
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
	clone.AdapterA = append(json.RawMessage(nil), artifact.AdapterA...)
	return &clone
}

// ---------------------------------------------------------------------------
// Durable snapshots (FL_STATE_DIR)
// ---------------------------------------------------------------------------

const (
	stateSchema   = "mohawk.federation.state"
	stateVersion  = 1
	stateFileName = "state.json"
)

// stateFile is the on-disk snapshot. It contains everything needed to rebuild
// the coordinator's rounds (including updates, aggregates, and published
// artifacts with their signatures) but never training data.
type stateFile struct {
	Schema  string           `json:"schema"`
	Version int              `json:"version"`
	Rounds  []persistedRound `json:"rounds"`
}

// persistedRound is the on-disk form of a round. It mirrors round so a restart
// restores the exact lifecycle state, including published artifacts and their
// signatures.
type persistedRound struct {
	ID              string               `json:"round_id"`
	Strategy        string               `json:"strategy"`
	BaseModel       string               `json:"base_model"`
	Dimension       int                  `json:"dimension"`
	F               int                  `json:"f"`
	M               int                  `json:"m"`
	AdapterShape    json.RawMessage      `json:"adapter_shape"`
	AdapterA        json.RawMessage      `json:"adapter_a,omitempty"`
	Participants    []string             `json:"participants"`
	Status          string               `json:"status"`
	CreatedAt       time.Time            `json:"created_at"`
	UpdatedAt       time.Time            `json:"updated_at"`
	Updates         map[string][]float64 `json:"updates"`
	Selected        []int                `json:"selected,omitempty"`
	Aggregate       []float64            `json:"aggregate,omitempty"`
	AggregateDigest string               `json:"digest,omitempty"`
	Artifact        *AdapterArtifact     `json:"artifact,omitempty"`
	Failure         string               `json:"error,omitempty"`
}

// stateStore atomically persists one JSON snapshot per state directory.
type stateStore struct {
	dir  string
	path string
}

func openStateStore(dir string) (*stateStore, error) {
	if err := os.MkdirAll(dir, 0o700); err != nil {
		return nil, fmt.Errorf("create state directory %s: %w", dir, err)
	}
	info, err := os.Stat(dir)
	if err != nil {
		return nil, fmt.Errorf("stat state directory %s: %w", dir, err)
	}
	if !info.IsDir() {
		return nil, fmt.Errorf("state path %s is not a directory", dir)
	}
	// The Beta contract asks for 0700 directories. Tighten an existing
	// directory when we own it; a filesystem that ignores modes is not fatal.
	_ = os.Chmod(dir, 0o700)
	return &stateStore{dir: dir, path: filepath.Join(dir, stateFileName)}, nil
}

func (s *stateStore) load(artifactKey []byte) (*stateFile, error) {
	data, err := os.ReadFile(s.path)
	if errors.Is(err, os.ErrNotExist) {
		return &stateFile{Schema: stateSchema, Version: stateVersion, Rounds: []persistedRound{}}, nil
	}
	if err != nil {
		return nil, fmt.Errorf("read state %s: %w", s.path, err)
	}
	trimmed := bytes.TrimSpace(data)
	if len(trimmed) == 0 {
		return nil, fmt.Errorf("state %s is empty or corrupt (expected a JSON snapshot)", s.path)
	}
	var state stateFile
	if err := json.Unmarshal(trimmed, &state); err != nil {
		return nil, fmt.Errorf("parse state %s: corrupt or invalid JSON: %w", s.path, err)
	}
	if state.Schema != stateSchema || state.Version != stateVersion {
		return nil, fmt.Errorf("state %s has schema %q version %d, want %q version %d",
			s.path, state.Schema, state.Version, stateSchema, stateVersion)
	}
	if state.Rounds == nil {
		state.Rounds = []persistedRound{}
	}
	for index := range state.Rounds {
		if err := validatePersistedRound(&state.Rounds[index], artifactKey); err != nil {
			return nil, fmt.Errorf("state %s round %d (%q): %w", s.path, index, state.Rounds[index].ID, err)
		}
	}
	return &state, nil
}

// save writes the snapshot atomically: a 0600 temp file in the same directory
// is fsynced and renamed over the state file, with the directory fsynced
// afterwards. Readers therefore see either the old complete file or the new
// complete file, never a partial one.
func (s *stateStore) save(state *stateFile) error {
	data, err := json.MarshalIndent(state, "", "  ")
	if err != nil {
		return fmt.Errorf("encode state: %w", err)
	}
	data = append(data, '\n')
	tmp, err := os.CreateTemp(s.dir, ".state-*.tmp")
	if err != nil {
		return fmt.Errorf("create temp state: %w", err)
	}
	tmpName := tmp.Name()
	cleanup := func() {
		_ = tmp.Close()
		_ = os.Remove(tmpName)
	}
	if err := tmp.Chmod(0o600); err != nil {
		cleanup()
		return fmt.Errorf("chmod temp state: %w", err)
	}
	if _, err := tmp.Write(data); err != nil {
		cleanup()
		return fmt.Errorf("write temp state: %w", err)
	}
	if err := tmp.Sync(); err != nil {
		cleanup()
		return fmt.Errorf("sync temp state: %w", err)
	}
	if err := tmp.Close(); err != nil {
		cleanup()
		return fmt.Errorf("close temp state: %w", err)
	}
	if err := os.Rename(tmpName, s.path); err != nil {
		cleanup()
		return fmt.Errorf("replace state %s: %w", s.path, err)
	}
	if dir, err := os.Open(s.dir); err == nil {
		_ = dir.Sync()
		_ = dir.Close()
	}
	return nil
}

// validatePersistedRound rejects state that cannot be trusted: bad shapes,
// missing updates, digest mismatches, unsigned/published artifacts, and
// signature failures. It normalizes AdapterA to compact JSON.
func validatePersistedRound(p *persistedRound, artifactKey []byte) error {
	if strings.TrimSpace(p.ID) == "" {
		return errors.New("round_id is required")
	}
	if _, err := parseStrategy(p.Strategy); err != nil {
		return fmt.Errorf("strategy: %w", err)
	}
	if strings.TrimSpace(p.BaseModel) == "" {
		return errors.New("base_model is required")
	}
	if p.Dimension <= 0 {
		return fmt.Errorf("dimension must be positive, got %d", p.Dimension)
	}
	if p.F < 0 {
		return fmt.Errorf("f must be non-negative, got %d", p.F)
	}
	if len(p.Participants) < 2 || len(p.Participants) > 5 {
		return fmt.Errorf("participants must contain 2-5 ids, got %d", len(p.Participants))
	}
	if p.M < 0 || p.M > len(p.Participants) {
		return fmt.Errorf("m=%d is invalid for %d participants", p.M, len(p.Participants))
	}
	seen := make(map[string]struct{}, len(p.Participants))
	for _, id := range p.Participants {
		if strings.TrimSpace(id) == "" {
			return errors.New("participants contains an empty id")
		}
		if _, duplicate := seen[id]; duplicate {
			return fmt.Errorf("duplicate participant %q", id)
		}
		seen[id] = struct{}{}
	}

	status := Status(p.Status)
	switch status {
	case StatusPlanned, StatusRunning, StatusAggregated, StatusPublished, StatusFailed:
	default:
		return fmt.Errorf("unknown status %q", p.Status)
	}

	adapterA, err := validateAdapterA(p.AdapterA, p.AdapterShape)
	if err != nil {
		return fmt.Errorf("adapter_a: %w", err)
	}
	p.AdapterA = adapterA

	if status == StatusPlanned && len(p.Updates) != 0 {
		return errors.New("planned round must not contain updates")
	}
	if status != StatusPlanned {
		// Unknown clients are never valid in any non-planned round.
		for clientID := range p.Updates {
			if _, ok := seen[clientID]; !ok {
				return fmt.Errorf("update from unknown client %q", clientID)
			}
		}
		// A running round may legitimately have a subset of updates when the
		// coordinator restarted before it completed; aggregated/published rounds
		// must have every participant's update.
		for clientID, vector := range p.Updates {
			if len(vector) != p.Dimension {
				return fmt.Errorf("update from %q has dimension %d, want %d", clientID, len(vector), p.Dimension)
			}
			for index, value := range vector {
				if math.IsNaN(value) || math.IsInf(value, 0) {
					return fmt.Errorf("update from %q has non-finite value at index %d", clientID, index)
				}
			}
		}
		if status == StatusAggregated || status == StatusPublished {
			for _, clientID := range p.Participants {
				if _, ok := p.Updates[clientID]; !ok {
					return fmt.Errorf("missing update for participant %q", clientID)
				}
			}
			if len(p.Updates) != len(p.Participants) {
				return fmt.Errorf("round has %d updates for %d participants", len(p.Updates), len(p.Participants))
			}
		}
	}

	if status == StatusAggregated && p.Artifact != nil {
		return errors.New("aggregated round must not contain an artifact")
	}
	if status == StatusPublished && p.Artifact == nil {
		return errors.New("published round has no artifact")
	}

	if status == StatusAggregated || status == StatusPublished {
		if len(p.Aggregate) != p.Dimension {
			return fmt.Errorf("aggregate has length %d, want %d", len(p.Aggregate), p.Dimension)
		}
		if !allFinite(p.Aggregate) {
			return errors.New("aggregate contains a non-finite value")
		}
		if p.AggregateDigest != Digest(p.Aggregate) {
			return errors.New("aggregate digest does not match the aggregate vector")
		}
		if p.Strategy != string(StrategyMultiKrum) && len(p.Selected) != len(p.Participants) {
			return fmt.Errorf("selected = %v, want all %d participant indices", p.Selected, len(p.Participants))
		}
		for _, index := range p.Selected {
			if index < 0 || index >= len(p.Participants) {
				return fmt.Errorf("selected index %d is out of range", index)
			}
		}
		if p.Artifact == nil {
			return errors.New("round has no artifact")
		}
		artifact := p.Artifact
		if artifact.RoundID != p.ID {
			return fmt.Errorf("artifact round_id %q, want %q", artifact.RoundID, p.ID)
		}
		if artifact.Dimension != p.Dimension || string(artifact.Strategy) != p.Strategy || artifact.BaseModel != p.BaseModel {
			return errors.New("artifact metadata does not match the round")
		}
		if len(artifact.Vector) != p.Dimension {
			return fmt.Errorf("artifact vector has length %d, want %d", len(artifact.Vector), p.Dimension)
		}
		if !allFinite(artifact.Vector) {
			return errors.New("artifact vector contains a non-finite value")
		}
		if artifact.Digest != Digest(artifact.Vector) {
			return errors.New("artifact digest does not match the artifact vector")
		}
		if !equalFloatSlices(artifact.Vector, p.Aggregate) {
			return errors.New("artifact vector does not match the aggregate")
		}
		if !equalIntSlices(artifact.Selected, p.Selected) {
			return errors.New("artifact selected indices do not match the round")
		}
		if !equalJSONRaw(artifact.AdapterShape, p.AdapterShape) {
			return errors.New("artifact adapter_shape does not match the round")
		}
		if !equalJSONRaw(artifact.AdapterA, p.AdapterA) {
			return errors.New("artifact adapter_a does not match the round")
		}
		if artifact.CreatedAt.IsZero() {
			return errors.New("artifact created_at is zero")
		}
		if len(artifactKey) > 0 {
			if err := verifyArtifactSignature(artifact, artifactKey); err != nil {
				return fmt.Errorf("artifact signature: %w", err)
			}
		} else if artifact.Signature != "" || artifact.KeyID != "" || artifact.SignaturePayload != "" {
			return errors.New("artifact is signed but FL_ARTIFACT_KEY is not configured")
		}
	}
	if status == StatusFailed && strings.TrimSpace(p.Failure) == "" {
		return errors.New("failed round has no error message")
	}
	return nil
}

func restoreRound(p *persistedRound) (*round, error) {
	adapterA, err := validateAdapterA(p.AdapterA, p.AdapterShape)
	if err != nil {
		return nil, fmt.Errorf("adapter_a: %w", err)
	}
	adapterShape := compactJSONRaw(p.AdapterShape)
	artifact := cloneArtifact(p.Artifact)
	if artifact != nil {
		// Normalize the raw matrices to the same compact form as the round so a
		// restored artifact matches the round exactly. The signature covers the
		// compacted canonical JSON, so this does not invalidate it.
		artifact.AdapterShape = adapterShape
		artifact.AdapterA = adapterA
	}
	updates := make(map[string][]float64, len(p.Updates))
	for clientID, vector := range p.Updates {
		updates[clientID] = append([]float64(nil), vector...)
	}
	return &round{
		id:              p.ID,
		strategy:        Strategy(p.Strategy),
		baseModel:       p.BaseModel,
		dimension:       p.Dimension,
		f:               p.F,
		m:               p.M,
		adapterShape:    adapterShape,
		adapterA:        adapterA,
		participants:    append([]string(nil), p.Participants...),
		createdAt:       p.CreatedAt,
		updatedAt:       p.UpdatedAt,
		status:          Status(p.Status),
		updates:         updates,
		selected:        append([]int(nil), p.Selected...),
		aggregate:       append([]float64(nil), p.Aggregate...),
		aggregateDigest: p.AggregateDigest,
		artifact:        artifact,
		failure:         p.Failure,
	}, nil
}

func (c *Coordinator) restoreStateLocked(state *stateFile) error {
	for index := range state.Rounds {
		round, err := restoreRound(&state.Rounds[index])
		if err != nil {
			return fmt.Errorf("round %q: %w", state.Rounds[index].ID, err)
		}
		c.rounds[round.id] = round
	}
	return nil
}

func persistRound(r *round) persistedRound {
	stored := persistedRound{
		ID:              r.id,
		Strategy:        string(r.strategy),
		BaseModel:       r.baseModel,
		Dimension:       r.dimension,
		F:               r.f,
		M:               r.m,
		AdapterShape:    append(json.RawMessage(nil), r.adapterShape...),
		AdapterA:        append(json.RawMessage(nil), r.adapterA...),
		Participants:    append([]string(nil), r.participants...),
		Status:          string(r.status),
		CreatedAt:       r.createdAt,
		UpdatedAt:       r.updatedAt,
		Selected:        append([]int(nil), r.selected...),
		Aggregate:       append([]float64(nil), r.aggregate...),
		AggregateDigest: r.aggregateDigest,
		Artifact:        cloneArtifact(r.artifact),
		Failure:         r.failure,
		Updates:         make(map[string][]float64, len(r.updates)),
	}
	for clientID, vector := range r.updates {
		stored.Updates[clientID] = append([]float64(nil), vector...)
	}
	return stored
}

func (c *Coordinator) stateSnapshotLocked() *stateFile {
	rounds := make([]persistedRound, 0, len(c.rounds))
	for _, round := range c.rounds {
		rounds = append(rounds, persistRound(round))
	}
	// Stable ordering keeps diffs/restarts deterministic.
	sort.Slice(rounds, func(i, j int) bool { return rounds[i].ID < rounds[j].ID })
	return &stateFile{Schema: stateSchema, Version: stateVersion, Rounds: rounds}
}

// saveStateLocked writes the current state. The caller must hold c.mu.
func (c *Coordinator) saveStateLocked() error {
	if c.store == nil {
		return nil
	}
	if err := c.store.save(c.stateSnapshotLocked()); err != nil {
		return fmt.Errorf("persist state: %w", err)
	}
	return nil
}

func cloneRound(r *round) *round {
	clone := *r
	clone.adapterShape = append(json.RawMessage(nil), r.adapterShape...)
	clone.adapterA = append(json.RawMessage(nil), r.adapterA...)
	clone.participants = append([]string(nil), r.participants...)
	clone.updates = make(map[string][]float64, len(r.updates))
	for clientID, vector := range r.updates {
		clone.updates[clientID] = append([]float64(nil), vector...)
	}
	clone.selected = append([]int(nil), r.selected...)
	clone.aggregate = append([]float64(nil), r.aggregate...)
	clone.artifact = cloneArtifact(r.artifact)
	return &clone
}

func equalFloatSlices(left, right []float64) bool {
	if len(left) != len(right) {
		return false
	}
	for index := range left {
		if left[index] != right[index] {
			return false
		}
	}
	return true
}

func equalIntSlices(left, right []int) bool {
	if len(left) != len(right) {
		return false
	}
	for index := range left {
		if left[index] != right[index] {
			return false
		}
	}
	return true
}

// compactJSONRaw returns raw with surrounding/internal whitespace removed,
// or nil/empty input unchanged. It is used to normalize on-disk matrices so
// round and artifact copies compare byte-for-byte after a reload.
func compactJSONRaw(raw json.RawMessage) json.RawMessage {
	trimmed := bytes.TrimSpace(raw)
	if len(trimmed) == 0 {
		return raw
	}
	var buffer bytes.Buffer
	if err := json.Compact(&buffer, trimmed); err != nil {
		return raw
	}
	return json.RawMessage(buffer.Bytes())
}

// equalJSONRaw compares two raw JSON values semantically: whitespace and the
// indentation introduced by on-disk snapshots do not matter, but the values
// and number lexemes must be equivalent. Empty/nil values are equal.
func equalJSONRaw(left, right json.RawMessage) bool {
	left = bytes.TrimSpace(left)
	right = bytes.TrimSpace(right)
	if len(left) == 0 && len(right) == 0 {
		return true
	}
	if len(left) == 0 || len(right) == 0 {
		return false
	}
	var leftBuffer, rightBuffer bytes.Buffer
	if err := json.Compact(&leftBuffer, left); err != nil {
		return false
	}
	if err := json.Compact(&rightBuffer, right); err != nil {
		return false
	}
	return bytes.Equal(leftBuffer.Bytes(), rightBuffer.Bytes())
}

// ---------------------------------------------------------------------------
// adapter_a validation
// ---------------------------------------------------------------------------

// validateAdapterA validates the optional shared A matrix and returns it as
// compact JSON (so persistence and artifacts round-trip exactly). A nil or
// null adapter_a is allowed (the 2D harness omits it) and yields nil. When
// present it must be a finite, rectangular array shaped exactly
// adapter_shape.a; a missing/unparseable adapter_shape is rejected.
func validateAdapterA(raw, adapterShape json.RawMessage) (json.RawMessage, error) {
	trimmed := bytes.TrimSpace(raw)
	if len(trimmed) == 0 || string(trimmed) == "null" {
		return nil, nil
	}
	var matrix [][]float64
	if err := json.Unmarshal(trimmed, &matrix); err != nil {
		return nil, newAPIError(CodeInvalidRequest, "adapter_a must be a JSON array of rows of numbers", 400)
	}
	if len(matrix) == 0 {
		return nil, newAPIError(CodeInvalidRequest, "adapter_a must contain at least one row", 400)
	}
	columns := len(matrix[0])
	if columns == 0 {
		return nil, newAPIError(CodeInvalidRequest, "adapter_a rows must contain at least one column", 400)
	}
	for rowIndex, row := range matrix {
		if len(row) != columns {
			return nil, newAPIError(CodeInvalidRequest,
				fmt.Sprintf("adapter_a must be rectangular: row %d has %d columns, want %d", rowIndex, len(row), columns), 400)
		}
		for columnIndex, value := range row {
			if math.IsNaN(value) || math.IsInf(value, 0) {
				return nil, newAPIError(CodeInvalidRequest,
					fmt.Sprintf("adapter_a has a non-finite value at [%d][%d]", rowIndex, columnIndex), 400)
			}
		}
	}
	expectedRows, expectedColumns, hasShape, err := adapterShapeDimensions(adapterShape)
	if err != nil {
		return nil, err
	}
	if !hasShape {
		return nil, newAPIError(CodeInvalidRequest, "adapter_shape.a is required when adapter_a is provided", 400)
	}
	if len(matrix) != expectedRows || columns != expectedColumns {
		return nil, newAPIError(CodeInvalidRequest,
			fmt.Sprintf("adapter_a has shape [%d %d], want [%d %d] from adapter_shape.a",
				len(matrix), columns, expectedRows, expectedColumns), 400)
	}
	normalized, err := json.Marshal(matrix)
	if err != nil {
		return nil, newAPIError(CodeInvalidRequest, "adapter_a is not valid JSON: "+err.Error(), 400)
	}
	return normalized, nil
}

// adapterShapeProduct returns the flattened length of adapter_shape.b. The
// ok result is false when the shape is absent/null (no constraint); a malformed
// or incomplete shape is an error.
func adapterShapeProduct(adapterShape json.RawMessage) (product int, ok bool, err error) {
	trimmed := bytes.TrimSpace(adapterShape)
	if len(trimmed) == 0 || string(trimmed) == "null" {
		return 0, false, nil
	}
	var shape map[string]json.RawMessage
	if err := json.Unmarshal(trimmed, &shape); err != nil {
		return 0, false, newAPIError(CodeInvalidRequest, "adapter_shape must be a JSON object", 400)
	}
	bRaw, exists := shape["b"]
	if !exists {
		return 0, false, newAPIError(CodeInvalidRequest, "adapter_shape.b is required when adapter_shape is provided", 400)
	}
	var dims []json.RawMessage
	if err := json.Unmarshal(bRaw, &dims); err != nil || len(dims) != 2 {
		return 0, false, newAPIError(CodeInvalidRequest, "adapter_shape.b must be a two-element array [rows, cols]", 400)
	}
	parsed := make([]int, 2)
	for index, raw := range dims {
		value, ok := integralJSONNumber(raw)
		if !ok || value <= 0 {
			return 0, false, newAPIError(CodeInvalidRequest,
				fmt.Sprintf("adapter_shape.b[%d] must be a positive integer, got %s", index, string(raw)), 400)
		}
		parsed[index] = value
	}
	return parsed[0] * parsed[1], true, nil
}

func adapterShapeDimensions(adapterShape json.RawMessage) (rows, columns int, ok bool, err error) {
	trimmed := bytes.TrimSpace(adapterShape)
	if len(trimmed) == 0 || string(trimmed) == "null" {
		return 0, 0, false, nil
	}
	var shape map[string]json.RawMessage
	if err := json.Unmarshal(trimmed, &shape); err != nil {
		return 0, 0, false, newAPIError(CodeInvalidRequest, "adapter_shape must be a JSON object", 400)
	}
	aRaw, exists := shape["a"]
	if !exists {
		return 0, 0, false, nil
	}
	var dims []json.RawMessage
	if err := json.Unmarshal(aRaw, &dims); err != nil || len(dims) != 2 {
		return 0, 0, false, newAPIError(CodeInvalidRequest, "adapter_shape.a must be a two-element array [rows, cols]", 400)
	}
	parsed := make([]int, 2)
	for index, raw := range dims {
		value, ok := integralJSONNumber(raw)
		if !ok || value <= 0 {
			return 0, 0, false, newAPIError(CodeInvalidRequest,
				fmt.Sprintf("adapter_shape.a[%d] must be a positive integer, got %s", index, string(raw)), 400)
		}
		parsed[index] = value
	}
	return parsed[0], parsed[1], true, nil
}

func integralJSONNumber(raw json.RawMessage) (int, bool) {
	text := strings.TrimSpace(string(raw))
	if text == "" {
		return 0, false
	}
	value, err := strconv.ParseFloat(text, 64)
	if err != nil || math.IsNaN(value) || math.IsInf(value, 0) || value != math.Trunc(value) {
		return 0, false
	}
	if value < math.MinInt32 || value > math.MaxInt32 {
		return 0, false
	}
	return int(value), true
}

// ---------------------------------------------------------------------------
// Artifact signing (FL_ARTIFACT_KEY, HMAC-SHA256)
// ---------------------------------------------------------------------------

// artifactKeyID is the first 16 hex characters of SHA-256(key).
func artifactKeyID(key []byte) string {
	sum := sha256.Sum256(key)
	return hex.EncodeToString(sum[:])[:16]
}

// canonicalArtifactJSON returns the exact bytes that are signed: the artifact
// JSON with signature/key_id/signature_payload omitted, keys sorted, compact
// separators, UTF-8. Number lexemes are preserved from the artifact JSON so an
// external verifier recomputing the canonical form (e.g. in Python) gets
// identical bytes for the same values.
func canonicalArtifactJSON(artifact *AdapterArtifact) ([]byte, error) {
	clone := *artifact
	clone.Signature = ""
	clone.KeyID = ""
	clone.SignaturePayload = ""
	raw, err := json.Marshal(&clone)
	if err != nil {
		return nil, fmt.Errorf("encode artifact for canonicalization: %w", err)
	}
	decoder := json.NewDecoder(bytes.NewReader(raw))
	decoder.UseNumber()
	var value any
	if err := decoder.Decode(&value); err != nil {
		return nil, fmt.Errorf("decode artifact for canonicalization: %w", err)
	}
	object, ok := value.(map[string]any)
	if !ok {
		return nil, errors.New("artifact is not a JSON object")
	}
	delete(object, "signature")
	delete(object, "key_id")
	delete(object, "signature_payload")
	var buffer bytes.Buffer
	if err := encodeCanonicalJSON(&buffer, object); err != nil {
		return nil, err
	}
	return buffer.Bytes(), nil
}

// encodeCanonicalJSON writes value with sorted object keys and compact
// separators. Numbers are json.Number lexemes from the artifact JSON, so the
// canonical form is stable and round-trips exactly.
func encodeCanonicalJSON(buffer *bytes.Buffer, value any) error {
	switch typed := value.(type) {
	case nil:
		buffer.WriteString("null")
	case bool:
		if typed {
			buffer.WriteString("true")
		} else {
			buffer.WriteString("false")
		}
	case string:
		appendCanonicalString(buffer, typed)
	case json.Number:
		buffer.WriteString(typed.String())
	case []any:
		buffer.WriteByte('[')
		for index, item := range typed {
			if index > 0 {
				buffer.WriteByte(',')
			}
			if err := encodeCanonicalJSON(buffer, item); err != nil {
				return err
			}
		}
		buffer.WriteByte(']')
	case map[string]any:
		keys := make([]string, 0, len(typed))
		for key := range typed {
			keys = append(keys, key)
		}
		sort.Strings(keys)
		buffer.WriteByte('{')
		for index, key := range keys {
			if index > 0 {
				buffer.WriteByte(',')
			}
			appendCanonicalString(buffer, key)
			buffer.WriteByte(':')
			if err := encodeCanonicalJSON(buffer, typed[key]); err != nil {
				return err
			}
		}
		buffer.WriteByte('}')
	default:
		return fmt.Errorf("canonical JSON: unsupported type %T", value)
	}
	return nil
}

// appendCanonicalString appends s as a JSON string without HTML escaping.
func appendCanonicalString(buffer *bytes.Buffer, value string) {
	var escaped strings.Builder
	encoder := json.NewEncoder(&escaped)
	encoder.SetEscapeHTML(false)
	_ = encoder.Encode(value)
	buffer.WriteString(strings.TrimSuffix(escaped.String(), "\n"))
}

// signArtifact computes signature_payload (base64url of the canonical bytes),
// signature (hex HMAC-SHA256 over those bytes), and key_id.
func signArtifact(artifact *AdapterArtifact, key []byte) (payload, signature, keyID string, err error) {
	canonical, err := canonicalArtifactJSON(artifact)
	if err != nil {
		return "", "", "", err
	}
	mac := hmac.New(sha256.New, key)
	_, _ = mac.Write(canonical)
	return base64.URLEncoding.EncodeToString(canonical),
		hex.EncodeToString(mac.Sum(nil)),
		artifactKeyID(key),
		nil
}

// verifyArtifactSignature checks the artifact's signature fields against key:
// the key_id must match, the signature must be a valid HMAC over the stored
// canonical payload, and the stored payload must equal the canonical form of
// the current artifact (so tampering with any signed field is detected).
func verifyArtifactSignature(artifact *AdapterArtifact, key []byte) error {
	if len(key) == 0 {
		return newAPIError(CodeInvalidSignature, "artifact signature verification requires FL_ARTIFACT_KEY", http.StatusConflict)
	}
	if artifact.Signature == "" || artifact.KeyID == "" || artifact.SignaturePayload == "" {
		return newAPIError(CodeInvalidSignature, "artifact is missing signature/key_id/signature_payload", http.StatusConflict)
	}
	if artifact.KeyID != artifactKeyID(key) {
		return newAPIError(CodeInvalidSignature, "artifact key_id does not match FL_ARTIFACT_KEY", http.StatusConflict)
	}
	payload, err := base64.URLEncoding.DecodeString(artifact.SignaturePayload)
	if err != nil {
		payload, err = base64.RawURLEncoding.DecodeString(artifact.SignaturePayload)
		if err != nil {
			return newAPIError(CodeInvalidSignature, "signature_payload is not valid base64url", http.StatusConflict)
		}
	}
	mac := hmac.New(sha256.New, key)
	_, _ = mac.Write(payload)
	expected := hex.EncodeToString(mac.Sum(nil))
	if subtle.ConstantTimeCompare([]byte(expected), []byte(artifact.Signature)) != 1 {
		return newAPIError(CodeInvalidSignature, "artifact signature mismatch", http.StatusConflict)
	}
	canonical, err := canonicalArtifactJSON(artifact)
	if err != nil {
		return newAPIError(CodeInvalidSignature, "cannot re-canonicalize artifact: "+err.Error(), http.StatusConflict)
	}
	if !hmac.Equal(payload, canonical) {
		return newAPIError(CodeInvalidSignature, "signature payload does not match the artifact", http.StatusConflict)
	}
	return nil
}
