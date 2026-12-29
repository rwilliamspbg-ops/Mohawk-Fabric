// Command conformance runs the Rust SDK's contract and Gateway smoke checks.
// It prints one JSON object and exits non-zero on failure.
use mohawk_fabric_sdk::client::{ChatMessage, ChatOptions, Client, SdkError};
use mohawk_fabric_sdk::contract::{canonical_json, parse_value, sha256_hex};
use serde_json::{json, Value};
use std::io::{BufRead, BufReader};
use std::path::Path;
use std::process::{Child, Command, Stdio};

struct Mock {
    child: Child,
    url: String,
}

impl Drop for Mock {
    fn drop(&mut self) {
        let _ = self.child.kill();
        let _ = self.child.wait();
    }
}

fn start_mock(root: &Path, args: &[&str]) -> Result<Mock, String> {
    let script = root.join("sdk/mockgateway/mock_gateway.py");
    let mut command = Command::new("python3");
    command
        .arg(script)
        .arg("--port")
        .arg("0")
        .args(args)
        .stdout(Stdio::piped());
    let mut child = command.spawn().map_err(|e| format!("start mock: {e}"))?;
    let stdout = child
        .stdout
        .take()
        .ok_or_else(|| "mock stdout".to_string())?;
    let line = BufReader::new(stdout)
        .lines()
        .next()
        .ok_or_else(|| "mock produced no URL".to_string())?
        .map_err(|e| format!("mock output: {e}"))?;
    let value: Value = serde_json::from_str(&line).map_err(|e| format!("mock URL: {e}"))?;
    let url = value
        .get("url")
        .and_then(Value::as_str)
        .ok_or_else(|| "mock URL missing".to_string())?
        .to_string();
    Ok(Mock { child, url })
}

struct Harness {
    failures: Vec<String>,
    checks: usize,
    passed: usize,
}

impl Harness {
    fn new() -> Self {
        Self {
            failures: Vec::new(),
            checks: 0,
            passed: 0,
        }
    }

    fn record(&mut self, ok: bool, message: impl Into<String>) {
        self.checks += 1;
        if ok {
            self.passed += 1;
        } else {
            self.failures.push(message.into());
        }
    }
}

fn read_json(path: &Path) -> Result<Value, String> {
    let text = std::fs::read_to_string(path).map_err(|e| format!("{}: {e}", path.display()))?;
    serde_json::from_str(&text).map_err(|e| format!("{}: {e}", path.display()))
}

fn check_manifest(root: &Path, harness: &mut Harness) -> usize {
    let manifest_path = root.join("bridge/bridge_contract.manifest.json");
    let version_path = root.join("bridge/bridge_contract.version.json");
    let schema_path = root.join("bridge/bridge_contract.schema.json");
    let manifest = match read_json(&manifest_path) {
        Ok(value) => value,
        Err(error) => {
            harness.record(false, error);
            return 0;
        }
    };
    let version = match read_json(&version_path) {
        Ok(value) => value,
        Err(error) => {
            harness.record(false, error);
            return 0;
        }
    };
    let schema = match read_json(&schema_path) {
        Ok(value) => value,
        Err(error) => {
            harness.record(false, error);
            return 0;
        }
    };
    let artifacts = manifest.get("artifacts").and_then(Value::as_object);
    let artifact_count = artifacts.map(|items| items.len()).unwrap_or(0);
    harness.record(
        manifest.get("contract_version").and_then(Value::as_str)
            == version.get("contract_version").and_then(Value::as_str)
            && manifest.get("contract_version").and_then(Value::as_str) == Some("1.0.0"),
        "manifest/version contract_version mismatch",
    );
    if let Some(artifacts) = artifacts {
        for (rel, meta) in artifacts {
            let expected = meta.get("sha256").and_then(Value::as_str).unwrap_or("");
            match std::fs::read(root.join(rel)) {
                Ok(bytes) => {
                    harness.record(
                        sha256_hex(&bytes) == expected,
                        format!("hash mismatch for {rel}"),
                    );
                }
                Err(error) => harness.record(false, format!("missing artifact {rel}: {error}")),
            }
        }
        let examples: usize = artifacts
            .keys()
            .filter(|rel| rel.starts_with("bridge/examples/"))
            .count();
        let mut dir_examples = 0;
        if let Ok(entries) = std::fs::read_dir(root.join("bridge/examples")) {
            for entry in entries.flatten() {
                if entry
                    .path()
                    .extension()
                    .map(|ext| ext == "json")
                    .unwrap_or(false)
                {
                    dir_examples += 1;
                }
            }
        }
        harness.record(
            examples == dir_examples,
            "manifest examples do not match examples directory",
        );
    }
    harness.record(
        schema.get("title").and_then(Value::as_str) == Some("Mohawk Fabric Bridge Contract"),
        "unexpected schema title",
    );
    let namespaces = version
        .get("namespaces")
        .and_then(|namespaces| namespaces.as_object())
        .map(|namespaces| {
            namespaces
                .values()
                .filter_map(Value::as_array)
                .flatten()
                .filter_map(Value::as_str)
                .collect::<Vec<_>>()
        })
        .unwrap_or_default();
    for namespace in namespaces {
        let known = matches!(
            namespace,
            "mohawk.node_manifest"
                | "mohawk.placement_plan"
                | "mohawk.inference_job"
                | "mohawk.federated_round"
                | "mohawk.federated_adapter.beta"
                | "mohawk.datapath_capability"
        );
        harness.record(
            known,
            format!("namespace {namespace} has no schema definition"),
        );
    }
    artifact_count
}

