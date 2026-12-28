package placement

import (
	"reflect"
	"strings"
	"testing"
)

func candidates() []Candidate {
	return []Candidate{
		{NodeID: "w1", MaxLayers: 16, MaxModelBytes: 5000, Transport: "ggml-rpc", Healthy: true},
		{NodeID: "w2", MaxLayers: 16, MaxModelBytes: 5000, Transport: "ggml-rpc", Healthy: true},
		{NodeID: "w3", MaxLayers: 8, MaxModelBytes: 5000, Transport: "ggml-rpc", Healthy: true},
		{NodeID: "w4", MaxLayers: 32, MaxModelBytes: 100, Transport: "ggml-rpc", Healthy: true},
		{NodeID: "w5", MaxLayers: 32, MaxModelBytes: 5000, Transport: "ggml-rpc", Healthy: false},
	}
}

func TestBuildPlanReplicasDeterministicAndCapacityAware(t *testing.T) {
	plan, err := BuildPlan(BuildOptions{
		ModelDigest: "sha256:model", TotalLayers: 16, WeightBytes: 1000,
		Mode: ModeReplicas, Candidates: candidates(),
	})
	if err != nil {
		t.Fatalf("BuildPlan: %v", err)
	}
	// w3 is too small (8 layers) and w4 too small (100 bytes); w5 is unhealthy.
	if len(plan.Nodes) != 2 {
		t.Fatalf("replicas = %d, want 2 (w1,w2): %+v", len(plan.Nodes), plan.Nodes)
	}
	for _, shard := range plan.Nodes {
		if shard.LayerStart != 0 || shard.LayerEnd != 16 || shard.WeightBytes != 1000 {
			t.Errorf("replica shard = %+v, want full [0,16) at 1000 bytes", shard)
		}
	}
	again, err := BuildPlan(BuildOptions{
		ModelDigest: "sha256:model", TotalLayers: 16, WeightBytes: 1000,
		Mode: ModeReplicas, Candidates: reverse(candidates()),
	})
	if err != nil {
		t.Fatalf("BuildPlan reversed: %v", err)
	}
	if plan.PlanID != again.PlanID {
		t.Fatalf("plan_id changed with candidate order: %s != %s", plan.PlanID, again.PlanID)
	}
	if !reflect.DeepEqual(plan.Nodes, again.Nodes) {
		t.Fatalf("layout changed with candidate order")
	}
	// created_at must not affect the id.
	again.CreatedAt = "1999-01-01T00:00:00Z"
	if again.PlanID != plan.PlanID {
		t.Fatalf("plan_id depends on created_at")
	}
}

func TestBuildPlanShardedIsContiguousAndSumsWeights(t *testing.T) {
	plan, err := BuildPlan(BuildOptions{
		ModelDigest: "sha256:model", TotalLayers: 16, WeightBytes: 1000,
		Mode: ModeSharded, Candidates: candidates(),
	})
	if err != nil {
		t.Fatalf("BuildPlan: %v", err)
	}
	// w5 is unhealthy, w4 cannot fit its shard weight, so the usable set is
	// w1,w2,w3 (8 layers each).
	if len(plan.Nodes) != 3 {
		t.Fatalf("shards = %d, want 3: %+v", len(plan.Nodes), plan.Nodes)
	}
	var total int64
	for index, shard := range plan.Nodes {
		if index == 0 && shard.LayerStart != 0 {
			t.Errorf("first shard starts at %d", shard.LayerStart)
		}
		if index > 0 && shard.LayerStart != plan.Nodes[index-1].LayerEnd {
			t.Errorf("shard %d starts at %d, want %d", index, shard.LayerStart, plan.Nodes[index-1].LayerEnd)
		}
		if shard.LayerEnd-shard.LayerStart > 6 {
			t.Errorf("shard %s has %d layers, want <= 6 for 16 layers/3 nodes", shard.NodeID, shard.LayerEnd-shard.LayerStart)
		}
		total += shard.WeightBytes
	}
	if total != 1000 {
		t.Errorf("weights sum to %d, want 1000", total)
	}
	layers := 0
	for _, shard := range plan.Nodes {
		layers += shard.LayerEnd - shard.LayerStart
	}
	if layers != 16 {
		t.Errorf("shards cover %d layers, want 16", layers)
	}
	if problems := ValidatePlan(plan); len(problems) != 0 {
		t.Fatalf("plan invalid: %v", problems)
	}
}

func TestBuildPlanCapacityExceeded(t *testing.T) {
	_, err := BuildPlan(BuildOptions{
		ModelDigest: "sha256:model", TotalLayers: 16, WeightBytes: 100000,
		Mode: ModeSharded, Candidates: candidates(),
	})
	if err == nil {
		t.Fatal("want a capacity error")
	}
	if err.(*Error).Code != "capacity_exceeded" {
		t.Fatalf("code = %s, want capacity_exceeded: %v", err.(*Error).Code, err)
	}
	if !strings.Contains(err.Error(), "capacity") {
		t.Errorf("error = %v, want a capacity message", err)
	}
}

