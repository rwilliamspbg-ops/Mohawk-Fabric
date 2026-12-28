//! Mohawk Fabric Rust SDK: contract v1.0.0 models plus a thin Gateway client.
//!
//! The contract models are strict (`deny_unknown_fields`) and enforce the
//! semantics of the bridge contract (placement coverage, adapter digest,
//! signature binding). The client speaks the stable Gateway v1 subset over
//! plain HTTP and never retries a chat-completion request.

pub mod client;
pub mod contract;

pub use client::{ChatCompletion, ChatMessage, ChatOptions, Client, Model, StreamChunk, Usage};
pub use contract::{
    adapter_digest, canonical_document, canonical_json, parse_text, parse_value, Accelerator,
    Capabilities, ContractError, DatapathCapability, Document, FederatedAdapter, FederatedRound,
    InferenceJob, Message, NodeManifest, NodeShard, Participant, PlacementPlan, CONTRACT_VERSION,
    SCHEMA_DATAPATH_CAPABILITY, SCHEMA_FEDERATED_ADAPTER, SCHEMA_FEDERATED_ROUND,
    SCHEMA_INFERENCE_JOB, SCHEMA_NODE_MANIFEST, SCHEMA_PLACEMENT_PLAN,
};
