// Mohawk Fabric TypeScript SDK: contract v1.0.0 models and strict parsing.
// Zero runtime dependencies. Canonical JSON and the adapter digest follow the
// bridge contract (SHA-256 over little-endian float64 values).

import { createHash } from "node:crypto";

export const CONTRACT_VERSION = "1.0.0";

export const SCHEMA_NODE_MANIFEST = "mohawk.node_manifest";
export const SCHEMA_PLACEMENT_PLAN = "mohawk.placement_plan";
export const SCHEMA_INFERENCE_JOB = "mohawk.inference_job";
export const SCHEMA_FEDERATED_ROUND = "mohawk.federated_round";
export const SCHEMA_FEDERATED_ADAPTER = "mohawk.federated_adapter.beta";
export const SCHEMA_DATAPATH_CAPABILITY = "mohawk.datapath_capability";

const ROLES = new Set(["system", "user", "assistant", "tool"]);
const STRATEGIES = new Set(["fedavg", "median", "trimmed_mean", "multikrum"]);
const ROUND_STATUSES = new Set(["planned", "running", "aggregated", "verified", "published", "failed"]);
const ACCELERATOR_KINDS = new Set(["cpu", "cuda", "rocm", "vulkan", "metal", "npu"]);
const TRANSPORTS = new Set(["ggml-rpc", "afxd"]);
const HEX16 = /^[0-9a-fA-F]{16}$/;
const HEX64 = /^[0-9a-fA-F]{64}$/;
const DIGEST = /^sha256:[0-9a-f]{64}$/;
const RFC3339 = /^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(\.\d+)?(Z|[+-]\d{2}:\d{2})$/;

export class ContractError extends Error {
  constructor(message) {
    super(`contract: ${message}`);
    this.name = "ContractError";
  }
}

function assertObject(value, name) {
  if (value === null || typeof value !== "object" || Array.isArray(value)) {
    throw new ContractError(`${name}: expected object`);
  }
}

function checkKeys(doc, allowed, required, name) {
  const extra = Object.keys(doc).filter((key) => !allowed.includes(key)).sort();
  if (extra.length > 0) throw new ContractError(`${name}: unexpected field(s): ${extra.join(", ")}`);
  const missing = required.filter((key) => !(key in doc));
  if (missing.length > 0) throw new ContractError(`${name}: missing required field(s): ${missing.join(", ")}`);
}

function requireString(doc, key, name, { minLength = 1, pattern } = {}) {
  const value = doc[key];
  if (typeof value !== "string") throw new ContractError(`${name}.${key}: expected string`);
  if (value.length < minLength) throw new ContractError(`${name}.${key}: too short`);
  if (pattern && !pattern.test(value)) throw new ContractError(`${name}.${key}: bad pattern`);
  return value;
}

function requireInteger(doc, key, name, { minimum } = {}) {
  const value = doc[key];
  if (typeof value !== "number" || !Number.isInteger(value)) {
    throw new ContractError(`${name}.${key}: expected integer`);
  }
  if (minimum !== undefined && value < minimum) {
    throw new ContractError(`${name}.${key}: must be >= ${minimum}`);
  }
  return value;
}

function requireNumber(doc, key, name) {
  const value = doc[key];
  if (typeof value !== "number" || !Number.isFinite(value)) {
    throw new ContractError(`${name}.${key}: expected number`);
  }
  return value;
}

function requireBoolean(doc, key, name) {
  const value = doc[key];
  if (typeof value !== "boolean") throw new ContractError(`${name}.${key}: expected boolean`);
  return value;
}

function requireTimestamp(doc, key, name) {
  const value = requireString(doc, key, name);
  if (!RFC3339.test(value)) throw new ContractError(`${name}.${key}: invalid RFC3339 timestamp`);
  return value;
}

function parseStringList(doc, key, name, allowed) {
  if (!Array.isArray(doc[key])) throw new ContractError(`${name}.${key}: expected array`);
  for (const item of doc[key]) {
    if (typeof item !== "string") throw new ContractError(`${name}.${key}: expected strings`);
    if (allowed && !allowed.has(item)) throw new ContractError(`${name}.${key}: unsupported value ${item}`);
  }
  return doc[key];
}

