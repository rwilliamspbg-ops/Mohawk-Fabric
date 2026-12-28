// Package mohawk is a thin Go client for the Mohawk Fabric Gateway and
// contract v1.0.0. Standard library only; no retries on chat completions.
package mohawk

const (
	// ContractVersion is the bridge contract version these models implement.
	ContractVersion = "1.0.0"

	SchemaNodeManifest     = "mohawk.node_manifest"
	SchemaPlacementPlan    = "mohawk.placement_plan"
	SchemaInferenceJob     = "mohawk.inference_job"
	SchemaFederatedRound   = "mohawk.federated_round"
	SchemaFederatedAdapter = "mohawk.federated_adapter.beta"
	SchemaDatapathCap      = "mohawk.datapath_capability"
)

// ContractError marks a document or client input that violates the contract.
type ContractError struct {
	Message string
}

func (e *ContractError) Error() string { return "contract: " + e.Message }

// Accelerator is one accelerator entry in a node manifest.
type Accelerator struct {
	Kind      string  `json:"kind"`
	VRAMBytes *int    `json:"vram_bytes,omitempty"`
	Compute   *string `json:"compute,omitempty"`
}

// Capabilities describes a node's hardware and transport support.
type Capabilities struct {
	OS            string        `json:"os"`
	Arch          string        `json:"arch"`
	CPUCores      int           `json:"cpu_cores"`
	RAMBytes      int           `json:"ram_bytes"`
	Accelerators  []Accelerator `json:"accelerators,omitempty"`
	Transports    []string      `json:"transports,omitempty"`
	MaxModelBytes int           `json:"max_model_bytes"`
	MaxLayers     int           `json:"max_layers"`
}

// NodeManifest is a node's advertised capability document.
type NodeManifest struct {
	Schema       string       `json:"schema"`
	NodeID       string       `json:"node_id"`
	CreatedAt    string       `json:"created_at"`
	Capabilities Capabilities `json:"capabilities"`
}

// NodeShard is one node's layer range in a placement plan.
type NodeShard struct {
	NodeID      string `json:"node_id"`
	LayerStart  int    `json:"layer_start"`
	LayerEnd    int    `json:"layer_end"`
	WeightBytes int    `json:"weight_bytes"`
	Transport   string `json:"transport"`
}

// PlacementPlan assigns every layer exactly once across nodes.
type PlacementPlan struct {
	Schema      string      `json:"schema"`
	PlanID      string      `json:"plan_id"`
	CreatedAt   string      `json:"created_at"`
	ModelDigest string      `json:"model_digest"`
	TotalLayers int         `json:"total_layers"`
	Nodes       []NodeShard `json:"nodes"`
}

// Message is one chat message in an inference job.
type Message struct {
	Role    string `json:"role"`
	Content string `json:"content"`
}

// InferenceJob is one inference request in contract form.
type InferenceJob struct {
	Schema      string    `json:"schema"`
	JobID       string    `json:"job_id"`
	PlanID      string    `json:"plan_id"`
	ModelDigest string    `json:"model_digest"`
	CreatedAt   string    `json:"created_at"`
	Messages    []Message `json:"messages"`
	MaxTokens   int       `json:"max_tokens"`
	Stream      bool      `json:"stream"`
	TimeoutMS   int       `json:"timeout_ms"`
	Priority    int       `json:"priority"`
}

// Participant is one client in a federated round.
type Participant struct {
	ClientID     string `json:"client_id"`
	UpdateDigest string `json:"update_digest,omitempty"`
	Bytes        *int   `json:"bytes,omitempty"`
}

// FederatedRound describes one FL Beta round.
type FederatedRound struct {
	Schema       string        `json:"schema"`
	RoundID      string        `json:"round_id"`
	CreatedAt    string        `json:"created_at"`
	Strategy     string        `json:"strategy"`
	Status       string        `json:"status"`
	Participants []Participant `json:"participants"`
}

// FederatedAdapter is the tiny/LoRA Beta adapter artifact (64-float vector).
type FederatedAdapter struct {
	Schema           string       `json:"schema"`
	RoundID          string       `json:"round_id"`
	Strategy         string       `json:"strategy"`
	BaseModel        string       `json:"base_model"`
	Dimension        int          `json:"dimension"`
	AdapterShape     AdapterShape `json:"adapter_shape"`
	AdapterA         [][]float64  `json:"adapter_a"`
	Selected         []int        `json:"selected"`
	Vector           []float64    `json:"vector"`
	Digest           string       `json:"digest"`
	CreatedAt        string       `json:"created_at"`
	SignaturePayload string       `json:"signature_payload"`
	Signature        string       `json:"signature"`
	KeyID            string       `json:"key_id"`
}

// AdapterShape is the fixed 4x16 by 16x4 LoRA shape.
type AdapterShape struct {
	A [2]int `json:"a"`
	B [2]int `json:"b"`
}

// DatapathCapability describes the optional AF_XDP datapath (plugin side).
type DatapathCapability struct {
	Schema            string `json:"schema"`
	Transport         string `json:"transport"`
	Version           string `json:"version"`
	UnixSocketDefault bool   `json:"unix_socket_default"`
	MaxFrameBytes     int    `json:"max_frame_bytes"`
	ZeroCopy          bool   `json:"zero_copy"`
}
