// Package placement implements the deterministic placement planner and the
// structural plan validator shared by the control plane and the Gateway.
//
// The validator mirrors crates/mohawk-fabric-core/src/plan.rs: a plan is valid
// when every layer is covered exactly once, with no overlaps, no gaps and no
// shard extending past the model. The planner is deterministic: for a given
// model, layer count, weight and candidate set the emitted plan_id and shard
// layout are stable, and created_at never participates in the plan_id.
package placement

import (
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"errors"
	"fmt"
	"sort"
	"strings"
	"time"
)

// Schema is the bridge schema for a placement plan.
const Schema = "mohawk.placement_plan"

// Mode selects how the planner lays out the model.
type Mode string

const (
	// ModeSharded assigns contiguous, non-overlapping layer ranges to distinct
	// nodes, sorted by node_id. It is the layout shown by the bridge
	// placement_plan example. The Gateway plans sharded layouts for inspection
	// but does not execute them in v1.0 (see docs/API.md).
	ModeSharded Mode = "sharded"
	// ModeReplicas assigns the full model to every eligible node. It is the
	// layout the Gateway uses for execution: each replica can serve the whole
	// request on its own.
	ModeReplicas Mode = "replicas"
)

// Candidate is a node's reported capacity. Healthy false excludes the node from
// planning; an unknown capacity (MaxModelBytes == 0) is only usable when the
// model weight is zero.
type Candidate struct {
	NodeID        string `json:"node_id"`
	MaxLayers     int    `json:"max_layers"`
	MaxModelBytes int64  `json:"max_model_bytes"`
	Transport     string `json:"transport"`
	Healthy       bool   `json:"healthy"`
}

// Shard is one node's contiguous layer range in a plan.
type Shard struct {
	NodeID      string `json:"node_id"`
	LayerStart  int    `json:"layer_start"`
	LayerEnd    int    `json:"layer_end"`
	WeightBytes int64  `json:"weight_bytes"`
	Transport   string `json:"transport"`
}

// Plan is the bridge placement_plan document. The field order and the absence
// of extra fields match bridge/bridge_contract.schema.json so an emitted plan
// validates against the published schema.
type Plan struct {
	Schema      string  `json:"schema"`
	PlanID      string  `json:"plan_id"`
	CreatedAt   string  `json:"created_at"`
	ModelDigest string  `json:"model_digest"`
	TotalLayers int     `json:"total_layers"`
	Nodes       []Shard `json:"nodes"`
}

// BuildOptions is the planner input.
type BuildOptions struct {
	ModelDigest string
	TotalLayers int
	WeightBytes int64
	Mode        Mode
	Candidates  []Candidate
}

// Error is a typed planner error. The control plane maps Code to an HTTP
// status and returns Message verbatim in the JSON error body.
type Error struct {
	Code    string
	Message string
}

func (e *Error) Error() string { return e.Code + ": " + e.Message }

func newError(code, format string, args ...any) *Error {
	return &Error{Code: code, Message: fmt.Sprintf(format, args...)}
}

