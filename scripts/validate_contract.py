#!/usr/bin/env python3
"""Validate the bridge contract: hashes, schema, and example semantics."""

import base64
import hashlib
import json
import pathlib
import re
import struct
import sys

try:
    import jsonschema
except ImportError:
    print("jsonschema is required: python3 -m pip install jsonschema", file=sys.stderr)
    raise SystemExit(2)


ROOT = pathlib.Path(__file__).resolve().parents[1]
BRIDGE = ROOT / "bridge"

SCHEMA_TO_DEF = {
    "mohawk.node_manifest": "nodeManifest",
    "mohawk.placement_plan": "placementPlan",
    "mohawk.inference_job": "inferenceJob",
    "mohawk.federated_round": "federatedRound",
    "mohawk.federated_adapter.beta": "federatedAdapter",
    "mohawk.datapath_capability": "datapathCapability",
}


def sha256_le_floats(values: list[float]) -> str:
    """Digest rule from the real contract: SHA-256 over little-endian float64 bytes."""
    return "sha256:" + hashlib.sha256(struct.pack(f"<{len(values)}d", *values)).hexdigest()


def _canonical_object(pairs):
    """json object_pairs_hook: reject duplicate keys and require sorted keys."""
    keys = [key for key, _ in pairs]
    if len(keys) != len(set(keys)):
        raise ValueError("duplicate key")
    if keys != sorted(keys):
        raise ValueError("keys not sorted")
    return dict(pairs)


def _has_external_whitespace(text: str) -> bool:
    """True if JSON whitespace appears outside a string literal (not compact)."""
    in_string = False
    escaped = False
    for char in text:
        if in_string:
            if escaped:
                escaped = False
            elif char == "\\":
                escaped = True
            elif char == '"':
                in_string = False
        elif char == '"':
            in_string = True
        elif char in " \t\n\r":
            return True
    return False


def check_adapter(doc: dict, name: str) -> None:
    """Semantic checks for mohawk.federated_adapter.beta artifacts."""
    missing = [
        key
        for key in ("vector", "dimension", "adapter_shape", "adapter_a", "selected", "digest")
        if key not in doc
    ]
    if missing:
        fail(f"{name}: missing required artifact fields: {', '.join(missing)}")
    vector = doc["vector"]
    if doc["digest"] != sha256_le_floats(vector):
        fail(f"{name}: digest is not sha256 LE float64 of vector")
    if doc["dimension"] != len(vector):
        fail(f"{name}: dimension does not match vector length")

    shape = doc["adapter_shape"]
    if len(doc["adapter_a"]) != shape["a"][0] or any(
        len(row) != shape["a"][1] for row in doc["adapter_a"]
    ):
        fail(f"{name}: adapter_a does not match adapter_shape.a")
    if shape["b"][0] * shape["b"][1] != len(vector):
        fail(f"{name}: adapter_shape.b does not match vector length")

    selected = doc["selected"]
    if len(set(selected)) != len(selected):
        fail(f"{name}: selected contains duplicate indices")

    key_id = doc.get("key_id", "")
    signature = doc.get("signature", "")
    payload = doc.get("signature_payload", "")
    if key_id == "":
        if signature or payload:
            fail(f"{name}: unsigned artifact must not carry signature/signature_payload without key_id")
        return
    if not re.fullmatch(r"[0-9a-fA-F]{16}", key_id):
        fail(f"{name}: key_id must be 16 hex chars when set")
    if not re.fullmatch(r"[0-9a-fA-F]{64}", signature):
        fail(f"{name}: signature must be 64 hex chars when set")
    if not payload:
        fail(f"{name}: signed artifact must carry signature_payload")
    try:
        padded = payload.rstrip("=")
        raw = base64.b64decode(
            padded + "=" * (-len(padded) % 4), altchars=b"-_", validate=True
        )
        text = raw.decode("utf-8")
    except Exception as exc:  # noqa: BLE001 - report any payload decoding failure
        fail(f"{name}: signature_payload is not valid base64url UTF-8: {exc}")
    if _has_external_whitespace(text):
        fail(f"{name}: signature_payload is not compact JSON")
    try:
        canonical = json.loads(text, object_pairs_hook=_canonical_object)
    except Exception as exc:
        fail(f"{name}: signature_payload is not canonical sorted/compact UTF-8 JSON: {exc}")
    expected = {
        key: value
        for key, value in doc.items()
        if key not in {"signature", "key_id", "signature_payload"}
    }
    if canonical != expected:
        fail(f"{name}: signature_payload does not match the artifact minus signature fields")


def sha256(path: pathlib.Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def fail(message: str) -> None:
    print(f"contract error: {message}", file=sys.stderr)
    raise SystemExit(1)


def main() -> int:
    manifest = json.loads((BRIDGE / "bridge_contract.manifest.json").read_text())
    schema = json.loads((BRIDGE / "bridge_contract.schema.json").read_text())
    version = json.loads((BRIDGE / "bridge_contract.version.json").read_text())

    if manifest.get("contract_version") != version["contract_version"]:
        fail("manifest/version contract_version mismatch")

    for rel, meta in manifest["artifacts"].items():
        path = ROOT / rel
        if not path.exists():
            fail(f"missing artifact {rel}")
        if sha256(path) != meta["sha256"]:
            fail(f"hash mismatch for {rel}")

    examples = sorted((BRIDGE / "examples").glob("*.json"))
    if not examples:
        fail("no examples found")

    example_names = {f"bridge/examples/{p.name}" for p in examples}
    manifest_examples = {
        rel for rel in manifest["artifacts"] if rel.startswith("bridge/examples/")
    }
    if example_names != manifest_examples:
        fail("manifest examples do not match examples directory")

    for path in examples:
        doc = json.loads(path.read_text())
        schema_name = doc.get("schema")
        if schema_name not in SCHEMA_TO_DEF:
            fail(f"{path.name}: unknown schema {schema_name!r}")

        validator = jsonschema.Draft202012Validator(
            {
                "$schema": schema.get("$schema"),
                "$defs": schema["$defs"],
                "$ref": f"#/$defs/{SCHEMA_TO_DEF[schema_name]}",
            }
        )
        errors = sorted(validator.iter_errors(doc), key=lambda e: list(e.path))
        if errors:
            detail = "; ".join(f"{list(e.path)}: {e.message}" for e in errors[:3])
            fail(f"{path.name}: {detail}")

        if schema_name == "mohawk.placement_plan":
            covered = [False] * doc["total_layers"]
            for shard in doc["nodes"]:
                start, end = shard["layer_start"], shard["layer_end"]
                if start >= end or end > doc["total_layers"]:
                    fail(f"{path.name}: invalid shard range {start}-{end}")
                for layer in range(start, end):
                    if covered[layer]:
                        fail(f"{path.name}: layer {layer} covered more than once")
                    covered[layer] = True
            if not all(covered):
                fail(f"{path.name}: coverage gap")
        elif schema_name == "mohawk.federated_round":
            if not doc["participants"]:
                fail(f"{path.name}: no participants")
        elif schema_name == "mohawk.federated_adapter.beta":
            check_adapter(doc, path.name)
        elif schema_name == "mohawk.inference_job":
            if doc["max_tokens"] <= 0:
                fail(f"{path.name}: max_tokens must be positive")

    print(f"contract ok: {len(examples)} examples, {len(manifest['artifacts'])} artifacts")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())