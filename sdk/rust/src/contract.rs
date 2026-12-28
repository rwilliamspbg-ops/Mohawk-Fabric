//! Contract v1.0.0 models, parsers, canonical JSON, and the adapter digest.
//!
//! Parsing is strict: unknown fields are rejected (`deny_unknown_fields`) and
//! required fields must be present. Semantic rules match the Python/Go SDKs:
//! placement coverage, adapter shape/digest, and optional HMAC signature
//! binding. This crate depends only on serde/serde_json.

use serde::de::DeserializeOwned;
use serde::{Deserialize, Serialize};
use serde_json::{Map, Value};
use std::fmt;

pub const CONTRACT_VERSION: &str = "1.0.0";

pub const SCHEMA_NODE_MANIFEST: &str = "mohawk.node_manifest";
pub const SCHEMA_PLACEMENT_PLAN: &str = "mohawk.placement_plan";
pub const SCHEMA_INFERENCE_JOB: &str = "mohawk.inference_job";
pub const SCHEMA_FEDERATED_ROUND: &str = "mohawk.federated_round";
pub const SCHEMA_FEDERATED_ADAPTER: &str = "mohawk.federated_adapter.beta";
pub const SCHEMA_DATAPATH_CAPABILITY: &str = "mohawk.datapath_capability";

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct ContractError(pub String);

impl fmt::Display for ContractError {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        write!(f, "contract: {}", self.0)
    }
}

impl std::error::Error for ContractError {}

fn err(message: impl Into<String>) -> ContractError {
    ContractError(message.into())
}

fn parse<T: DeserializeOwned>(value: &Value) -> Result<T, ContractError> {
    serde_json::from_value(value.clone()).map_err(|e| err(format!("invalid document: {e}")))
}

fn require_string(
    object: &Map<String, Value>,
    key: &str,
    name: &str,
) -> Result<String, ContractError> {
    let value = object
        .get(key)
        .and_then(Value::as_str)
        .ok_or_else(|| err(format!("{name}.{key}: expected non-empty string")))?;
    if value.is_empty() {
        return Err(err(format!("{name}.{key}: must not be empty")));
    }
    Ok(value.to_string())
}

fn is_hex(value: &str, len: usize) -> bool {
    value.len() == len && value.bytes().all(|b| b.is_ascii_hexdigit())
}

fn b64url_decode(input: &str) -> Option<Vec<u8>> {
    let mut table = [0u8; 128];
    let mut value = 0u8;
    for byte in b'A'..=b'Z' {
        table[byte as usize] = value;
        value += 1;
    }
    for byte in b'a'..=b'z' {
        table[byte as usize] = value;
        value += 1;
    }
    for byte in b'0'..=b'9' {
        table[byte as usize] = value;
        value += 1;
    }
    table[b'+' as usize] = 62;
    table[b'/' as usize] = 63;
    table[b'-' as usize] = 62;
    table[b'_' as usize] = 63;
    let trimmed = input.trim_end_matches('=');
    let mut output = Vec::new();
    let mut buffer: u32 = 0;
    let mut bits: u32 = 0;
    for byte in trimmed.bytes() {
        let index = usize::from(byte);
        if index >= 128 {
            return None;
        }
        let value = table[index];
        if value == 0
            && !(byte.is_ascii_alphanumeric()
                || byte == b'+'
                || byte == b'/'
                || byte == b'-'
                || byte == b'_')
        {
            return None;
        }
        buffer = (buffer << 6) | u32::from(value);
        bits += 6;
        if bits >= 8 {
            bits -= 8;
            output.push((buffer >> bits) as u8);
            buffer &= (1u32 << bits) - 1;
        }
    }
    Some(output)
}

