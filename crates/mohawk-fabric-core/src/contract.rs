use serde::{Deserialize, Serialize};

pub const SCHEMA_NODE_MANIFEST: &str = "mohawk.node_manifest";
pub const SCHEMA_PLACEMENT_PLAN: &str = "mohawk.placement_plan";
pub const SCHEMA_INFERENCE_JOB: &str = "mohawk.inference_job";
pub const SCHEMA_FEDERATED_ROUND: &str = "mohawk.federated_round";
pub const SCHEMA_DATAPATH_CAPABILITY: &str = "mohawk.datapath_capability";

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct NodeManifest {
    pub schema: String,
    pub node_id: String,
    pub created_at: String,
    pub capabilities: Capabilities,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct Capabilities {
    pub os: String,
    pub arch: String,
    pub cpu_cores: u32,
    pub ram_bytes: u64,
    #[serde(default)]
    pub accelerators: Vec<Accelerator>,
    #[serde(default)]
    pub transports: Vec<String>,
    pub max_model_bytes: u64,
    pub max_layers: u32,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct Accelerator {
    pub kind: String,
    #[serde(default)]
    pub vram_bytes: Option<u64>,
    #[serde(default)]
    pub compute: Option<String>,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct PlacementPlan {
    pub schema: String,
    pub plan_id: String,
    pub created_at: String,
    pub model_digest: String,
    pub total_layers: u32,
    pub nodes: Vec<NodeShard>,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct NodeShard {
    pub node_id: String,
    pub layer_start: u32,
    pub layer_end: u32,
    pub weight_bytes: u64,
    pub transport: String,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct InferenceJob {
    pub schema: String,
    pub job_id: String,
    pub plan_id: String,
    pub model_digest: String,
    pub created_at: String,
    pub messages: Vec<Message>,
    pub max_tokens: u32,
    pub stream: bool,
    pub timeout_ms: u64,
    pub priority: i32,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct Message {
    pub role: String,
    pub content: String,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct FederatedRound {
    pub schema: String,
    pub round_id: String,
    pub created_at: String,
    pub strategy: String,
    pub status: String,
    pub participants: Vec<Participant>,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct Participant {
    pub client_id: String,
    #[serde(default)]
    pub update_digest: Option<String>,
    #[serde(default)]
    pub bytes: Option<u64>,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct DatapathCapability {
    pub schema: String,
    pub transport: String,
    pub version: String,
    #[serde(default)]
    pub unix_socket_default: bool,
    #[serde(default)]
    pub max_frame_bytes: Option<u32>,
    #[serde(default)]
    pub zero_copy: bool,
}