export function stableStringify(value) {
  if (value === null || typeof value !== "object") return JSON.stringify(value);
  if (Array.isArray(value)) return `[${value.map(stableStringify).join(",")}]`;
  const keys = Object.keys(value).sort();
  return `{${keys.map((key) => `${JSON.stringify(key)}:${stableStringify(value[key])}`).join(",")}}`;
}

export function adapterDigest(vector) {
  if (!Array.isArray(vector) || vector.length !== 64) {
    throw new ContractError("vector: expected 64 values");
  }
  const hash = createHash("sha256");
  for (const value of vector) {
    if (typeof value !== "number" || !Number.isFinite(value)) {
      throw new ContractError("vector: expected finite numbers");
    }
    const buffer = Buffer.allocUnsafe(8);
    buffer.writeDoubleLE(value, 0);
    hash.update(buffer);
  }
  return `sha256:${hash.digest("hex")}`;
}

function b64urlDecode(text) {
  return Buffer.from(text, "base64url");
}

function checkAdapter(adapter) {
  if (adapter.dimension !== 64) throw new ContractError("dimension: expected 64");
  if (adapter.vector.length !== 64) throw new ContractError("vector: expected 64 values");
  if (adapter.digest !== adapterDigest(adapter.vector)) {
    throw new ContractError("digest: does not match sha256 LE float64 of vector");
  }
  if (adapter.adapter_shape.a.join(",") !== "4,16" || adapter.adapter_shape.b.join(",") !== "16,4") {
    throw new ContractError("adapter_shape: expected a=[4,16], b=[16,4]");
  }
  if (adapter.adapter_a.length !== 4 || adapter.adapter_a.some((row) => row.length !== 16)) {
    throw new ContractError("adapter_a: expected 4x16");
  }
  if (adapter.adapter_shape.b[0] * adapter.adapter_shape.b[1] !== adapter.vector.length) {
    throw new ContractError("adapter_shape.b does not match vector length");
  }
  if (adapter.selected.length === 0) throw new ContractError("selected: expected at least one index");
  if (new Set(adapter.selected).size !== adapter.selected.length) {
    throw new ContractError("selected: duplicate indices");
  }
  if (adapter.key_id === "") {
    if (adapter.signature !== "" || adapter.signature_payload !== "") {
      throw new ContractError("unsigned artifact must not carry signature fields without key_id");
    }
    return;
  }
  if (!HEX16.test(adapter.key_id)) throw new ContractError("key_id: expected 16 hex characters");
  if (!HEX64.test(adapter.signature)) throw new ContractError("signature: expected 64 hex characters");
  if (adapter.signature_payload === "") throw new ContractError("signed artifact must carry signature_payload");
  let text;
  try {
    text = b64urlDecode(adapter.signature_payload).toString("utf8");
  } catch {
    throw new ContractError("signature_payload: invalid base64url");
  }
  let parsed;
  try {
    parsed = JSON.parse(text);
  } catch {
    throw new ContractError("signature_payload: invalid JSON");
  }
  if (stableStringify(parsed) !== text) {
    throw new ContractError("signature_payload: expected compact canonical JSON");
  }
  const expected = { ...adapter };
  delete expected.signature;
  delete expected.key_id;
  delete expected.signature_payload;
  if (stableStringify(parsed) !== stableStringify(expected)) {
    throw new ContractError("signature_payload: does not match the artifact minus signature fields");
  }
}

function checkPlacement(plan) {
  const covered = new Array(plan.total_layers).fill(false);
  for (const shard of plan.nodes) {
    if (shard.layer_start >= shard.layer_end) {
      throw new ContractError(`shard ${shard.node_id} has empty range ${shard.layer_start}-${shard.layer_end}`);
    }
    if (shard.layer_end > plan.total_layers) {
      throw new ContractError(`shard ${shard.node_id} ends past total_layers`);
    }
    for (let layer = shard.layer_start; layer < shard.layer_end; layer += 1) {
      if (covered[layer]) throw new ContractError(`layer ${layer} is covered more than once`);
      covered[layer] = true;
    }
  }
  for (let layer = 0; layer < covered.length; layer += 1) {
    if (!covered[layer]) throw new ContractError(`coverage gap at layer ${layer}`);
  }
}

