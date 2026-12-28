#!/usr/bin/env python3
"""Validate the bridge contract: hashes, schema, and example semantics."""

import hashlib
import json
import pathlib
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
    "mohawk.datapath_capability": "datapathCapability",
}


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
        elif schema_name == "mohawk.inference_job":
            if doc["max_tokens"] <= 0:
                fail(f"{path.name}: max_tokens must be positive")

    print(f"contract ok: {len(examples)} examples, {len(manifest['artifacts'])} artifacts")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())