// BuildPlan returns a deterministic plan for opts. Candidates are sorted by
// node_id before anything else, so input order never affects the result.
func BuildPlan(opts BuildOptions) (Plan, error) {
	if strings.TrimSpace(opts.ModelDigest) == "" {
		return Plan{}, newError("invalid_request", "model_digest is required")
	}
	if opts.TotalLayers <= 0 {
		return Plan{}, newError("invalid_request", "total_layers must be greater than zero")
	}
	if opts.WeightBytes < 0 {
		return Plan{}, newError("invalid_request", "weight_bytes must be non-negative")
	}
	mode := opts.Mode
	if mode == "" {
		mode = ModeSharded
	}
	if mode != ModeSharded && mode != ModeReplicas {
		return Plan{}, newError("invalid_mode", "mode must be %q or %q", ModeSharded, ModeReplicas)
	}

	candidates := append([]Candidate(nil), opts.Candidates...)
	for _, candidate := range candidates {
		if strings.TrimSpace(candidate.NodeID) == "" {
			return Plan{}, newError("invalid_request", "candidate node_id must not be empty")
		}
	}
	sort.SliceStable(candidates, func(i, j int) bool { return candidates[i].NodeID < candidates[j].NodeID })

	pool := make([]Candidate, 0, len(candidates))
	for _, candidate := range candidates {
		if !candidate.Healthy || candidate.MaxLayers <= 0 {
			continue
		}
		pool = append(pool, candidate)
	}
	if len(pool) == 0 {
		return Plan{}, newError("no_eligible_nodes",
			"no healthy node can host the model (need max_layers >= %d and max_model_bytes >= %d)",
			opts.TotalLayers, opts.WeightBytes)
	}

	shards := make([]Shard, 0, len(pool))
	if mode == ModeReplicas {
		for _, candidate := range pool {
			if candidate.MaxLayers < opts.TotalLayers {
				continue
			}
			if opts.WeightBytes > candidate.MaxModelBytes {
				continue
			}
			shards = append(shards, Shard{
				NodeID:      candidate.NodeID,
				LayerStart:  0,
				LayerEnd:    opts.TotalLayers,
				WeightBytes: opts.WeightBytes,
				Transport:   candidate.Transport,
			})
		}
		if len(shards) == 0 {
			return Plan{}, newError("no_eligible_nodes",
				"no healthy node can host the full model (need max_layers >= %d and max_model_bytes >= %d)",
				opts.TotalLayers, opts.WeightBytes)
		}
		return buildPlan(opts.ModelDigest, opts.TotalLayers, shards, true)
	}

	// Sharded mode: drop nodes that cannot host even the smallest shard, then
	// split evenly across the remaining pool and assign shards with a
	// deterministic best-fit (smallest capacity that fits, tie-broken by node
	// id). Output is in layer order; the plan_id is order-independent.
	for {
		count := len(pool)
		if count == 0 {
			return Plan{}, newError("no_eligible_nodes",
				"no healthy node can host the model (need max_layers >= %d and max_model_bytes >= %d)",
				opts.TotalLayers, opts.WeightBytes)
		}
		base, remainder := opts.TotalLayers/count, opts.TotalLayers%count
		minLength := base
		if remainder > 0 {
			minLength = base + 1
		}
		minWeight := splitWeight(opts.WeightBytes, 0, minLength, opts.TotalLayers)
		filtered := make([]Candidate, 0, count)
		for _, candidate := range pool {
			if candidate.MaxLayers < minLength {
				continue
			}
			if opts.WeightBytes > 0 && minWeight > candidate.MaxModelBytes {
				continue
			}
			filtered = append(filtered, candidate)
		}
		if len(filtered) == count {
			pool = filtered
			break
		}
		if len(filtered) == 0 {
			return Plan{}, newError("capacity_exceeded",
				"no node can host the smallest shard (%d layers, %d bytes)", minLength, minWeight)
		}
		pool = filtered
	}

	type shardSlot struct {
		index  int
		length int
		start  int
		weight int64
	}
	base, remainder := opts.TotalLayers/len(pool), opts.TotalLayers%len(pool)
	slots := make([]shardSlot, 0, len(pool))
	start := 0
	for index := 0; index < len(pool); index++ {
		length := base
		if index < remainder {
			length++
		}
		end := start + length
		slots = append(slots, shardSlot{index: index, length: length, start: start, weight: splitWeight(opts.WeightBytes, start, end, opts.TotalLayers)})
		start = end
	}
	// Largest first, then lowest start: deterministic packing order.
	sort.SliceStable(slots, func(i, j int) bool {
		if slots[i].length != slots[j].length {
			return slots[i].length > slots[j].length
		}
		return slots[i].start < slots[j].start
	})
	used := make([]bool, len(pool))
	assignments := make([]int, len(slots))
	for _, slot := range slots {
		best := -1
		for index, candidate := range pool {
			if used[index] {
				continue
			}
			if slot.length > candidate.MaxLayers {
				continue
			}
			if opts.WeightBytes > 0 && slot.weight > candidate.MaxModelBytes {
				continue
			}
			if best < 0 || candidate.MaxModelBytes < pool[best].MaxModelBytes ||
				(candidate.MaxModelBytes == pool[best].MaxModelBytes && candidate.MaxLayers < pool[best].MaxLayers) ||
				(candidate.MaxModelBytes == pool[best].MaxModelBytes && candidate.MaxLayers == pool[best].MaxLayers && candidate.NodeID < pool[best].NodeID) {
				best = index
			}
		}
		if best < 0 {
			return Plan{}, newError("capacity_exceeded",
				"no unused node can host shard layers [%d,%d) with %d bytes",
				slot.start, slot.start+slot.length, slot.weight)
		}
		used[best] = true
		assignments[slot.index] = best
	}

	for index := range slots {
		candidate := pool[assignments[index]]
		shards = append(shards, Shard{
			NodeID:      candidate.NodeID,
			LayerStart:  slots[index].start,
			LayerEnd:    slots[index].start + slots[index].length,
			WeightBytes: slots[index].weight,
			Transport:   candidate.Transport,
		})
	}
	return buildPlan(opts.ModelDigest, opts.TotalLayers, shards, false)
}