fn check_hex_fields(adapter: &FederatedAdapter) -> Result<(), ContractError> {
    if adapter.key_id.is_empty() {
        if !adapter.signature.is_empty() || !adapter.signature_payload.is_empty() {
            return Err(err(
                "unsigned artifact must not carry signature fields without key_id",
            ));
        }
        return Ok(());
    }
    if !is_hex(&adapter.key_id, 16) {
        return Err(err("key_id: expected 16 hex characters"));
    }
    if !is_hex(&adapter.signature, 64) {
        return Err(err("signature: expected 64 hex characters"));
    }
    if adapter.signature_payload.is_empty() {
        return Err(err("signed artifact must carry signature_payload"));
    }
    let encoded = b64url_decode(&adapter.signature_payload)
        .ok_or_else(|| err("signature_payload: invalid base64url"))?;
    let text = std::str::from_utf8(&encoded).map_err(|_| err("signature_payload: not UTF-8"))?;
    let payload: Value =
        serde_json::from_str(text).map_err(|_| err("signature_payload: invalid JSON"))?;
    if canonical_json(&payload)? != text {
        return Err(err("signature_payload: expected compact canonical JSON"));
    }
    let mut expected =
        serde_json::to_value(adapter).map_err(|e| err(format!("encode artifact: {e}")))?;
    if let Some(object) = expected.as_object_mut() {
        object.remove("signature");
        object.remove("key_id");
        object.remove("signature_payload");
    }
    if payload != expected {
        return Err(err(
            "signature_payload: does not match the artifact minus signature fields",
        ));
    }
    Ok(())
}

fn check_adapter(adapter: &FederatedAdapter) -> Result<(), ContractError> {
    if adapter.dimension != 64 {
        return Err(err("dimension: expected 64"));
    }
    if adapter.vector.len() != 64 {
        return Err(err("vector: expected 64 values"));
    }
    if adapter.digest != adapter_digest(&adapter.vector) {
        return Err(err("digest: does not match sha256 LE float64 of vector"));
    }
    if adapter.adapter_shape.a != [4, 16] || adapter.adapter_shape.b != [16, 4] {
        return Err(err("adapter_shape: expected a=[4,16], b=[16,4]"));
    }
    if adapter.adapter_a.len() != 4 || adapter.adapter_a.iter().any(|row| row.len() != 16) {
        return Err(err("adapter_a: expected 4x16"));
    }
    if adapter.adapter_shape.b[0] * adapter.adapter_shape.b[1] != adapter.vector.len() as u32 {
        return Err(err("adapter_shape.b does not match vector length"));
    }
    if adapter.selected.is_empty() {
        return Err(err("selected: expected at least one index"));
    }
    let mut seen = std::collections::BTreeSet::new();
    for index in &adapter.selected {
        if !seen.insert(*index) {
            return Err(err("selected: duplicate indices"));
        }
    }
    check_hex_fields(adapter)
}

fn check_placement(plan: &PlacementPlan) -> Result<(), ContractError> {
    let mut covered = vec![false; plan.total_layers as usize];
    for shard in &plan.nodes {
        if shard.layer_start >= shard.layer_end {
            return Err(err(format!(
                "shard {} has empty range {}-{}",
                shard.node_id, shard.layer_start, shard.layer_end
            )));
        }
        if shard.layer_end > plan.total_layers {
            return Err(err(format!(
                "shard {} ends past total_layers",
                shard.node_id
            )));
        }
        for layer in shard.layer_start..shard.layer_end {
            if covered[layer as usize] {
                return Err(err(format!("layer {layer} is covered more than once")));
            }
            covered[layer as usize] = true;
        }
    }
    if let Some(layer) = covered.iter().position(|seen| !seen) {
        return Err(err(format!("coverage gap at layer {layer}")));
    }
    Ok(())
}

fn check_document(document: &Document) -> Result<(), ContractError> {
    match document {
        Document::PlacementPlan(plan) => check_placement(plan),
        Document::FederatedAdapter(adapter) => check_adapter(adapter),
        _ => Ok(()),
    }
}

// ---------------------------------------------------------------------------
// models
// ---------------------------------------------------------------------------

