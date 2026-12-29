#!/usr/bin/env python3
"""Python SDK conformance harness.

Checks, against the repository under test:
  * bridge manifest SHA-256 hashes and version/namespaces consistency;
  * every example validates against the official JSON Schema and semantic rules;
  * every example round-trips through the typed model to canonical JSON;
  * negative mutations are rejected (missing field, extra field, bad enum,
    digest mismatch, placement overlap, unsigned+key_id, bad adapter shape,
    empty messages);
  * the shared mock Gateway passes a full client smoke test: health/version/
    models, non-stream, streaming parity, 401 auth, 503 fail-closed without
    retry, and 404 handling for optional status endpoints.

Prints one JSON object on stdout and exits non-zero on any failure.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any, Callable

PACKAGE_DIR = Path(__file__).resolve().parent
SDK_ROOT = PACKAGE_DIR.parent
REPO_ROOT = SDK_ROOT.parent.parent
if str(PACKAGE_DIR) not in sys.path:
    sys.path.insert(0, str(PACKAGE_DIR))

from mohawk_fabric.jsonutil import canonical_json  # noqa: E402
from mohawk_fabric import (  # noqa: E402
    ApiError,
    ChatMessage,
    Client,
    ContractError,
    adapter_digest,
    parse_contract,
)

SCHEMA_TO_DEF = {
    "mohawk.node_manifest": "nodeManifest",
    "mohawk.placement_plan": "placementPlan",
    "mohawk.inference_job": "inferenceJob",
    "mohawk.federated_round": "federatedRound",
    "mohawk.federated_adapter.beta": "federatedAdapter",
    "mohawk.datapath_capability": "datapathCapability",
}


def _load_json(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def check_manifest(root: Path) -> tuple[bool, list[str], int]:
    failures: list[str] = []
    manifest_path = root / "bridge/bridge_contract.manifest.json"
    version_path = root / "bridge/bridge_contract.version.json"
    schema_path = root / "bridge/bridge_contract.schema.json"
    for required in (manifest_path, version_path, schema_path):
        if not required.exists():
            return False, [f"missing {required}"], 0
    manifest = _load_json(manifest_path)
    version = _load_json(version_path)
    schema = _load_json(schema_path)
    if manifest.get("contract_version") != version.get("contract_version"):
        failures.append("manifest/version contract_version mismatch")
    if manifest.get("contract_version") != "1.0.0":
        failures.append(f"unexpected contract version {manifest.get('contract_version')!r}")
    artifacts = manifest.get("artifacts") or {}
    for rel, meta in sorted(artifacts.items()):
        path = root / rel
        if not path.exists():
            failures.append(f"missing artifact {rel}")
            continue
        if _sha256(path) != meta.get("sha256"):
            failures.append(f"hash mismatch for {rel}")
    example_files = {f"bridge/examples/{p.name}" for p in (root / "bridge/examples").glob("*.json")}
    if example_files != {rel for rel in artifacts if rel.startswith("bridge/examples/")}:
        failures.append("manifest examples do not match examples directory")
    # version namespaces must exist as schema definitions via the mapping
    for namespace in version.get("namespaces", {}).get("core", []) + \
            version.get("namespaces", {}).get("datapath", []):
        if namespace not in SCHEMA_TO_DEF:
            failures.append(f"namespace {namespace!r} has no schema definition")
    if schema.get("title") != "Mohawk Fabric Bridge Contract":
        failures.append("unexpected schema title")
    return not failures, failures, len(artifacts)


def check_examples(root: Path) -> tuple[list[str], int, int]:
    failures: list[str] = []
    try:
        import jsonschema
    except ImportError:
        return ["jsonschema is required for schema conformance (python3 -m pip install jsonschema)"], 0, 0
    schema = _load_json(root / "bridge/bridge_contract.schema.json")
    examples = sorted((root / "bridge/examples").glob("*.json"))
    passed = 0
    for path in examples:
        doc = _load_json(path)
        schema_name = doc.get("schema")
        definition = SCHEMA_TO_DEF.get(schema_name)
        if definition is None:
            failures.append(f"{path.name}: unknown schema {schema_name!r}")
            continue
        validator = jsonschema.Draft202012Validator({
            "$schema": schema.get("$schema"),
            "$defs": schema["$defs"],
            "$ref": f"#/$defs/{definition}",
        })
        errors = sorted(validator.iter_errors(doc), key=lambda e: list(e.path))
        if errors:
            failures.append(f"{path.name}: schema: " + "; ".join(
                f"{list(e.path)}: {e.message}" for e in errors[:3]))
            continue
        try:
            parsed = parse_contract(doc)
        except ContractError as exc:
            failures.append(f"{path.name}: semantics: {exc}")
            continue
        if canonical_json(parsed.to_dict()) != canonical_json(doc):
            failures.append(f"{path.name}: canonical round-trip mismatch")
            continue
        if schema_name == "mohawk.federated_adapter.beta":
            expected = adapter_digest(parsed.vector)
            if parsed.digest != expected:
                failures.append(f"{path.name}: adapter digest mismatch")
                continue
        passed += 1
    return failures, len(examples), passed


def _mutations() -> list[tuple[str, str, Callable[[dict], dict]]]:
    def drop(doc: dict, key: str) -> dict:
        out = dict(doc)
        out.pop(key, None)
        return out

    def add(doc: dict, key: str, value: Any) -> dict:
        out = dict(doc)
        out[key] = value
        return out

    def replace(doc: dict, key: str, value: Any) -> dict:
        out = dict(doc)
        out[key] = value
        return out

    def in_message(doc: dict, index: int, key: str, value: Any) -> dict:
        out = json.loads(json.dumps(doc))
        out["messages"][index][key] = value
        return out

    def in_adapter(doc: dict, key: str, value: Any) -> dict:
        out = json.loads(json.dumps(doc))
        out[key] = value
        return out

    def in_shard(doc: dict, index: int, key: str, value: Any) -> dict:
        out = json.loads(json.dumps(doc))
        out["nodes"][index][key] = value
        return out

    return [
        ("missing_required", "bridge/examples/placement_plan.example.json",
         lambda d: drop(d, "created_at")),
        ("unknown_property", "bridge/examples/node_manifest.example.json",
         lambda d: add(d, "unexpected_field", 1)),
        ("bad_enum", "bridge/examples/inference_job.example.json",
         lambda d: in_message(d, 0, "role", "planner")),
        ("bad_digest", "bridge/examples/federated_adapter.example.json",
         lambda d: in_adapter(d, "vector", [d["vector"][0] + 1.0] + list(d["vector"][1:]))),
        ("placement_overlap", "bridge/examples/placement_plan.example.json",
         lambda d: in_shard(d, 0, "layer_end", d["total_layers"])),
        ("unsigned_with_key_id", "bridge/examples/federated_adapter.example.json",
         lambda d: in_adapter(d, "key_id", "0000000000000000")),
        ("bad_adapter_shape", "bridge/examples/federated_adapter.example.json",
         lambda d: in_adapter(d, "adapter_shape", {"a": [4, 16], "b": [16, 5]})),
        ("empty_messages", "bridge/examples/inference_job.example.json",
         lambda d: replace(d, "messages", [])),
    ]


def check_negatives(root: Path) -> tuple[list[str], int, int]:
    failures: list[str] = []
    examples = {
        f"bridge/examples/{p.name}": _load_json(p)
        for p in (root / "bridge/examples").glob("*.json")
    }
    passed = 0
    for name, rel, mutate in _mutations():
        doc = mutate(json.loads(json.dumps(examples[rel])))
        try:
            parse_contract(doc)
        except ContractError:
            passed += 1
        except Exception as exc:  # noqa: BLE001 - wrong exception type is a failure
            failures.append(f"negative {name}: raised {type(exc).__name__} instead of ContractError: {exc}")
        else:
            failures.append(f"negative {name}: invalid document was accepted")
    return failures, len(_mutations()), passed


class Mock:
    def __init__(self, root: Path, *args: str) -> None:
        self.proc = subprocess.Popen(
            [sys.executable, str(root / "sdk/mockgateway/mock_gateway.py"), "--port", "0", *args],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
        )
        line = self.proc.stdout.readline()
        if not line:
            err = self.proc.stderr.read() if self.proc.stderr else ""
            raise RuntimeError(f"mock failed to start: {err}")
        self.url = json.loads(line)["url"]

    def stop(self) -> None:
        if self.proc.poll() is None:
            self.proc.terminate()
            try:
                self.proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                self.proc.kill()

    def stats(self) -> dict:
        client = Client(self.url)
        return client._json("GET", "/__mock/stats")  # test hook, unauthenticated


def check_integration(root: Path) -> tuple[list[str], int, int]:
    failures: list[str] = []
    checks = 0
    mocks: list[Mock] = []

    def run(fn: Callable[[], None]) -> None:
        nonlocal checks
        checks += 1
        try:
            fn()
        except Exception as exc:  # noqa: BLE001
            failures.append(f"integration: {exc}")

    try:
        auth_mock = Mock(root, "--api-key", "test-key")
        mocks.append(auth_mock)
        plain_mock = Mock(root, "--omit-status")
        mocks.append(plain_mock)
        fail_mock = Mock(root, "--api-key", "test-key", "--fail-first-chats", "1")
        mocks.append(fail_mock)
        base = auth_mock.url

        def t_health() -> None:
            doc = Client(base).health()
            assert doc.get("status") == "ok", doc
            assert doc.get("contract_version") == "1.0.0", doc

        def t_version() -> None:
            doc = Client(base).version()
            assert doc["contract_version"] == "1.0.0", doc
            assert doc["name"] == "Mohawk Fabric", doc

        def t_models() -> None:
            ids = Client(base, api_key="test-key").model_ids()
            assert "mock-model" in ids, ids

        def t_chat() -> None:
            client = Client(base, api_key="test-key")
            reply = client.chat_completion([ChatMessage("user", "conformance")], max_tokens=64)
            assert reply.text.startswith("Mock reply:"), reply.text[:80]
            assert reply.usage.total_tokens == (reply.usage.prompt_tokens + reply.usage.completion_tokens)
            assert reply.choices[0].finish_reason == "stop"

        def t_stream_parity() -> None:
            client = Client(base, api_key="test-key")
            messages = [ChatMessage("user", "stream parity")]
            full = client.chat_completion(messages, max_tokens=64)
            streamed = client.chat_stream_text(messages, max_tokens=64)
            assert streamed == full.text, (streamed[:80], full.text[:80])

        def t_auth() -> None:
            try:
                Client(base).chat_completion([ChatMessage("user", "nope")])
            except ApiError as exc:
                assert exc.status == 401, exc.status
                assert exc.code == "invalid_api_key", exc.code
            else:
                raise AssertionError("missing API key was accepted")

        def t_503_no_retry() -> None:
            client = Client(fail_mock.url, api_key="test-key")
            try:
                client.chat_completion([ChatMessage("user", "fail")], max_tokens=8)
            except ApiError as exc:
                assert exc.status == 503, exc.status
            else:
                raise AssertionError("expected 503")
            stats = fail_mock.stats()
            assert stats["chat_attempts"] == 1, stats  # no silent retry
            reply = client.chat_completion([ChatMessage("user", "retry later")], max_tokens=8)
            assert reply.text.startswith("Mock reply:"), reply.text[:80]

        def t_optional_status() -> None:
            client = Client(plain_mock.url)
            assert client.nodes() is None
            assert client.federation_status() is None
            assert client.plugin_status() is None

        def t_status_present() -> None:
            client = Client(base, api_key="test-key")
            assert client.nodes() is not None
            assert client.federation_status() is not None
            assert client.plugin_status() is not None

        for name, fn in [
            ("health", t_health), ("version", t_version), ("models", t_models),
            ("chat", t_chat), ("stream_parity", t_stream_parity), ("auth_401", t_auth),
            ("503_no_retry", t_503_no_retry), ("optional_status_404", t_optional_status),
            ("status_present", t_status_present),
        ]:
            run(fn)
    finally:
        for mock in mocks:
            mock.stop()
    return failures, checks, checks - len(failures)


def check_integration_live(base_url: str, api_key: str, model: str) -> tuple[list[str], int, int]:
    """Core integration checks against a live Gateway (mock or real)."""
    failures: list[str] = []
    checks = 0

    def run(fn: Callable[[], None]) -> None:
        nonlocal checks
        checks += 1
        try:
            fn()
        except Exception as exc:  # noqa: BLE001
            failures.append(f"live integration: {exc}")

    anonymous = Client(base_url)
    keyed = Client(base_url, api_key=api_key)

    def _gateway_version_ok(doc: dict) -> bool:
        """The mock exposes contract_version; the real Gateway exposes version.

        Live checks may hit the Gateway, whose /health and /version expose the
        release version rather than the contract version; accept either.
        """
        return doc.get("contract_version") == "1.0.0" or bool(doc.get("version"))

    def t_health() -> None:
        doc = anonymous.health()
        assert doc.get("status") == "ok", doc
        assert _gateway_version_ok(doc), doc

    def t_version() -> None:
        doc = anonymous.version()
        assert "Mohawk Fabric" in str(doc.get("name", "")), doc
        assert _gateway_version_ok(doc), doc

    def t_models() -> None:
        ids = keyed.model_ids()
        assert model in ids, ids

    def t_chat() -> None:
        reply = keyed.chat_completion(
            [ChatMessage("user", "conformance")], model=model, max_tokens=64
        )
        assert reply.text.strip(), reply.text[:80]
        assert reply.usage.total_tokens == (
            reply.usage.prompt_tokens + reply.usage.completion_tokens
        )
        assert reply.choices[0].finish_reason == "stop"

    def t_stream_parity() -> None:
        messages = [ChatMessage("user", "stream parity")]
        full = keyed.chat_completion(messages, model=model, max_tokens=64)
        streamed = keyed.chat_stream_text(messages, model=model, max_tokens=64)
        assert streamed == full.text, (streamed[:80], full.text[:80])

    def t_auth() -> None:
        try:
            anonymous.chat_completion([ChatMessage("user", "nope")], max_tokens=8)
        except ApiError as exc:
            assert exc.status == 401, exc.status
        else:
            raise AssertionError("missing API key was accepted")

    for name, fn in [
        ("health", t_health),
        ("version", t_version),
        ("models", t_models),
        ("chat", t_chat),
        ("stream_parity", t_stream_parity),
        ("auth_401", t_auth),
    ]:
        run(fn)
    return failures, checks, checks - len(failures)


def main() -> int:
    parser = argparse.ArgumentParser(description="Mohawk Fabric Python SDK conformance")
    parser.add_argument("--repo-root", default=str(REPO_ROOT))
    parser.add_argument("--gateway-url", default="")
    parser.add_argument("--api-key", default="test-key")
    parser.add_argument("--model", default="mock-model")
    args = parser.parse_args()
    root = Path(args.repo_root).resolve()

    failures: list[str] = []
    manifest_ok, manifest_failures, artifact_count = check_manifest(root)
    failures.extend(manifest_failures)
    example_failures, example_total, example_passed = check_examples(root)
    failures.extend(example_failures)
    negative_failures, negative_total, negative_passed = check_negatives(root)
    failures.extend(negative_failures)
    if args.gateway_url:
        integration_failures, check_total, check_passed = check_integration_live(
            args.gateway_url, args.api_key, args.model
        )
    else:
        integration_failures, check_total, check_passed = check_integration(root)
    failures.extend(integration_failures)

    result = {
        "sdk": "python",
        "contract_version": "1.0.0",
        "live": bool(args.gateway_url),
        "manifest_artifacts": artifact_count,
        "manifest_pass": manifest_ok and not manifest_failures,
        "examples": example_total,
        "examples_pass": example_passed,
        "negatives": negative_total,
        "negatives_pass": negative_passed,
        "integration_checks": check_total,
        "integration_passed": check_passed,
        "failures": failures,
    }
    print(json.dumps(result, sort_keys=True))
    return 0 if not failures else 1


if __name__ == "__main__":
    raise SystemExit(main())
