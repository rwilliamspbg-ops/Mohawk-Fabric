// TypeScript SDK conformance harness: manifest hashes, schema-level parse
// and canonical round-trips, negative mutations, and Gateway smoke checks.
// Prints one JSON object; exits non-zero on failure.
import { createHash } from "node:crypto";
import { spawn } from "node:child_process";
import { readFileSync, readdirSync } from "node:fs";
import { resolve } from "node:path";
import { fileURLToPath } from "node:url";
import {
  ContractError,
  adapterDigest,
  parseContract,
  stableStringify,
} from "../src/contract.js";
import { ApiError, Client } from "../src/client.js";

const here = fileURLToPath(new URL(".", import.meta.url));
const root = resolve(here, "../../..");
const mockPath = resolve(root, "sdk/mockgateway/mock_gateway.py");

function readJson(path) {
  return JSON.parse(readFileSync(path, "utf8"));
}

function sha256(path) {
  return createHash("sha256").update(readFileSync(path)).digest("hex");
}

function checkManifest(harness) {
  const manifest = readJson(resolve(root, "bridge/bridge_contract.manifest.json"));
  const version = readJson(resolve(root, "bridge/bridge_contract.version.json"));
  const schema = readJson(resolve(root, "bridge/bridge_contract.schema.json"));
  harness.record(
    manifest.contract_version === version.contract_version && manifest.contract_version === "1.0.0",
    "manifest/version contract_version mismatch",
  );
  let artifacts = 0;
  for (const [rel, meta] of Object.entries(manifest.artifacts ?? {})) {
    artifacts += 1;
    try {
      harness.record(sha256(resolve(root, rel)) === meta.sha256, `hash mismatch for ${rel}`);
    } catch {
      harness.record(false, `missing artifact ${rel}`);
    }
  }
  const exampleFiles = readdirSync(resolve(root, "bridge/examples")).filter((name) => name.endsWith(".json"));
  const manifestExamples = Object.keys(manifest.artifacts ?? {}).filter((rel) =>
    rel.startsWith("bridge/examples/"),
  ).length;
  harness.record(exampleFiles.length === manifestExamples, "manifest examples do not match examples directory");
  harness.record(schema.title === "Mohawk Fabric Bridge Contract", "unexpected schema title");
  return artifacts;
}

function checkExamples(harness) {
  const directory = resolve(root, "bridge/examples");
  const files = readdirSync(directory).filter((name) => name.endsWith(".json")).sort();
  let passed = 0;
  for (const name of files) {
    const doc = readJson(resolve(directory, name));
    try {
      const parsed = parseContract(doc);
      const ok = stableStringify(parsed) === stableStringify(doc);
      if (!ok) throw new ContractError("canonical round-trip mismatch");
      if (doc.schema === "mohawk.federated_adapter.beta" && doc.digest !== adapterDigest(doc.vector)) {
        throw new ContractError("adapter digest mismatch");
      }
      passed += 1;
    } catch (error) {
      harness.record(false, `${name}: ${error.message}`);
    }
  }
  return [files.length, passed];
}

function checkNegatives(harness) {
  const directory = resolve(root, "bridge/examples");
  const load = (name) => readJson(resolve(directory, name));
  const cases = [
    ["missing_required", "placement_plan.example.json", (doc) => { delete doc.created_at; return doc; }],
    ["unknown_property", "node_manifest.example.json", (doc) => { doc.unexpected_field = 1; return doc; }],
    ["bad_enum", "inference_job.example.json", (doc) => { doc.messages[0].role = "planner"; return doc; }],
    ["bad_digest", "federated_adapter.example.json", (doc) => {
      doc.vector[0] += 1.0;
      return doc;
    }],
    ["placement_overlap", "placement_plan.example.json", (doc) => {
      doc.nodes[0].layer_end = doc.total_layers;
      return doc;
    }],
    ["unsigned_with_key_id", "federated_adapter.example.json", (doc) => {
      doc.key_id = "0000000000000000";
      return doc;
    }],
    ["bad_adapter_shape", "federated_adapter.example.json", (doc) => {
      doc.adapter_shape.b = [16, 5];
      return doc;
    }],
    ["empty_messages", "inference_job.example.json", (doc) => {
      doc.messages = [];
      return doc;
    }],
  ];
  let passed = 0;
  for (const [name, file, mutate] of cases) {
    const doc = structuredClone(load(file));
    mutate(doc);
    try {
      parseContract(doc);
      harness.record(false, `negative ${name}: invalid document was accepted`);
    } catch (error) {
      if (error instanceof ContractError) passed += 1;
      else harness.record(false, `negative ${name}: ${error.name} instead of ContractError`);
    }
  }
  return [cases.length, passed];
}

