use mohawk_fabric_core::contract::{
    DatapathCapability, FederatedRound, InferenceJob, NodeManifest, PlacementPlan,
    SCHEMA_DATAPATH_CAPABILITY, SCHEMA_FEDERATED_ROUND, SCHEMA_INFERENCE_JOB, SCHEMA_NODE_MANIFEST,
    SCHEMA_PLACEMENT_PLAN,
};
use mohawk_fabric_core::plan::validate_plan;
use mohawk_fabric_core::transport::default_transport;
use std::fs;

fn example(name: &str) -> String {
    let path = format!(
        "{}/../../bridge/examples/{}",
        env!("CARGO_MANIFEST_DIR"),
        name
    );
    fs::read_to_string(path).expect("read bridge example")
}

#[test]
fn parses_all_core_examples() {
    let manifest: NodeManifest =
        serde_json::from_str(&example("node_manifest.example.json")).unwrap();
    assert_eq!(manifest.schema, SCHEMA_NODE_MANIFEST);
    assert_eq!(manifest.capabilities.cpu_cores, 16);

    let plan: PlacementPlan =
        serde_json::from_str(&example("placement_plan.example.json")).unwrap();
    assert_eq!(plan.schema, SCHEMA_PLACEMENT_PLAN);
    assert!(validate_plan(&plan).is_ok());

    let job: InferenceJob = serde_json::from_str(&example("inference_job.example.json")).unwrap();
    assert_eq!(job.schema, SCHEMA_INFERENCE_JOB);
    assert!(!job.messages.is_empty());

    let round: FederatedRound =
        serde_json::from_str(&example("federated_round.example.json")).unwrap();
    assert_eq!(round.schema, SCHEMA_FEDERATED_ROUND);
    assert!(!round.participants.is_empty());

    let datapath: DatapathCapability =
        serde_json::from_str(&example("datapath_capability.example.json")).unwrap();
    assert_eq!(datapath.schema, SCHEMA_DATAPATH_CAPABILITY);
    assert_eq!(datapath.transport, "afxd");
}

#[test]
fn default_transport_is_ggml_rpc() {
    let transport = default_transport();
    assert_eq!(transport.name(), "ggml-rpc");
    assert!(transport.supports("tensor-split"));
    assert!(!transport.supports("afxd"));
}