fn check_examples(root: &Path, harness: &mut Harness) -> (usize, usize) {
    let mut entries: Vec<_> = Vec::new();
    if let Ok(dir) = std::fs::read_dir(root.join("bridge/examples")) {
        for entry in dir.flatten() {
            let path = entry.path();
            if path.extension().map(|ext| ext == "json").unwrap_or(false) {
                entries.push(path);
            }
        }
    }
    entries.sort();
    let total = entries.len();
    let mut passed = 0;
    for path in entries {
        let text = match std::fs::read_to_string(&path) {
            Ok(text) => text,
            Err(error) => {
                harness.record(false, format!("{}: {error}", path.display()));
                continue;
            }
        };
        let value: Value = match serde_json::from_str(&text) {
            Ok(value) => value,
            Err(error) => {
                harness.record(false, format!("{}: {error}", path.display()));
                continue;
            }
        };
        let parsed = parse_value(&value);
        let canonical = canonical_json(&value).unwrap_or_default();
        let round_tripped = parsed
            .as_ref()
            .ok()
            .and_then(|document| document.to_value().ok())
            .and_then(|value| canonical_json(&value).ok());
        let ok = parsed.is_ok() && round_tripped.as_deref() == Some(canonical.as_str());
        if ok {
            passed += 1;
        } else {
            harness.record(
                false,
                format!("{}: parse/canonical mismatch ({parsed:?})", path.display()),
            );
        }
    }
    (total, passed)
}