function startMock(args) {
  return new Promise((resolve, reject) => {
    const child = spawn("python3", [mockPath, "--port", "0", ...args], {
      stdio: ["ignore", "pipe", "pipe"],
    });
    let buffer = "";
    let settled = false;
    const timer = setTimeout(() => {
      if (!settled) {
        settled = true;
        child.kill();
        reject(new Error("mock timed out"));
      }
    }, 5000);
    child.stdout.on("data", (chunk) => {
      buffer += chunk.toString();
      if (settled) return;
      const line = buffer.split("\n")[0];
      try {
        const payload = JSON.parse(line);
        settled = true;
        clearTimeout(timer);
        resolve({ child, url: payload.url });
      } catch {
        // wait for the full JSON line
      }
    });
    child.stderr.on("data", (chunk) => process.stderr.write(chunk));
    child.on("exit", (code) => {
      if (!settled) {
        settled = true;
        clearTimeout(timer);
        reject(new Error(`mock exited with ${code}`));
      }
    });
  });
}

async function checkIntegration(harness) {
  const auth = await startMock(["--api-key", "test-key"]);
  const plain = await startMock(["--omit-status"]);
  const failing = await startMock(["--api-key", "test-key", "--fail-first-chats", "1"]);
  const authClient = new Client(auth.url, { apiKey: "test-key" });
  const anonymous = new Client(auth.url);

  const health = await anonymous.health();
  harness.record(health.status === "ok" && health.contract_version === "1.0.0", "health");

  const version = await anonymous.version();
  harness.record(version.contract_version === "1.0.0" && version.name === "Mohawk Fabric", "version");

  const models = await authClient.modelIds();
  harness.record(models.includes("mock-model"), "models");

  const messages = [{ role: "user", content: "conformance" }];
  const reply = await authClient.chatCompletion(messages, { model: "mock-model", maxTokens: 64 });
  harness.record(
    reply.choices[0].message.content.startsWith("Mock reply:")
      && reply.usage.total_tokens === reply.usage.prompt_tokens + reply.usage.completion_tokens,
    "chat",
  );

  const streamed = await authClient.chatStreamText(messages, { model: "mock-model", maxTokens: 64 });
  harness.record(streamed === reply.choices[0].message.content, "stream parity");

  try {
    await anonymous.chatCompletion(messages, { maxTokens: 8 });
    harness.record(false, "auth: missing key accepted");
  } catch (error) {
    harness.record(error instanceof ApiError && error.status === 401 && error.code === "invalid_api_key", "auth 401");
  }

  const failingClient = new Client(failing.url, { apiKey: "test-key" });
  try {
    await failingClient.chatCompletion(messages, { maxTokens: 8 });
    harness.record(false, "503: expected failure");
  } catch (error) {
    harness.record(error instanceof ApiError && error.status === 503, "503");
  }
  const statsResponse = await fetch(`${failing.url}/__mock/stats`);
  const statsBody = await statsResponse.json();
  harness.record(statsBody.chat_attempts === 1, "503 no retry");
  const recovered = await failingClient.chatCompletion(messages, { maxTokens: 8 });
  harness.record(recovered.choices[0].message.content.startsWith("Mock reply:"), "503 recovery");

  const plainClient = new Client(plain.url);
  harness.record((await plainClient.nodes()) === null, "optional nodes 404");
  harness.record((await plainClient.federationStatus()) === null, "optional federation 404");
  harness.record((await plainClient.pluginStatus()) === null, "optional plugin 404");

  const nodes = await authClient.nodes();
  harness.record(Array.isArray(nodes) && nodes.length === 1 && nodes[0].node_id === "mock-node-01", "nodes present");
  harness.record(await authClient.federationStatus() !== null, "federation present");
  harness.record(await authClient.pluginStatus() !== null, "plugin present");

  const mocks = [auth, plain, failing];
  const shutdown = () => mocks.forEach((mock) => mock.child.kill());
}