#[derive(Debug, Clone, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Accelerator {
    pub kind: String,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub vram_bytes: Option<u64>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub compute: Option<String>,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Capabilities {
    pub os: String,
    pub arch: String,
    pub cpu_cores: u32,
    pub ram_bytes: u64,
    pub max_model_bytes: u64,
    pub max_layers: u32,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub accelerators: Option<Vec<Accelerator>>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub transports: Option<Vec<String>>,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct NodeManifest {
    pub schema: String,
    pub node_id: String,
    pub created_at: String,
    pub capabilities: Capabilities,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct NodeShard {
    pub node_id: String,
    pub layer_start: u32,
    pub layer_end: u32,
    pub weight_bytes: u64,
    pub transport: String,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct PlacementPlan {
    pub schema: String,
    pub plan_id: String,
    pub created_at: String,
    pub model_digest: String,
    pub total_layers: u32,
    pub nodes: Vec<NodeShard>,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Message {
    pub role: String,
    pub content: String,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct InferenceJob {
    pub schema: String,
    pub job_id: String,
    pub plan_id: String,
    pub model_digest: String,
    pub created_at: String,
    pub messages: Vec<Message>,
    pub max_tokens: u32,
    pub stream: bool,
    pub timeout_ms: u32,
    pub priority: i64,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Participant {
    pub client_id: String,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub update_digest: Option<String>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub bytes: Option<u64>,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct FederatedRound {
    pub schema: String,
    pub round_id: String,
    pub created_at: String,
    pub strategy: String,
    pub status: String,
    pub participants: Vec<Participant>,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct AdapterShape {
    pub a: [u32; 2],
    pub b: [u32; 2],
}

#[derive(Debug, Clone, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct FederatedAdapter {
    pub schema: String,
    pub round_id: String,
    pub strategy: String,
    pub base_model: String,
    pub dimension: u32,
    pub adapter_shape: AdapterShape,
    pub adapter_a: Vec<Vec<f64>>,
    pub selected: Vec<u32>,
    pub vector: Vec<f64>,
    pub digest: String,
    pub created_at: String,
    #[serde(default)]
    pub signature_payload: String,
    #[serde(default)]
    pub signature: String,
    #[serde(default)]
    pub key_id: String,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct DatapathCapability {
    pub schema: String,
    pub transport: String,
    pub version: String,
    pub unix_socket_default: bool,
    pub max_frame_bytes: u64,
    pub zero_copy: bool,
}

#[derive(Debug, Clone)]
pub enum Document {
    NodeManifest(NodeManifest),
    PlacementPlan(PlacementPlan),
    InferenceJob(InferenceJob),
    FederatedRound(FederatedRound),
    FederatedAdapter(FederatedAdapter),
    DatapathCapability(DatapathCapability),
}

impl Document {
    pub fn to_value(&self) -> Result<Value, ContractError> {
        let value = match self {
            Document::NodeManifest(model) => serde_json::to_value(model),
            Document::PlacementPlan(model) => serde_json::to_value(model),
            Document::InferenceJob(model) => serde_json::to_value(model),
            Document::FederatedRound(model) => serde_json::to_value(model),
            Document::FederatedAdapter(model) => serde_json::to_value(model),
            Document::DatapathCapability(model) => serde_json::to_value(model),
        };
        value.map_err(|e| err(format!("encode document: {e}")))
    }
}

fn parse_node_manifest(value: &Value) -> Result<Document, ContractError> {
    let object = value
        .as_object()
        .ok_or_else(|| err("node_manifest: expected object"))?;
    let schema = require_string(object, "schema", "node_manifest")?;
    if schema != SCHEMA_NODE_MANIFEST {
        return Err(err("node_manifest.schema: unexpected value"));
    }
    let model: NodeManifest = parse(value)?;
    if model.capabilities.cpu_cores < 1
        || model.capabilities.ram_bytes < 1
        || model.capabilities.max_layers < 1
    {
        return Err(err("capabilities: values out of range"));
    }
    for (index, accelerator) in model
        .capabilities
        .accelerators
        .clone()
        .unwrap_or_default()
        .iter()
        .enumerate()
    {
        match accelerator.kind.as_str() {
            "cpu" | "cuda" | "rocm" | "vulkan" | "metal" | "npu" => {}
            other => {
                return Err(err(format!(
                    "capabilities.accelerators[{index}].kind: unsupported value {other}"
                )))
            }
        }
        if let Some(vram) = accelerator.vram_bytes {
            let _ = vram;
        }
    }
    if let Some(transports) = &model.capabilities.transports {
        for transport in transports {
            if transport != "ggml-rpc" && transport != "afxd" {
                return Err(err("capabilities.transports: unsupported value"));
            }
        }
    }
    check_document(&Document::NodeManifest(model.clone()))?;
    Ok(Document::NodeManifest(model))
}

fn parse_placement_plan(value: &Value) -> Result<Document, ContractError> {
    let object = value
        .as_object()
        .ok_or_else(|| err("placement_plan: expected object"))?;
    let schema = require_string(object, "schema", "placement_plan")?;
    if schema != SCHEMA_PLACEMENT_PLAN {
        return Err(err("placement_plan.schema: unexpected value"));
    }
    let model: PlacementPlan = parse(value)?;
    if model.total_layers < 1 {
        return Err(err("total_layers: must be >= 1"));
    }
    for (index, shard) in model.nodes.iter().enumerate() {
        if shard.node_id.is_empty() {
            return Err(err(format!("nodes[{index}].node_id: must not be empty")));
        }
        if shard.transport != "ggml-rpc" && shard.transport != "afxd" {
            return Err(err(format!("nodes[{index}].transport: unsupported value")));
        }
    }
    check_placement(&model)?;
    Ok(Document::PlacementPlan(model))
}

fn parse_inference_job(value: &Value) -> Result<Document, ContractError> {
    let object = value
        .as_object()
        .ok_or_else(|| err("inference_job: expected object"))?;
    let schema = require_string(object, "schema", "inference_job")?;
    if schema != SCHEMA_INFERENCE_JOB {
        return Err(err("inference_job.schema: unexpected value"));
    }
    let model: InferenceJob = parse(value)?;
    if model.messages.is_empty() {
        return Err(err("messages: must not be empty"));
    }
    for message in &model.messages {
        if !matches!(
            message.role.as_str(),
            "system" | "user" | "assistant" | "tool"
        ) {
            return Err(err(format!(
                "message.role: unsupported value {}",
                message.role
            )));
        }
    }
    if model.max_tokens < 1 || model.timeout_ms < 1 {
        return Err(err("max_tokens/timeout_ms: must be >= 1"));
    }
    Ok(Document::InferenceJob(model))
}

fn parse_federated_round(value: &Value) -> Result<Document, ContractError> {
    let object = value
        .as_object()
        .ok_or_else(|| err("federated_round: expected object"))?;
    let schema = require_string(object, "schema", "federated_round")?;
    if schema != SCHEMA_FEDERATED_ROUND {
        return Err(err("federated_round.schema: unexpected value"));
    }
    let model: FederatedRound = parse(value)?;
    if model.participants.is_empty() {
        return Err(err("participants: must not be empty"));
    }
    if !matches!(
        model.strategy.as_str(),
        "fedavg" | "median" | "trimmed_mean" | "multikrum"
    ) {
        return Err(err("strategy: unsupported value"));
    }
    if !matches!(
        model.status.as_str(),
        "planned" | "running" | "aggregated" | "verified" | "published" | "failed"
    ) {
        return Err(err("status: unsupported value"));
    }
    for participant in &model.participants {
        if participant.client_id.is_empty() {
            return Err(err("participant.client_id: must not be empty"));
        }
    }
    Ok(Document::FederatedRound(model))
}

fn parse_federated_adapter(value: &Value) -> Result<Document, ContractError> {
    let object = value
        .as_object()
        .ok_or_else(|| err("federated_adapter: expected object"))?;
    let schema = require_string(object, "schema", "federated_adapter")?;
    if schema != SCHEMA_FEDERATED_ADAPTER {
        return Err(err("federated_adapter.schema: unexpected value"));
    }
    let model: FederatedAdapter = parse(value)?;
    if !matches!(
        model.strategy.as_str(),
        "fedavg" | "median" | "trimmed_mean" | "multikrum"
    ) {
        return Err(err("strategy: unsupported value"));
    }
    check_document(&Document::FederatedAdapter(model.clone()))?;
    Ok(Document::FederatedAdapter(model))
}

fn parse_datapath_capability(value: &Value) -> Result<Document, ContractError> {
    let object = value
        .as_object()
        .ok_or_else(|| err("datapath_capability: expected object"))?;
    let schema = require_string(object, "schema", "datapath_capability")?;
    if schema != SCHEMA_DATAPATH_CAPABILITY {
        return Err(err("datapath_capability.schema: unexpected value"));
    }
    let model: DatapathCapability = parse(value)?;
    if model.transport != "afxd" {
        return Err(err("transport: expected afxd"));
    }
    if model.max_frame_bytes < 1 {
        return Err(err("max_frame_bytes: must be >= 1"));
    }
    Ok(Document::DatapathCapability(model))
}

/// Parse one contract document from a JSON value, enforcing schema, required
/// fields, additionalProperties false, and semantics.
pub fn parse_value(value: &Value) -> Result<Document, ContractError> {
    let schema = value
        .get("schema")
        .and_then(Value::as_str)
        .ok_or_else(|| err("document: missing schema"))?;
    match schema {
        SCHEMA_NODE_MANIFEST => parse_node_manifest(value),
        SCHEMA_PLACEMENT_PLAN => parse_placement_plan(value),
        SCHEMA_INFERENCE_JOB => parse_inference_job(value),
        SCHEMA_FEDERATED_ROUND => parse_federated_round(value),
        SCHEMA_FEDERATED_ADAPTER => parse_federated_adapter(value),
        SCHEMA_DATAPATH_CAPABILITY => parse_datapath_capability(value),
        other => Err(err(format!("unknown schema: {other}"))),
    }
}

/// Parse one contract document from a JSON string.
pub fn parse_text(text: &str) -> Result<Document, ContractError> {
    let value: Value = serde_json::from_str(text).map_err(|e| err(format!("invalid JSON: {e}")))?;
    parse_value(&value)
}

/// Canonical JSON: compact, recursively sorted object keys.
pub fn canonical_json(value: &Value) -> Result<String, ContractError> {
    serde_json::to_string(value).map_err(|e| err(format!("canonical encode: {e}")))
}

pub fn canonical_document(document: &Document) -> Result<String, ContractError> {
    canonical_json(&document.to_value()?)
}

// ---------------------------------------------------------------------------
// SHA-256 and the adapter digest
// ---------------------------------------------------------------------------

const SHA256_K: [u32; 64] = [
    0x428a2f98, 0x71374491, 0xb5c0fbcf, 0xe9b5dba5, 0x3956c25b, 0x59f111f1, 0x923f82a4, 0xab1c5ed5,
    0xd807aa98, 0x12835b01, 0x243185be, 0x550c7dc3, 0x72be5d74, 0x80deb1fe, 0x9bdc06a7, 0xc19bf174,
    0xe49b69c1, 0xefbe4786, 0x0fc19dc6, 0x240ca1cc, 0x2de92c6f, 0x4a7484aa, 0x5cb0a9dc, 0x76f988da,
    0x983e5152, 0xa831c66d, 0xb00327c8, 0xbf597fc7, 0xc6e00bf3, 0xd5a79147, 0x06ca6351, 0x14292967,
    0x27b70a85, 0x2e1b2138, 0x4d2c6dfc, 0x53380d13, 0x650a7354, 0x766a0abb, 0x81c2c92e, 0x92722c85,
    0xa2bfe8a1, 0xa81a664b, 0xc24b8b70, 0xc76c51a3, 0xd192e819, 0xd6990624, 0xf40e3585, 0x106aa070,
    0x19a4c116, 0x1e376c08, 0x2748774c, 0x34b0bcb5, 0x391c0cb3, 0x4ed8aa4a, 0x5b9cca4f, 0x682e6ff3,
    0x748f82ee, 0x78a5636f, 0x84c87814, 0x8cc70208, 0x90befffa, 0xa4506ceb, 0xbef9a3f7, 0xc67178f2,
];

pub fn sha256_hex(data: &[u8]) -> String {
    let mut hash: [u32; 8] = [
        0x6a09e667, 0xbb67ae85, 0x3c6ef372, 0xa54ff53a, 0x510e527f, 0x9b05688c, 0x1f83d9ab,
        0x5be0cd19,
    ];
    let mut message = data.to_vec();
    let bit_length = (data.len() as u64).wrapping_mul(8);
    message.push(0x80);
    while message.len() % 64 != 56 {
        message.push(0);
    }
    message.extend_from_slice(&bit_length.to_be_bytes());

    for chunk in message.chunks(64) {
        let mut schedule = [0u32; 64];
        for (index, word) in schedule.iter_mut().take(16).enumerate() {
            let start = index * 4;
            *word = u32::from_be_bytes([
                chunk[start],
                chunk[start + 1],
                chunk[start + 2],
                chunk[start + 3],
            ]);
        }
        for index in 16..64 {
            let s0 = schedule[index - 15].rotate_right(7)
                ^ schedule[index - 15].rotate_right(18)
                ^ (schedule[index - 15] >> 3);
            let s1 = schedule[index - 2].rotate_right(17)
                ^ schedule[index - 2].rotate_right(19)
                ^ (schedule[index - 2] >> 10);
            schedule[index] = schedule[index - 16]
                .wrapping_add(s0)
                .wrapping_add(schedule[index - 7])
                .wrapping_add(s1);
        }
        let (mut a, mut b, mut c, mut d, mut e, mut f, mut g, mut h) = (
            hash[0], hash[1], hash[2], hash[3], hash[4], hash[5], hash[6], hash[7],
        );
        for index in 0..64 {
            let s1 = e.rotate_right(6) ^ e.rotate_right(11) ^ e.rotate_right(25);
            let choice = (e & f) ^ ((!e) & g);
            let temp1 = h
                .wrapping_add(s1)
                .wrapping_add(choice)
                .wrapping_add(SHA256_K[index])
                .wrapping_add(schedule[index]);
            let s0 = a.rotate_right(2) ^ a.rotate_right(13) ^ a.rotate_right(22);
            let majority = (a & b) ^ (a & c) ^ (b & c);
            let temp2 = s0.wrapping_add(majority);
            h = g;
            g = f;
            f = e;
            e = d.wrapping_add(temp1);
            d = c;
            c = b;
            b = a;
            a = temp1.wrapping_add(temp2);
        }
        hash[0] = hash[0].wrapping_add(a);
        hash[1] = hash[1].wrapping_add(b);
        hash[2] = hash[2].wrapping_add(c);
        hash[3] = hash[3].wrapping_add(d);
        hash[4] = hash[4].wrapping_add(e);
        hash[5] = hash[5].wrapping_add(f);
        hash[6] = hash[6].wrapping_add(g);
        hash[7] = hash[7].wrapping_add(h);
    }
    hash.iter().map(|word| format!("{word:08x}")).collect()
}

/// SHA-256 over little-endian float64 values (contract digest rule).
pub fn adapter_digest(vector: &[f64]) -> String {
    let mut bytes = Vec::with_capacity(vector.len() * 8);
    for value in vector {
        bytes.extend_from_slice(&value.to_le_bytes());
    }
    format!("sha256:{}", sha256_hex(&bytes))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn sha256_known_vectors() {
        assert_eq!(
            sha256_hex(b""),
            "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855"
        );
        assert_eq!(
            sha256_hex(b"abc"),
            "ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad"
        );
    }

    #[test]
    fn adapter_example_digest() {
        let text = std::fs::read_to_string(
            std::path::Path::new(env!("CARGO_MANIFEST_DIR"))
                .join("../../bridge/examples/federated_adapter.example.json"),
        )
        .unwrap();
        let document: Value = serde_json::from_str(&text).unwrap();
        let adapter = match parse_value(&document).unwrap() {
            Document::FederatedAdapter(adapter) => adapter,
            other => panic!("unexpected document: {other:?}"),
        };
        assert_eq!(adapter.digest, adapter_digest(&adapter.vector));
    }

    #[test]
    fn canonical_round_trip() {
        let text = std::fs::read_to_string(
            std::path::Path::new(env!("CARGO_MANIFEST_DIR"))
                .join("../../bridge/examples/placement_plan.example.json"),
        )
        .unwrap();
        let value: Value = serde_json::from_str(&text).unwrap();
        let document = parse_value(&value).unwrap();
        assert_eq!(
            canonical_json(&value).unwrap(),
            canonical_document(&document).unwrap()
        );
    }
}