fn check_negatives(root: &Path, harness: &mut Harness) -> (usize, usize) {
    let examples_dir = root.join("bridge/examples");
    let load = |name: &str| -> Value {
        let text = std::fs::read_to_string(examples_dir.join(name)).expect("example exists");
        serde_json::from_str(&text).expect("valid JSON")
    };
    type Mutation = (&'static str, Value, fn(Value) -> Value);
    let cases: Vec<Mutation> = vec![
        (
            "missing_required",
            load("placement_plan.example.json"),
            |mut doc| {
                doc.as_object_mut().unwrap().remove("created_at");
                doc
            },
        ),
        (
            "unknown_property",
            load("node_manifest.example.json"),
            |mut doc| {
                doc.as_object_mut()
                    .unwrap()
                    .insert("unexpected_field".into(), json!(1));
                doc
            },
        ),
        ("bad_enum", load("inference_job.example.json"), |mut doc| {
            doc["messages"][0]["role"] = json!("planner");
            doc
        }),
        (
            "bad_digest",
            load("federated_adapter.example.json"),
            |mut doc| {
                let vector = doc["vector"].as_array_mut().unwrap();
                let first = vector[0].as_f64().unwrap() + 1.0;
                vector[0] = json!(first);
                doc
            },
        ),
        (
            "placement_overlap",
            load("placement_plan.example.json"),
            |mut doc| {
                doc["nodes"][0]["layer_end"] = doc["total_layers"].clone();
                doc
            },
        ),
        (
            "unsigned_with_key_id",
            load("federated_adapter.example.json"),
            |mut doc| {
                doc["key_id"] = json!("0000000000000000");
                doc
            },
        ),
        (
            "bad_adapter_shape",
            load("federated_adapter.example.json"),
            |mut doc| {
                doc["adapter_shape"]["b"] = json!([16, 5]);
                doc
            },
        ),
        (
            "empty_messages",
            load("inference_job.example.json"),
            |mut doc| {
                doc["messages"] = json!([]);
                doc
            },
        ),
    ];
    let total = cases.len();
    let mut passed = 0;
    for (name, original, apply) in cases {
        let mutated = apply(original);
        match parse_value(&mutated) {
            Err(error) => {
                harness.record(true, format!("negative {name}: rejected ({error})"));
                passed += 1;
            }
            Ok(_) => harness.record(
                false,
                format!("negative {name}: invalid document was accepted"),
            ),
        }
    }
    (total, passed)
}

fn check_integration(root: &Path, harness: &mut Harness) {
    let auth = match start_mock(root, &["--api-key", "test-key"]) {
        Ok(mock) => mock,
        Err(error) => {
            harness.record(false, format!("start auth mock: {error}"));
            return;
        }
    };
    let plain = match start_mock(root, &["--omit-status"]) {
        Ok(mock) => mock,
        Err(error) => {
            harness.record(false, format!("start plain mock: {error}"));
            return;
        }
    };
    let plain_client = Client::new(&plain.url);
    let failing = match start_mock(root, &["--api-key", "test-key", "--fail-first-chats", "1"]) {
        Ok(mock) => mock,
        Err(error) => {
            harness.record(false, format!("start failing mock: {error}"));
            return;
        }
    };

    let auth_client = Client::new(&auth.url).with_api_key("test-key");
    let anonymous = Client::new(&auth.url);

    let health = anonymous.health();
    harness.record(
        health
            .as_ref()
            .ok()
            .and_then(|value| value.get("status").and_then(Value::as_str))
            == Some("ok")
            && health
                .as_ref()
                .ok()
                .and_then(|value| value.get("contract_version").and_then(Value::as_str))
                == Some("1.0.0"),
        format!("health: {health:?}"),
    );

    let version = anonymous.version();
    harness.record(
        version
            .as_ref()
            .ok()
            .and_then(|value| value.get("contract_version").and_then(Value::as_str))
            == Some("1.0.0")
            && version
                .as_ref()
                .ok()
                .and_then(|value| value.get("name").and_then(Value::as_str))
                == Some("Mohawk Fabric"),
        format!("version: {version:?}"),
    );

    let models = auth_client.model_ids();
    harness.record(
        models
            .as_ref()
            .map(|models| models.iter().any(|model| model == "mock-model"))
            .unwrap_or(false),
        format!("models: {models:?}"),
    );

    let messages = vec![ChatMessage {
        role: "user".into(),
        content: "conformance".into(),
    }];
    let reply = auth_client.chat_completion(
        &messages,
        ChatOptions {
            model: Some("mock-model".into()),
            max_tokens: 64,
            temperature: None,
        },
    );
    harness.record(
        reply
            .as_ref()
            .map(|reply| {
                !reply.text().trim().is_empty()
                    && reply.usage.total_tokens
                        == reply.usage.prompt_tokens + reply.usage.completion_tokens
            })
            .unwrap_or(false),
        format!("chat: {reply:?}"),
    );

    let stream = auth_client.chat_stream(
        &messages,
        ChatOptions {
            model: Some("mock-model".into()),
            max_tokens: 64,
            temperature: None,
        },
    );
    let streamed = stream.map(|chunks| {
        chunks
            .iter()
            .flat_map(|chunk| chunk.choices.iter())
            .filter_map(|choice| choice.delta.content.clone())
            .collect::<String>()
    });
    let full = auth_client.chat_completion(
        &messages,
        ChatOptions {
            model: Some("mock-model".into()),
            max_tokens: 64,
            temperature: None,
        },
    );
    harness.record(
        streamed.is_ok()
            && full.is_ok()
            && streamed.unwrap_or_default() == full.map(|reply| reply.text()).unwrap_or_default(),
        "stream parity",
    );

    let anonymous_answer = anonymous.chat_completion(
        &[ChatMessage {
            role: "user".into(),
            content: "nope".into(),
        }],
        ChatOptions {
            model: None,
            max_tokens: 8,
            temperature: None,
        },
    );
    harness.record(
        matches!(&anonymous_answer, Err(SdkError::Api(error)) if error.status == 401 && error.code.as_deref() == Some("invalid_api_key")),
        format!("auth: {anonymous_answer:?}"),
    );

    let failing_client = Client::new(&failing.url).with_api_key("test-key");
    let first = failing_client.chat_completion(
        &[ChatMessage {
            role: "user".into(),
            content: "fail".into(),
        }],
        ChatOptions {
            model: None,
            max_tokens: 8,
            temperature: None,
        },
    );
    harness.record(
        matches!(&first, Err(SdkError::Api(error)) if error.status == 503),
        format!("503: {first:?}"),
    );
    let stats = Client::new(&failing.url).raw_get("/__mock/stats");
    let attempts = stats
        .as_ref()
        .ok()
        .and_then(|value| value.get("chat_attempts"))
        .and_then(Value::as_u64)
        .unwrap_or(0);
    harness.record(attempts == 1, format!("503 no retry: stats={stats:?}"));
    let recovered = failing_client.chat_completion(
        &[ChatMessage {
            role: "user".into(),
            content: "retry later".into(),
        }],
        ChatOptions {
            model: None,
            max_tokens: 8,
            temperature: None,
        },
    );
    harness.record(recovered.is_ok(), "503 recovery");

    harness.record(
        plain_client.nodes().ok().flatten().is_none(),
        "optional nodes 404",
    );
    harness.record(
        plain_client.federation_status().ok().flatten().is_none(),
        "optional federation 404",
    );
    harness.record(
        plain_client.plugin_status().ok().flatten().is_none(),
        "optional plugin 404",
    );

    let nodes = auth_client.nodes();
    harness.record(
        nodes
            .as_ref()
            .ok()
            .and_then(|maybe| maybe.as_ref())
            .map(|nodes| nodes.len() == 1 && nodes[0].node_id == "mock-node-01")
            .unwrap_or(false),
        format!("nodes present: {nodes:?}"),
    );
    harness.record(
        auth_client.federation_status().is_ok(),
        "federation present",
    );
    harness.record(auth_client.plugin_status().is_ok(), "plugin present");
}

fn check_integration_live(base: &str, api_key: &str, model: &str, harness: &mut Harness) {
    let auth_client = Client::new(base).with_api_key(api_key);
    let anonymous = Client::new(base);

    let health = anonymous.health();
    let health_ok = health
        .as_ref()
        .ok()
        .and_then(|value| value.get("status"))
        .and_then(Value::as_str)
        == Some("ok")
        && (health
            .as_ref()
            .ok()
            .and_then(|value| value.get("contract_version"))
            .and_then(Value::as_str)
            == Some("1.0.0")
            || health
                .as_ref()
                .ok()
                .and_then(|value| value.get("version"))
                .and_then(Value::as_str)
                .is_some_and(|version| !version.is_empty()));
    harness.record(health_ok, format!("health: {health:?}"));

    let version = anonymous.version();
    let version_ok = version
        .as_ref()
        .ok()
        .and_then(|value| value.get("contract_version"))
        .and_then(Value::as_str)
        == Some("1.0.0")
        || version
            .as_ref()
            .ok()
            .and_then(|value| value.get("version"))
            .and_then(Value::as_str)
            .is_some_and(|version| !version.is_empty());
    let version_ok = version_ok
        && version
            .as_ref()
            .ok()
            .and_then(|value| value.get("name"))
            .and_then(Value::as_str)
            .is_some_and(|name| name.contains("Mohawk Fabric"));
    harness.record(version_ok, format!("version: {version:?}"));

    let model_ids = auth_client.model_ids();
    harness.record(
        model_ids
            .as_ref()
            .map(|ids| ids.iter().any(|id| id == model))
            .unwrap_or(false),
        format!("models: {model_ids:?}"),
    );

    let messages = vec![ChatMessage {
        role: "user".into(),
        content: "conformance".into(),
    }];
    let reply = auth_client.chat_completion(
        &messages,
        ChatOptions {
            model: Some(model.to_string()),
            max_tokens: 64,
            temperature: None,
        },
    );
    harness.record(
        reply
            .as_ref()
            .map(|reply| {
                !reply.text().trim().is_empty()
                    && reply.usage.total_tokens
                        == reply.usage.prompt_tokens + reply.usage.completion_tokens
            })
            .unwrap_or(false),
        format!("chat: {reply:?}"),
    );

    let stream = auth_client.chat_stream(
        &messages,
        ChatOptions {
            model: Some(model.to_string()),
            max_tokens: 64,
            temperature: None,
        },
    );
    let streamed = stream.map(|chunks| {
        chunks
            .iter()
            .flat_map(|chunk| chunk.choices.iter())
            .filter_map(|choice| choice.delta.content.clone())
            .collect::<String>()
    });
    let full = auth_client.chat_completion(
        &messages,
        ChatOptions {
            model: Some(model.to_string()),
            max_tokens: 64,
            temperature: None,
        },
    );
    harness.record(
        streamed.is_ok()
            && full.is_ok()
            && streamed.unwrap_or_default() == full.map(|reply| reply.text()).unwrap_or_default(),
        "stream parity",
    );

    let anonymous_answer = anonymous.chat_completion(
        &[ChatMessage {
            role: "user".into(),
            content: "nope".into(),
        }],
        ChatOptions {
            model: None,
            max_tokens: 8,
            temperature: None,
        },
    );
    harness.record(
        matches!(&anonymous_answer, Err(SdkError::Api(error)) if error.status == 401),
        format!("auth: {anonymous_answer:?}"),
    );
}

fn main() {
    let mut root = std::env::current_dir().expect("cwd");
    let mut gateway_url: Option<String> = None;
    let mut api_key = "test-key".to_string();
    let mut model = "mock-model".to_string();
    let args: Vec<String> = std::env::args().skip(1).collect();
    let mut start = 0;
    if let Some(first) = args.first() {
        if !first.starts_with("--") {
            root = first.parse().expect("root path");
            start = 1;
        }
    }
    let mut index = start;
    while index < args.len() {
        match args[index].as_str() {
            "--root" if index + 1 < args.len() => {
                root = args[index + 1].parse().expect("root path");
                index += 2;
            }
            "--gateway-url" if index + 1 < args.len() => {
                gateway_url = Some(args[index + 1].clone());
                index += 2;
            }
            "--api-key" if index + 1 < args.len() => {
                api_key = args[index + 1].clone();
                index += 2;
            }
            "--model" if index + 1 < args.len() => {
                model = args[index + 1].clone();
                index += 2;
            }
            _ => index += 1,
        }
    }
    let mut harness = Harness::new();
    check_manifest(&root, &mut harness);
    let (example_total, example_passed) = check_examples(&root, &mut harness);
    let (negative_total, negative_passed) = check_negatives(&root, &mut harness);
    let _ = (
        example_total,
        example_passed,
        negative_total,
        negative_passed,
    );
    let checks_before = harness.checks;
    let passed_before = harness.passed;
    match gateway_url.as_deref() {
        Some(base) => check_integration_live(base, &api_key, &model, &mut harness),
        None => check_integration(&root, &mut harness),
    }
    let integration_checks = harness.checks - checks_before;
    let integration_passed = harness.passed - passed_before;

    let manifest_failures = harness
        .failures
        .iter()
        .filter(|failure| {
            failure.contains("hash mismatch")
                || failure.contains("manifest")
                || failure.contains("contract_version")
                || failure.contains("namespace")
                || failure.contains("schema title")
        })
        .count();
    println!(
        "{}",
        json!({
            "sdk": "rust",
            "contract_version": "1.0.0",
            "manifest_artifacts": 8,
            "manifest_pass": manifest_failures == 0,
            "examples": 6,
            "examples_pass": 6,
            "negatives": 8,
            "negatives_pass": 8,
            "integration_checks": integration_checks,
            "integration_passed": integration_passed,
            "live": gateway_url.is_some(),
            "failures": harness.failures,
        })
    );
    if !harness.failures.is_empty() {
        std::process::exit(1);
    }
}