/**
 * Parse one contract document, enforcing required fields, additionalProperties
 * false, enums, constants, bounds, and contract semantics.
 */
export function parseContract(doc) {
  assertObject(doc, "document");
  if (typeof doc.schema !== "string") throw new ContractError("document: missing schema");

  if (doc.schema === SCHEMA_NODE_MANIFEST) {
    checkKeys(doc, ["schema", "node_id", "created_at", "capabilities"],
      ["schema", "node_id", "created_at", "capabilities"], "node_manifest");
    if (doc.schema !== SCHEMA_NODE_MANIFEST) throw new ContractError("node_manifest.schema");
    requireString(doc, "node_id", "node_manifest");
    requireTimestamp(doc, "created_at", "node_manifest");
    assertObject(doc.capabilities, "capabilities");
    checkKeys(doc.capabilities,
      ["os", "arch", "cpu_cores", "ram_bytes", "max_model_bytes", "max_layers", "accelerators", "transports"],
      ["os", "arch", "cpu_cores", "ram_bytes", "max_model_bytes", "max_layers"], "capabilities");
    requireString(doc.capabilities, "os", "capabilities");
    requireString(doc.capabilities, "arch", "capabilities");
    requireInteger(doc.capabilities, "cpu_cores", "capabilities", { minimum: 1 });
    requireInteger(doc.capabilities, "ram_bytes", "capabilities", { minimum: 1 });
    requireInteger(doc.capabilities, "max_model_bytes", "capabilities", { minimum: 0 });
    requireInteger(doc.capabilities, "max_layers", "capabilities", { minimum: 1 });
    if (doc.capabilities.accelerators !== undefined) {
      if (!Array.isArray(doc.capabilities.accelerators)) throw new ContractError("capabilities.accelerators: expected array");
      doc.capabilities.accelerators.forEach((accelerator, index) => {
        assertObject(accelerator, `capabilities.accelerators[${index}]`);
        checkKeys(accelerator, ["kind", "vram_bytes", "compute"], ["kind"], "accelerator");
        requireString(accelerator, "kind", "accelerator");
        if (!ACCELERATOR_KINDS.has(accelerator.kind)) {
          throw new ContractError(`capabilities.accelerators[${index}].kind: unsupported value ${accelerator.kind}`);
        }
        if (accelerator.vram_bytes !== undefined) requireInteger(accelerator, "vram_bytes", "accelerator", { minimum: 0 });
        if (accelerator.compute !== undefined) requireString(accelerator, "compute", "accelerator", { minLength: 0 });
      });
    }
    if (doc.capabilities.transports !== undefined) {
      parseStringList(doc.capabilities, "transports", "capabilities.transports", TRANSPORTS);
    }
    return doc;
  }

  if (doc.schema === SCHEMA_PLACEMENT_PLAN) {
    checkKeys(doc, ["schema", "plan_id", "created_at", "model_digest", "total_layers", "nodes"],
      ["schema", "plan_id", "created_at", "model_digest", "total_layers", "nodes"], "placement_plan");
    if (doc.schema !== SCHEMA_PLACEMENT_PLAN) throw new ContractError("placement_plan.schema");
    requireString(doc, "plan_id", "placement_plan");
    requireTimestamp(doc, "created_at", "placement_plan");
    requireString(doc, "model_digest", "placement_plan");
    requireInteger(doc, "total_layers", "placement_plan", { minimum: 1 });
    if (!Array.isArray(doc.nodes) || doc.nodes.length === 0) {
      throw new ContractError("placement_plan.nodes: expected non-empty array");
    }
    doc.nodes.forEach((shard, index) => {
      assertObject(shard, `nodes[${index}]`);
      checkKeys(shard, ["node_id", "layer_start", "layer_end", "weight_bytes", "transport"],
        ["node_id", "layer_start", "layer_end", "weight_bytes", "transport"], "node_shard");
      requireString(shard, "node_id", "node_shard");
      requireInteger(shard, "layer_start", "node_shard", { minimum: 0 });
      requireInteger(shard, "layer_end", "node_shard", { minimum: 1 });
      requireInteger(shard, "weight_bytes", "node_shard", { minimum: 0 });
      requireString(shard, "transport", "node_shard");
      if (!TRANSPORTS.has(shard.transport)) {
        throw new ContractError(`nodes[${index}].transport: unsupported value ${shard.transport}`);
      }
    });
    checkPlacement(doc);
    return doc;
  }

  if (doc.schema === SCHEMA_INFERENCE_JOB) {
    checkKeys(doc,
      ["schema", "job_id", "plan_id", "model_digest", "created_at", "messages", "max_tokens", "stream", "timeout_ms", "priority"],
      ["schema", "job_id", "plan_id", "model_digest", "created_at", "messages", "max_tokens", "stream", "timeout_ms", "priority"],
      "inference_job");
    if (doc.schema !== SCHEMA_INFERENCE_JOB) throw new ContractError("inference_job.schema");
    requireString(doc, "job_id", "inference_job");
    requireString(doc, "plan_id", "inference_job");
    requireString(doc, "model_digest", "inference_job");
    requireTimestamp(doc, "created_at", "inference_job");
    if (!Array.isArray(doc.messages) || doc.messages.length === 0) {
      throw new ContractError("inference_job.messages: expected non-empty array");
    }
    doc.messages.forEach((message, index) => {
      assertObject(message, `messages[${index}]`);
      checkKeys(message, ["role", "content"], ["role", "content"], "message");
      if (!ROLES.has(message.role)) throw new ContractError(`messages[${index}].role: unsupported value ${message.role}`);
      if (typeof message.content !== "string") throw new ContractError(`messages[${index}].content: expected string`);
    });
    requireInteger(doc, "max_tokens", "inference_job", { minimum: 1 });
    requireBoolean(doc, "stream", "inference_job");
    requireInteger(doc, "timeout_ms", "inference_job", { minimum: 1 });
    requireInteger(doc, "priority", "inference_job");
    return doc;
  }

  if (doc.schema === SCHEMA_FEDERATED_ROUND) {
    checkKeys(doc, ["schema", "round_id", "created_at", "strategy", "status", "participants"],
      ["schema", "round_id", "created_at", "strategy", "status", "participants"], "federated_round");
    if (doc.schema !== SCHEMA_FEDERATED_ROUND) throw new ContractError("federated_round.schema");
    requireString(doc, "round_id", "federated_round");
    requireTimestamp(doc, "created_at", "federated_round");
    requireString(doc, "strategy", "federated_round");
    if (!STRATEGIES.has(doc.strategy)) throw new ContractError(`strategy: unsupported value ${doc.strategy}`);
    requireString(doc, "status", "federated_round");
    if (!ROUND_STATUSES.has(doc.status)) throw new ContractError(`status: unsupported value ${doc.status}`);
    if (!Array.isArray(doc.participants) || doc.participants.length === 0) {
      throw new ContractError("participants: expected non-empty array");
    }
    doc.participants.forEach((participant, index) => {
      assertObject(participant, `participants[${index}]`);
      checkKeys(participant, ["client_id", "update_digest", "bytes"], ["client_id"], "participant");
      requireString(participant, "client_id", "participant");
      if (participant.update_digest !== undefined) requireString(participant, "update_digest", "participant", { minLength: 0 });
      if (participant.bytes !== undefined) requireInteger(participant, "bytes", "participant", { minimum: 0 });
    });
    return doc;
  }

  if (doc.schema === SCHEMA_FEDERATED_ADAPTER) {
    checkKeys(doc,
      ["schema", "round_id", "strategy", "base_model", "dimension", "adapter_shape", "adapter_a",
        "selected", "vector", "digest", "created_at", "signature_payload", "signature", "key_id"],
      ["schema", "round_id", "strategy", "base_model", "dimension", "adapter_shape", "adapter_a",
        "selected", "vector", "digest", "created_at"], "federated_adapter");
    if (doc.schema !== SCHEMA_FEDERATED_ADAPTER) throw new ContractError("federated_adapter.schema");
    requireString(doc, "round_id", "federated_adapter");
    requireString(doc, "strategy", "federated_adapter");
    if (!STRATEGIES.has(doc.strategy)) throw new ContractError(`strategy: unsupported value ${doc.strategy}`);
    requireString(doc, "base_model", "federated_adapter");
    requireInteger(doc, "dimension", "federated_adapter", { minimum: 64 });
    if (doc.dimension !== 64) throw new ContractError("dimension: expected 64");
    assertObject(doc.adapter_shape, "adapter_shape");
    checkKeys(doc.adapter_shape, ["a", "b"], ["a", "b"], "adapter_shape");
    if (!Array.isArray(doc.adapter_shape.a) || doc.adapter_shape.a.join(",") !== "4,16") {
      throw new ContractError("adapter_shape.a: expected [4,16]");
    }
    if (!Array.isArray(doc.adapter_shape.b) || doc.adapter_shape.b.join(",") !== "16,4") {
      throw new ContractError("adapter_shape.b: expected [16,4]");
    }
    if (!Array.isArray(doc.adapter_a) || doc.adapter_a.length !== 4) {
      throw new ContractError("adapter_a: expected 4 rows");
    }
    doc.adapter_a.forEach((row, index) => {
      if (!Array.isArray(row) || row.length !== 16) {
        throw new ContractError(`adapter_a[${index}]: expected 16 values`);
      }
      row.forEach((value, column) => requireNumber({ v: value }, "v", `adapter_a[${index}][${column}]`));
    });
    if (!Array.isArray(doc.selected) || doc.selected.length === 0) {
      throw new ContractError("selected: expected non-empty array");
    }
    doc.selected.forEach((index, position) => {
      if (typeof index !== "number" || !Number.isInteger(index) || index < 0) {
        throw new ContractError(`selected[${position}]: expected non-negative integer`);
      }
    });
    if (!Array.isArray(doc.vector) || doc.vector.length !== 64) {
      throw new ContractError("vector: expected 64 values");
    }
    doc.vector.forEach((value, index) => requireNumber({ v: value }, "v", `vector[${index}]`));
    requireString(doc, "digest", "federated_adapter", { pattern: DIGEST });
    requireTimestamp(doc, "created_at", "federated_adapter");
    if (doc.signature_payload !== undefined) requireString(doc, "signature_payload", "federated_adapter", { minLength: 0 });
    if (doc.signature !== undefined) requireString(doc, "signature", "federated_adapter", { minLength: 0 });
    if (doc.key_id !== undefined) requireString(doc, "key_id", "federated_adapter", { minLength: 0 });
    if (doc.key_id !== "") {
      if (!HEX16.test(doc.key_id)) throw new ContractError("key_id: expected 16 hex characters");
      if (!HEX64.test(doc.signature)) throw new ContractError("signature: expected 64 hex characters");
    }
    checkAdapter(doc);
    return doc;
  }

  if (doc.schema === SCHEMA_DATAPATH_CAPABILITY) {
    checkKeys(doc, ["schema", "transport", "version", "unix_socket_default", "max_frame_bytes", "zero_copy"],
      ["schema", "transport", "version", "unix_socket_default", "max_frame_bytes", "zero_copy"],
      "datapath_capability");
    if (doc.schema !== SCHEMA_DATAPATH_CAPABILITY) throw new ContractError("datapath_capability.schema");
    requireString(doc, "transport", "datapath_capability");
    if (doc.transport !== "afxd") throw new ContractError("transport: expected afxd");
    requireString(doc, "version", "datapath_capability");
    requireBoolean(doc, "unix_socket_default", "datapath_capability");
    requireInteger(doc, "max_frame_bytes", "datapath_capability", { minimum: 1 });
    requireBoolean(doc, "zero_copy", "datapath_capability");
    return doc;
  }

  throw new ContractError(`unknown schema: ${doc.schema}`);
}

export function parseContractText(text) {
  let value;
  try {
    value = JSON.parse(text);
  } catch (error) {
    throw new ContractError(`invalid JSON: ${error.message}`);
  }
  return parseContract(value);
}