// buildPlan validates the layout, derives the deterministic plan_id and stamps
// the plan. The plan_id covers only the content that determines placement, so
// repeated builds return the same id.
func buildPlan(modelDigest string, totalLayers int, shards []Shard, replicas bool) (Plan, error) {
	if replicas {
		// Replica plans list independent full models; they intentionally overlap
		// in layer space and are not partitions, so the partition validator
		// must not reject them. Every shard must still be a full cover.
		for _, shard := range shards {
			if shard.LayerStart != 0 || shard.LayerEnd != totalLayers {
				return Plan{}, newError("invalid_plan",
					"replica shard %s covers [%d,%d), want [0,%d)", shard.NodeID, shard.LayerStart, shard.LayerEnd, totalLayers)
			}
		}
	} else if problems := validateLayout(totalLayers, shards); len(problems) > 0 {
		return Plan{}, newError("invalid_plan", "%s", problems[0])
	}
	ordered := append([]Shard(nil), shards...)
	sort.SliceStable(ordered, func(i, j int) bool { return ordered[i].NodeID < ordered[j].NodeID })

	canonical := struct {
		ModelDigest string  `json:"model_digest"`
		TotalLayers int     `json:"total_layers"`
		Nodes       []Shard `json:"nodes"`
	}{ModelDigest: modelDigest, TotalLayers: totalLayers, Nodes: ordered}
	raw, err := json.Marshal(canonical)
	if err != nil {
		return Plan{}, newError("internal_error", "encode plan for plan_id: %v", err)
	}
	sum := sha256.Sum256(raw)
	return Plan{
		Schema:      Schema,
		PlanID:      "sha256:" + hex.EncodeToString(sum[:]),
		CreatedAt:   time.Now().UTC().Format(time.RFC3339),
		ModelDigest: modelDigest,
		TotalLayers: totalLayers,
		Nodes:       shards,
	}, nil
}

// splitWeight allocates weight across a layer range by cumulative integer
// division. The per-shard weights telescope to exactly total, so the plan's
// weights always sum to the model weight.
func splitWeight(total int64, start, end, layers int) int64 {
	if layers <= 0 || total <= 0 {
		return 0
	}
	return floorWeight(total, end, layers) - floorWeight(total, start, layers)
}

func floorWeight(total int64, offset, layers int) int64 {
	if layers <= 0 || offset <= 0 {
		return 0
	}
	return total * int64(offset) / int64(layers)
}

// ErrorMessage extracts the code/message pair from a placement error. It
// returns internal_error for non-planner failures so a bug is never reported
// as an invalid plan.
func ErrorMessage(err error) (string, string) {
	var planErr *Error
	if errors.As(err, &planErr) {
		return planErr.Code, planErr.Message
	}
	return "internal_error", err.Error()
}

// ValidatePlan checks a bridge-shaped plan structurally. It returns the
// validator messages in a stable order; an empty slice means valid. The
// messages deliberately match crates/mohawk-fabric-core/src/plan.rs so the Go
// and Rust validators agree on the contract.
func ValidatePlan(plan Plan) []string {
	if plan.TotalLayers <= 0 {
		return []string{"total_layers must be greater than zero"}
	}
	return validateLayout(plan.TotalLayers, plan.Nodes)
}

// validateLayout is the shared structural check. It reports the first
// offending shard range, the first overlap, and the first gap in a stable
// order, mirroring the Rust validator's single pass over covered layers.
func validateLayout(totalLayers int, shards []Shard) []string {
	covered := make([]bool, totalLayers)
	var problems []string
	for _, shard := range shards {
		if shard.LayerStart >= shard.LayerEnd {
			problems = append(problems, fmt.Sprintf("shard %s has an empty or reversed layer range", shard.NodeID))
			continue
		}
		if shard.LayerEnd > totalLayers {
			problems = append(problems, fmt.Sprintf("shard %s ends at layer %d but total_layers is %d",
				shard.NodeID, shard.LayerEnd, totalLayers))
			continue
		}
		for layer := shard.LayerStart; layer < shard.LayerEnd; layer++ {
			if covered[layer] {
				problems = append(problems, fmt.Sprintf("layer %d is covered more than once", layer))
				continue
			}
			covered[layer] = true
		}
	}
	if layer, ok := firstUncovered(covered); ok {
		problems = append(problems, fmt.Sprintf("coverage gap at layer %d", layer))
	}
	return problems
}

// ValidatePlanInput is the HTTP shape for /api/placement/validate: the bridge
// plan with a timestamp string rather than a time.Time.
type ValidatePlanInput struct {
	Schema      string  `json:"schema"`
	PlanID      string  `json:"plan_id"`
	CreatedAt   string  `json:"created_at"`
	ModelDigest string  `json:"model_digest"`
	TotalLayers int     `json:"total_layers"`
	Nodes       []Shard `json:"nodes"`
}

// ValidatePlanDocument converts the wire document and returns structural
// problems. It also rejects a non-plan schema, an empty plan_id and a malformed
// timestamp, which the bridge schema requires.
func ValidatePlanDocument(document ValidatePlanInput) []string {
	if document.Schema != Schema {
		return []string{fmt.Sprintf("schema must be %q", Schema)}
	}
	if strings.TrimSpace(document.PlanID) == "" {
		return []string{"plan_id is required"}
	}
	if _, err := parseTime(document.CreatedAt); err != nil {
		return []string{"created_at must be an RFC3339 date-time"}
	}
	return ValidatePlan(Plan{
		TotalLayers: document.TotalLayers,
		Nodes:       document.Nodes,
	})
}

func parseTime(value string) (time.Time, error) {
	return time.Parse(time.RFC3339, value)
}

func firstUncovered(covered []bool) (int, bool) {
	for layer, seen := range covered {
		if !seen {
			return layer, true
		}
	}
	return 0, false
}