func TestBuildPlanNoEligibleNodes(t *testing.T) {
	_, err := BuildPlan(BuildOptions{
		ModelDigest: "sha256:model", TotalLayers: 16, WeightBytes: 1000,
		Mode: ModeReplicas, Candidates: []Candidate{{NodeID: "w1", MaxLayers: 4, MaxModelBytes: 100000, Healthy: true}},
	})
	if err == nil || err.(*Error).Code != "no_eligible_nodes" {
		t.Fatalf("err = %v, want no_eligible_nodes", err)
	}
}

func TestBuildPlanValidation(t *testing.T) {
	bad := []BuildOptions{
		{ModelDigest: "", TotalLayers: 16, WeightBytes: 0, Mode: ModeSharded, Candidates: candidates()},
		{ModelDigest: "sha256:m", TotalLayers: 0, WeightBytes: 0, Mode: ModeSharded, Candidates: candidates()},
		{ModelDigest: "sha256:m", TotalLayers: 16, WeightBytes: -1, Mode: ModeSharded, Candidates: candidates()},
		{ModelDigest: "sha256:m", TotalLayers: 16, WeightBytes: 0, Mode: "sideways", Candidates: candidates()},
	}
	for index, options := range bad {
		if _, err := BuildPlan(options); err == nil {
			t.Errorf("case %d: want an error", index)
		}
	}
}

func TestValidatePlanParityWithRust(t *testing.T) {
	valid := Plan{
		TotalLayers: 4,
		Nodes: []Shard{
			{NodeID: "a", LayerStart: 0, LayerEnd: 2, WeightBytes: 1, Transport: "ggml-rpc"},
			{NodeID: "b", LayerStart: 2, LayerEnd: 4, WeightBytes: 1, Transport: "ggml-rpc"},
		},
	}
	if problems := ValidatePlan(valid); len(problems) != 0 {
		t.Fatalf("valid plan rejected: %v", problems)
	}
	tests := map[string]Plan{
		"overlap": {
			TotalLayers: 4,
			Nodes: []Shard{
				{NodeID: "a", LayerStart: 0, LayerEnd: 3, WeightBytes: 1, Transport: "ggml-rpc"},
				{NodeID: "b", LayerStart: 2, LayerEnd: 4, WeightBytes: 1, Transport: "ggml-rpc"},
			},
		},
		"gap": {
			TotalLayers: 4,
			Nodes: []Shard{
				{NodeID: "a", LayerStart: 0, LayerEnd: 2, WeightBytes: 1, Transport: "ggml-rpc"},
				{NodeID: "b", LayerStart: 3, LayerEnd: 4, WeightBytes: 1, Transport: "ggml-rpc"},
			},
		},
		"reversed": {
			TotalLayers: 4,
			Nodes: []Shard{
				{NodeID: "a", LayerStart: 2, LayerEnd: 2, WeightBytes: 1, Transport: "ggml-rpc"},
			},
		},
		"beyond_model": {
			TotalLayers: 4,
			Nodes: []Shard{
				{NodeID: "a", LayerStart: 0, LayerEnd: 5, WeightBytes: 1, Transport: "ggml-rpc"},
			},
		},
		"empty_model": {TotalLayers: 0, Nodes: nil},
	}
	want := map[string]string{
		"overlap":      "layer 2 is covered more than once",
		"gap":          "coverage gap at layer 2",
		"reversed":     "shard a has an empty or reversed layer range",
		"beyond_model": "shard a ends at layer 5 but total_layers is 4",
		"empty_model":  "total_layers must be greater than zero",
	}
	for name, plan := range tests {
		problems := ValidatePlan(plan)
		if len(problems) == 0 {
			t.Errorf("%s: want a validation error", name)
			continue
		}
		if problems[0] != want[name] {
			t.Errorf("%s: first error = %q, want %q", name, problems[0], want[name])
		}
	}
}

func TestValidatePlanDocument(t *testing.T) {
	valid := ValidatePlanInput{
		Schema:      Schema,
		PlanID:      "sha256:x",
		CreatedAt:   "2026-12-28T00:00:00Z",
		ModelDigest: "sha256:m",
		TotalLayers: 4,
		Nodes: []Shard{
			{NodeID: "a", LayerStart: 0, LayerEnd: 2, WeightBytes: 1, Transport: "ggml-rpc"},
			{NodeID: "b", LayerStart: 2, LayerEnd: 4, WeightBytes: 1, Transport: "ggml-rpc"},
		},
	}
	if problems := ValidatePlanDocument(valid); len(problems) != 0 {
		t.Fatalf("valid document rejected: %v", problems)
	}
	badSchema := valid
	badSchema.Schema = "mohawk.other"
	if problems := ValidatePlanDocument(badSchema); len(problems) == 0 {
		t.Error("wrong schema accepted")
	}
	badTime := valid
	badTime.CreatedAt = "yesterday"
	if problems := ValidatePlanDocument(badTime); len(problems) == 0 {
		t.Error("invalid timestamp accepted")
	}
	noID := valid
	noID.PlanID = ""
	if problems := ValidatePlanDocument(noID); len(problems) == 0 {
		t.Error("empty plan_id accepted")
	}
}

func reverse(candidates []Candidate) []Candidate {
	out := append([]Candidate(nil), candidates...)
	for left, right := 0, len(out)-1; left < right; left, right = left+1, right-1 {
		out[left], out[right] = out[right], out[left]
	}
	return out
}