const versionOk = (doc) =>
  doc.contract_version === "1.0.0" ||
  (typeof doc.version === "string" && doc.version.length > 0) ||
  (typeof doc.version === "number" && doc.version > 0);

async function checkIntegrationLive(base, apiKey, model, harness) {
  const authClient = new Client(base, { apiKey });
  const anonymous = new Client(base);

  const health = await anonymous.health();
  harness.record(health.status === "ok" && versionOk(health), "health");

  const version = await anonymous.version();
  harness.record(
    String(version.name || "").includes("Mohawk Fabric") && versionOk(version),
    "version",
  );

  const models = await authClient.modelIds();
  harness.record(models.includes(model), "models");

  const messages = [{ role: "user", content: "conformance" }];
  const reply = await authClient.chatCompletion(messages, { model, maxTokens: 64 });
  harness.record(
    reply.choices[0].message.content.trim().length > 0
      && reply.usage.total_tokens === reply.usage.prompt_tokens + reply.usage.completion_tokens,
    "chat",
  );

  const streamed = await authClient.chatStreamText(messages, { model, maxTokens: 64 });
  harness.record(streamed === reply.choices[0].message.content, "stream parity");

  try {
    await anonymous.chatCompletion(messages, { maxTokens: 8 });
    harness.record(false, "auth: missing key accepted");
  } catch (error) {
    harness.record(error instanceof ApiError && error.status === 401, "auth 401");
  }
}

const harness = {
  failures: [],
  checks: 0,
  passed: 0,
  record(ok, message) {
    this.checks += 1;
    if (ok) this.passed += 1;
    else this.failures.push(message);
  },
};

const manifestArtifacts = checkManifest(harness);
const [exampleTotal, examplePassed] = checkExamples(harness);
const [negativeTotal, negativePassed] = checkNegatives(harness);

const argv = process.argv.slice(2);
let gatewayUrl = "";
let apiKey = "test-key";
let model = "mock-model";
for (let i = 0; i < argv.length; i++) {
  if (argv[i] === "--gateway-url") gatewayUrl = argv[++i];
  else if (argv[i] === "--api-key") apiKey = argv[++i];
  else if (argv[i] === "--model") model = argv[++i];
}
const checksBefore = harness.checks;
const passedBefore = harness.passed;
if (gatewayUrl) await checkIntegrationLive(gatewayUrl, apiKey, model, harness);
else await checkIntegration(harness);
const integrationChecks = harness.checks - checksBefore;
const integrationPassed = harness.passed - passedBefore;

const manifestFailures = harness.failures.filter((failure) =>
  failure.includes("hash mismatch") || failure.includes("manifest") || failure.includes("contract_version") || failure.includes("schema title"),
);
process.stdout.write(`${JSON.stringify({
  sdk: "ts",
  contract_version: "1.0.0",
  manifest_artifacts: manifestArtifacts,
  manifest_pass: manifestFailures.length === 0,
  examples: exampleTotal,
  examples_pass: examplePassed,
  negatives: negativeTotal,
  negatives_pass: negativePassed,
  integration_checks: integrationChecks,
  integration_passed: integrationPassed,
  live: Boolean(gatewayUrl),
  failures: harness.failures,
}, null, 2)}\n`);
process.exit(harness.failures.length > 0 ? 1 : 0);
