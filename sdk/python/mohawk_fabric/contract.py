"""Typed models and parsers for bridge contract v1.0.0.

Parsers enforce required fields, enums, constants, bounds, additionalProperties
false, and the contract's semantic rules (placement coverage, adapter digest,
signature binding). They are intentionally dependency-free.

Full JSON Schema validation of examples is performed by the conformance harness
with the official schema; this module applies the same rules plus semantics.
"""

from __future__ import annotations

import base64
import binascii
import datetime as _dt
import hashlib
import json
import re
import struct
from dataclasses import dataclass
from typing import Any, Iterable, Mapping, Sequence

from .errors import ContractError
from .jsonutil import canonical_json

CONTRACT_VERSION = "1.0.0"

_HEX16 = re.compile(r"^[0-9a-fA-F]{16}$")
_HEX64 = re.compile(r"^[0-9a-fA-F]{64}$")
_SHA256 = re.compile(r"^sha256:[0-9a-f]{64}$")
_B64URL = re.compile(r"^(?:[A-Za-z0-9_-]*={0,2})?$")


# ---------------------------------------------------------------------------
# primitive helpers
# ---------------------------------------------------------------------------

def _mapping(doc: Any, name: str) -> Mapping[str, Any]:
    if not isinstance(doc, Mapping):
        raise ContractError(f"{name}: expected a JSON object")
    return doc


def _keys(doc: Mapping[str, Any], allowed: Iterable[str], required: Iterable[str],
          name: str) -> None:
    extra = sorted(set(doc) - set(allowed))
    if extra:
        raise ContractError(f"{name}: unexpected field(s): {', '.join(extra)}")
    missing = [key for key in required if key not in doc]
    if missing:
        raise ContractError(f"{name}: missing required field(s): {', '.join(missing)}")


def _text(doc: Mapping[str, Any], key: str, name: str, *, min_length: int = 1,
          pattern: re.Pattern | None = None) -> str:
    value = doc[key]
    if not isinstance(value, str):
        raise ContractError(f"{name}.{key}: expected string")
    if len(value) < min_length:
        raise ContractError(f"{name}.{key}: must be at least {min_length} character(s)")
    if pattern is not None and not pattern.fullmatch(value):
        raise ContractError(f"{name}.{key}: does not match required pattern")
    return value


def _integer(doc: Mapping[str, Any], key: str, name: str, *,
            minimum: int | None = None, maximum: int | None = None) -> int:
    value = doc[key]
    # bool is a subclass of int in Python; the contract says integer.
    if isinstance(value, bool) or not isinstance(value, int):
        raise ContractError(f"{name}.{key}: expected integer")
    if minimum is not None and value < minimum:
        raise ContractError(f"{name}.{key}: must be >= {minimum}")
    if maximum is not None and value > maximum:
        raise ContractError(f"{name}.{key}: must be <= {maximum}")
    return value


def _number(doc: Mapping[str, Any], key: str, name: str) -> float:
    value = doc[key]
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ContractError(f"{name}.{key}: expected number")
    return float(value)


def _boolean(doc: Mapping[str, Any], key: str, name: str) -> bool:
    value = doc[key]
    if not isinstance(value, bool):
        raise ContractError(f"{name}.{key}: expected boolean")
    return value


def _timestamp(doc: Mapping[str, Any], key: str, name: str) -> _dt.datetime:
    value = doc[key]
    if not isinstance(value, str):
        raise ContractError(f"{name}.{key}: expected string (date-time)")
    try:
        parsed = _dt.datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError as exc:
        raise ContractError(f"{name}.{key}: invalid date-time: {exc}") from exc
    if parsed.tzinfo is None:
        raise ContractError(f"{name}.{key}: date-time must include a timezone")
    return parsed


def _timestamp_text(value: _dt.datetime) -> str:
    text = value.isoformat()
    if text.endswith("+00:00"):
        text = text[:-6] + "Z"
    return text


# ---------------------------------------------------------------------------
# models
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class Accelerator:
    kind: str
    vram_bytes: int = 0
    compute: str | None = None

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {"kind": self.kind}
        if self.vram_bytes:
            out["vram_bytes"] = self.vram_bytes
        if self.compute is not None:
            out["compute"] = self.compute
        return out

    @classmethod
    def from_dict(cls, doc: Mapping[str, Any]) -> "Accelerator":
        _keys(doc, ["kind", "vram_bytes", "compute"], ["kind"], "accelerator")
        if doc["kind"] not in {"cpu", "cuda", "rocm", "vulkan", "metal", "npu"}:
            raise ContractError(f"accelerator.kind: unsupported value {doc['kind']!r}")
        vram = _integer(doc, "vram_bytes", "accelerator", minimum=0) if "vram_bytes" in doc else 0
        compute = _text(doc, "compute", "accelerator", min_length=0) if "compute" in doc else None
        return cls(kind=doc["kind"], vram_bytes=vram, compute=compute)


@dataclass(frozen=True)
class Capabilities:
    os: str
    arch: str
    cpu_cores: int
    ram_bytes: int
    max_model_bytes: int
    max_layers: int
    accelerators: tuple[Accelerator, ...] = ()
    transports: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "os": self.os,
            "arch": self.arch,
            "cpu_cores": self.cpu_cores,
            "ram_bytes": self.ram_bytes,
            "max_model_bytes": self.max_model_bytes,
            "max_layers": self.max_layers,
        }
        if self.accelerators:
            out["accelerators"] = [item.to_dict() for item in self.accelerators]
        if self.transports:
            out["transports"] = list(self.transports)
        return out

    @classmethod
    def from_dict(cls, doc: Mapping[str, Any]) -> "Capabilities":
        _keys(doc, ["os", "arch", "cpu_cores", "ram_bytes", "accelerators",
                    "transports", "max_model_bytes", "max_layers"],
              ["os", "arch", "cpu_cores", "ram_bytes", "max_model_bytes", "max_layers"],
              "capabilities")
        accelerators = ()
        if "accelerators" in doc:
            if not isinstance(doc["accelerators"], list):
                raise ContractError("capabilities.accelerators: expected array")
            accelerators = tuple(Accelerator.from_dict(item) for item in doc["accelerators"])
        transports = ()
        if "transports" in doc:
            if not isinstance(doc["transports"], list):
                raise ContractError("capabilities.transports: expected array")
            transports = tuple(_text({"v": item}, "v", "capabilities.transports[]")
                               for item in doc["transports"])
            for item in transports:
                if item not in {"ggml-rpc", "afxd"}:
                    raise ContractError(f"capabilities.transports: unsupported transport {item!r}")
        return cls(
            os=_text(doc, "os", "capabilities"),
            arch=_text(doc, "arch", "capabilities"),
            cpu_cores=_integer(doc, "cpu_cores", "capabilities", minimum=1),
            ram_bytes=_integer(doc, "ram_bytes", "capabilities", minimum=1),
            max_model_bytes=_integer(doc, "max_model_bytes", "capabilities", minimum=0),
            max_layers=_integer(doc, "max_layers", "capabilities", minimum=1),
            accelerators=accelerators,
            transports=transports,
        )


@dataclass(frozen=True)
class NodeManifest:
    schema: str
    node_id: str
    created_at: _dt.datetime
    capabilities: Capabilities
    created_at_raw: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema": self.schema,
            "node_id": self.node_id,
            "created_at": self.created_at_raw or _timestamp_text(self.created_at),
            "capabilities": self.capabilities.to_dict(),
        }

    @classmethod
    def from_dict(cls, doc: Mapping[str, Any]) -> "NodeManifest":
        _keys(doc, ["schema", "node_id", "created_at", "capabilities"],
              ["schema", "node_id", "created_at", "capabilities"], "node_manifest")
        if doc["schema"] != "mohawk.node_manifest":
            raise ContractError("node_manifest.schema: must be mohawk.node_manifest")
        return cls(
            schema=doc["schema"],
            node_id=_text(doc, "node_id", "node_manifest"),
            created_at=_timestamp(doc, "created_at", "node_manifest"),
            created_at_raw=doc["created_at"],
            capabilities=Capabilities.from_dict(doc["capabilities"]),
        )


@dataclass(frozen=True)
class NodeShard:
    node_id: str
    layer_start: int
    layer_end: int
    weight_bytes: int
    transport: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "node_id": self.node_id,
            "layer_start": self.layer_start,
            "layer_end": self.layer_end,
            "weight_bytes": self.weight_bytes,
            "transport": self.transport,
        }

    @classmethod
    def from_dict(cls, doc: Mapping[str, Any]) -> "NodeShard":
        _keys(doc, ["node_id", "layer_start", "layer_end", "weight_bytes", "transport"],
              ["node_id", "layer_start", "layer_end", "weight_bytes", "transport"], "node_shard")
        if doc["transport"] not in {"ggml-rpc", "afxd"}:
            raise ContractError(f"node_shard.transport: unsupported value {doc['transport']!r}")
        return cls(
            node_id=_text(doc, "node_id", "node_shard"),
            layer_start=_integer(doc, "layer_start", "node_shard", minimum=0),
            layer_end=_integer(doc, "layer_end", "node_shard", minimum=1),
            weight_bytes=_integer(doc, "weight_bytes", "node_shard", minimum=0),
            transport=doc["transport"],
        )


@dataclass(frozen=True)
class PlacementPlan:
    schema: str
    plan_id: str
    created_at: _dt.datetime
    model_digest: str
    total_layers: int
    nodes: tuple[NodeShard, ...]
    created_at_raw: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema": self.schema,
            "plan_id": self.plan_id,
            "created_at": self.created_at_raw or _timestamp_text(self.created_at),
            "model_digest": self.model_digest,
            "total_layers": self.total_layers,
            "nodes": [shard.to_dict() for shard in self.nodes],
        }

    @classmethod
    def from_dict(cls, doc: Mapping[str, Any]) -> "PlacementPlan":
        _keys(doc, ["schema", "plan_id", "created_at", "model_digest", "total_layers", "nodes"],
              ["schema", "plan_id", "created_at", "model_digest", "total_layers", "nodes"],
              "placement_plan")
        if doc["schema"] != "mohawk.placement_plan":
            raise ContractError("placement_plan.schema: must be mohawk.placement_plan")
        total = _integer(doc, "total_layers", "placement_plan", minimum=1)
        if not isinstance(doc["nodes"], list) or not doc["nodes"]:
            raise ContractError("placement_plan.nodes: must be a non-empty array")
        shards = tuple(NodeShard.from_dict(item) for item in doc["nodes"])
        plan = cls(
            schema=doc["schema"],
            plan_id=_text(doc, "plan_id", "placement_plan"),
            created_at=_timestamp(doc, "created_at", "placement_plan"),
            created_at_raw=doc["created_at"],
            model_digest=_text(doc, "model_digest", "placement_plan"),
            total_layers=total,
            nodes=shards,
        )
        _check_placement(plan)
        return plan


def _check_placement(plan: PlacementPlan) -> None:
    """Every layer is covered exactly once (contract semantics, see validator)."""
    covered = [False] * plan.total_layers
    for shard in plan.nodes:
        if shard.layer_start >= shard.layer_end:
            raise ContractError(
                f"placement_plan: shard {shard.node_id} has empty range "
                f"{shard.layer_start}-{shard.layer_end}")
        if shard.layer_end > plan.total_layers:
            raise ContractError(
                f"placement_plan: shard {shard.node_id} ends past total_layers")
        for layer in range(shard.layer_start, shard.layer_end):
            if covered[layer]:
                raise ContractError(
                    f"placement_plan: layer {layer} is covered more than once")
            covered[layer] = True
    if not all(covered):
        missing = next(i for i, seen in enumerate(covered) if not seen)
        raise ContractError(f"placement_plan: coverage gap at layer {missing}")


@dataclass(frozen=True)
class Message:
    role: str
    content: str

    def to_dict(self) -> dict[str, Any]:
        return {"role": self.role, "content": self.content}

    @classmethod
    def from_dict(cls, doc: Mapping[str, Any]) -> "Message":
        _keys(doc, ["role", "content"], ["role", "content"], "message")
        if doc["role"] not in {"system", "user", "assistant", "tool"}:
            raise ContractError(f"message.role: unsupported value {doc['role']!r}")
        if not isinstance(doc["content"], str):
            raise ContractError("message.content: expected string")
        return cls(role=doc["role"], content=doc["content"])


@dataclass(frozen=True)
class InferenceJob:
    schema: str
    job_id: str
    plan_id: str
    model_digest: str
    created_at: _dt.datetime
    messages: tuple[Message, ...]
    max_tokens: int
    stream: bool
    timeout_ms: int
    priority: int
    created_at_raw: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema": self.schema,
            "job_id": self.job_id,
            "plan_id": self.plan_id,
            "model_digest": self.model_digest,
            "created_at": self.created_at_raw or _timestamp_text(self.created_at),
            "messages": [message.to_dict() for message in self.messages],
            "max_tokens": self.max_tokens,
            "stream": self.stream,
            "timeout_ms": self.timeout_ms,
            "priority": self.priority,
        }

    @classmethod
    def from_dict(cls, doc: Mapping[str, Any]) -> "InferenceJob":
        _keys(doc, ["schema", "job_id", "plan_id", "model_digest", "created_at",
                    "messages", "max_tokens", "stream", "timeout_ms", "priority"],
              ["schema", "job_id", "plan_id", "model_digest", "created_at", "messages",
               "max_tokens", "stream", "timeout_ms", "priority"], "inference_job")
        if doc["schema"] != "mohawk.inference_job":
            raise ContractError("inference_job.schema: must be mohawk.inference_job")
        if not isinstance(doc["messages"], list) or not doc["messages"]:
            raise ContractError("inference_job.messages: must be a non-empty array")
        return cls(
            schema=doc["schema"],
            job_id=_text(doc, "job_id", "inference_job"),
            plan_id=_text(doc, "plan_id", "inference_job"),
            model_digest=_text(doc, "model_digest", "inference_job"),
            created_at=_timestamp(doc, "created_at", "inference_job"),
            created_at_raw=doc["created_at"],
            messages=tuple(Message.from_dict(item) for item in doc["messages"]),
            max_tokens=_integer(doc, "max_tokens", "inference_job", minimum=1),
            stream=_boolean(doc, "stream", "inference_job"),
            timeout_ms=_integer(doc, "timeout_ms", "inference_job", minimum=1),
            priority=_integer(doc, "priority", "inference_job"),
        )


@dataclass(frozen=True)
class Participant:
    client_id: str
    update_digest: str | None = None
    bytes: int | None = None

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {"client_id": self.client_id}
        if self.update_digest is not None:
            out["update_digest"] = self.update_digest
        if self.bytes is not None:
            out["bytes"] = self.bytes
        return out

    @classmethod
    def from_dict(cls, doc: Mapping[str, Any]) -> "Participant":
        _keys(doc, ["client_id", "update_digest", "bytes"], ["client_id"], "participant")
        update_digest = _text(doc, "update_digest", "participant", min_length=0) if "update_digest" in doc else None
        bytes_ = _integer(doc, "bytes", "participant", minimum=0) if "bytes" in doc else None
        return cls(client_id=_text(doc, "client_id", "participant"),
                   update_digest=update_digest, bytes=bytes_)


@dataclass(frozen=True)
class FederatedRound:
    schema: str
    round_id: str
    created_at: _dt.datetime
    strategy: str
    status: str
    participants: tuple[Participant, ...]
    created_at_raw: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema": self.schema,
            "round_id": self.round_id,
            "created_at": self.created_at_raw or _timestamp_text(self.created_at),
            "strategy": self.strategy,
            "status": self.status,
            "participants": [item.to_dict() for item in self.participants],
        }

    @classmethod
    def from_dict(cls, doc: Mapping[str, Any]) -> "FederatedRound":
        _keys(doc, ["schema", "round_id", "created_at", "strategy", "status", "participants"],
              ["schema", "round_id", "created_at", "strategy", "status", "participants"],
              "federated_round")
        if doc["schema"] != "mohawk.federated_round":
            raise ContractError("federated_round.schema: must be mohawk.federated_round")
        if doc["strategy"] not in {"fedavg", "median", "trimmed_mean", "multikrum"}:
            raise ContractError(f"federated_round.strategy: unsupported value {doc['strategy']!r}")
        if doc["status"] not in {"planned", "running", "aggregated", "verified", "published", "failed"}:
            raise ContractError(f"federated_round.status: unsupported value {doc['status']!r}")
        if not isinstance(doc["participants"], list) or not doc["participants"]:
            raise ContractError("federated_round.participants: must be a non-empty array")
        return cls(
            schema=doc["schema"],
            round_id=_text(doc, "round_id", "federated_round"),
            created_at=_timestamp(doc, "created_at", "federated_round"),
            created_at_raw=doc["created_at"],
            strategy=doc["strategy"],
            status=doc["status"],
            participants=tuple(Participant.from_dict(item) for item in doc["participants"]),
        )


@dataclass(frozen=True)
class FederatedAdapter:
    schema: str
    round_id: str
    strategy: str
    base_model: str
    dimension: int
    adapter_shape: dict[str, list[int]]
    adapter_a: tuple[tuple[float, ...], ...]
    selected: tuple[int, ...]
    vector: tuple[float, ...]
    digest: str
    created_at: _dt.datetime
    created_at_raw: str = ""
    signature_payload: str = ""
    signature: str = ""
    key_id: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema": self.schema,
            "round_id": self.round_id,
            "strategy": self.strategy,
            "base_model": self.base_model,
            "dimension": self.dimension,
            "adapter_shape": self.adapter_shape,
            "adapter_a": [list(row) for row in self.adapter_a],
            "selected": list(self.selected),
            "vector": list(self.vector),
            "digest": self.digest,
            "created_at": self.created_at_raw or _timestamp_text(self.created_at),
            "signature_payload": self.signature_payload,
            "signature": self.signature,
            "key_id": self.key_id,
        }

    @classmethod
    def from_dict(cls, doc: Mapping[str, Any]) -> "FederatedAdapter":
        _keys(doc, ["schema", "round_id", "strategy", "base_model", "dimension",
                    "adapter_shape", "adapter_a", "selected", "vector", "digest",
                    "created_at", "signature_payload", "signature", "key_id"],
              ["schema", "round_id", "strategy", "base_model", "dimension",
               "adapter_shape", "adapter_a", "selected", "vector", "digest",
               "created_at"], "federated_adapter")
        if doc["schema"] != "mohawk.federated_adapter.beta":
            raise ContractError("federated_adapter.schema: must be mohawk.federated_adapter.beta")
        if doc["strategy"] not in {"fedavg", "median", "trimmed_mean", "multikrum"}:
            raise ContractError(f"federated_adapter.strategy: unsupported value {doc['strategy']!r}")
        if doc["dimension"] != 64:
            raise ContractError("federated_adapter.dimension: must be 64")
        shape = doc["adapter_shape"]
        if not isinstance(shape, dict):
            raise ContractError("federated_adapter.adapter_shape: expected object")
        _keys(shape, ["a", "b"], ["a", "b"], "federated_adapter.adapter_shape")
        if shape["a"] != [4, 16] or shape["b"] != [16, 4]:
            raise ContractError("federated_adapter.adapter_shape: expected a=[4,16], b=[16,4]")
        if not isinstance(doc["adapter_a"], list) or len(doc["adapter_a"]) != 4:
            raise ContractError("federated_adapter.adapter_a: expected 4 rows")
        rows: list[tuple[float, ...]] = []
        for index, row in enumerate(doc["adapter_a"]):
            if not isinstance(row, list) or len(row) != 16:
                raise ContractError(f"federated_adapter.adapter_a[{index}]: expected 16 values")
            rows.append(tuple(_number({"v": item}, "v", f"adapter_a[{index}][]") for item in row))
        selected: list[int] = []
        for index, item in enumerate(doc["selected"]):
            if isinstance(item, bool) or not isinstance(item, int) or item < 0:
                raise ContractError(f"federated_adapter.selected[{index}]: expected non-negative integer")
            selected.append(item)
        if len(set(selected)) != len(selected):
            raise ContractError("federated_adapter.selected: contains duplicate indices")
        if not isinstance(doc["vector"], list) or len(doc["vector"]) != 64:
            raise ContractError("federated_adapter.vector: expected 64 values")
        vector = tuple(_number({"v": item}, "v", f"vector[{index}]")
                       for index, item in enumerate(doc["vector"]))
        digest = _text(doc, "digest", "federated_adapter", pattern=_SHA256)
        key_id = _text(doc, "key_id", "federated_adapter", min_length=0,
                       pattern=re.compile(r"^(?:[0-9a-fA-F]{16})?$")) if "key_id" in doc else ""
        signature = _text(doc, "signature", "federated_adapter", min_length=0,
                         pattern=re.compile(r"^(?:[0-9a-fA-F]{64})?$")) if "signature" in doc else ""
        payload = _text(doc, "signature_payload", "federated_adapter", min_length=0,
                       pattern=_B64URL) if "signature_payload" in doc else ""
        adapter = cls(
            schema=doc["schema"],
            round_id=_text(doc, "round_id", "federated_adapter"),
            strategy=doc["strategy"],
            base_model=_text(doc, "base_model", "federated_adapter"),
            dimension=doc["dimension"],
            adapter_shape={"a": [4, 16], "b": [16, 4]},
            adapter_a=tuple(rows),
            selected=tuple(selected),
            vector=vector,
            digest=digest,
            created_at=_timestamp(doc, "created_at", "federated_adapter"),
            created_at_raw=doc["created_at"],
            signature_payload=payload,
            signature=signature,
            key_id=key_id,
        )
        _check_adapter(adapter)
        return adapter


def _b64url_decode(text: str) -> bytes:
    padded = text.rstrip("=")
    try:
        return base64.b64decode(padded + "=" * (-len(padded) % 4), altchars=b"-_", validate=True)
    except (binascii.Error, ValueError) as exc:
        raise ContractError(f"signature_payload: invalid base64url: {exc}") from exc


def _check_adapter(adapter: FederatedAdapter) -> None:
    expected = adapter_digest(list(adapter.vector))
    if adapter.digest != expected:
        raise ContractError(
            f"federated_adapter.digest: expected {expected} for the supplied vector")
    if len(adapter.adapter_a) != 4 or any(len(row) != 16 for row in adapter.adapter_a):
        raise ContractError("federated_adapter.adapter_a: expected 4x16")
    if adapter.adapter_shape["b"][0] * adapter.adapter_shape["b"][1] != len(adapter.vector):
        raise ContractError("federated_adapter.adapter_shape.b does not match vector length")
    if adapter.key_id == "":
        if adapter.signature or adapter.signature_payload:
            raise ContractError(
                "federated_adapter: unsigned artifact must not carry signature fields without key_id")
        return
    if not _HEX16.fullmatch(adapter.key_id):
        raise ContractError("federated_adapter.key_id: expected 16 hex characters")
    if not _HEX64.fullmatch(adapter.signature):
        raise ContractError("federated_adapter.signature: expected 64 hex characters")
    if not adapter.signature_payload:
        raise ContractError("federated_adapter: signed artifact must carry signature_payload")
    try:
        raw = _b64url_decode(adapter.signature_payload)
        text = raw.decode("utf-8")
    except (UnicodeDecodeError, ContractError) as exc:
        raise ContractError(f"federated_adapter.signature_payload: {exc}") from exc
    if any(char in text for char in " \t\n\r"):
        raise ContractError("federated_adapter.signature_payload: expected compact JSON")
    try:
        parsed = json.loads(text, object_pairs_hook=_no_duplicates)
    except Exception as exc:
        raise ContractError(f"federated_adapter.signature_payload: invalid JSON: {exc}") from exc
    expected_obj = {
        key: value for key, value in adapter.to_dict().items()
        if key not in {"signature", "key_id", "signature_payload"}
    }
    if canonical_json(parsed) != canonical_json(expected_obj):
        raise ContractError(
            "federated_adapter.signature_payload: does not match the artifact minus signature fields")


def _no_duplicates(pairs):
    keys = [key for key, _ in pairs]
    if len(keys) != len(set(keys)):
        raise ContractError("duplicate key in signature_payload")
    return dict(pairs)


def adapter_digest(vector: Sequence[float]) -> str:
    """SHA-256 over little-endian float64 values (contract digest rule)."""
    return "sha256:" + hashlib.sha256(
        struct.pack(f"<{len(vector)}d", *vector)).hexdigest()


@dataclass(frozen=True)
class DatapathCapability:
    schema: str
    transport: str
    version: str
    unix_socket_default: bool
    max_frame_bytes: int
    zero_copy: bool

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema": self.schema,
            "transport": self.transport,
            "version": self.version,
            "unix_socket_default": self.unix_socket_default,
            "max_frame_bytes": self.max_frame_bytes,
            "zero_copy": self.zero_copy,
        }

    @classmethod
    def from_dict(cls, doc: Mapping[str, Any]) -> "DatapathCapability":
        _keys(doc, ["schema", "transport", "version", "unix_socket_default",
                    "max_frame_bytes", "zero_copy"],
              ["schema", "transport", "version", "unix_socket_default",
               "max_frame_bytes", "zero_copy"], "datapath_capability")
        if doc["schema"] != "mohawk.datapath_capability":
            raise ContractError("datapath_capability.schema: must be mohawk.datapath_capability")
        if doc["transport"] != "afxd":
            raise ContractError("datapath_capability.transport: must be afxd")
        return cls(
            schema=doc["schema"],
            transport=doc["transport"],
            version=_text(doc, "version", "datapath_capability"),
            unix_socket_default=_boolean(doc, "unix_socket_default", "datapath_capability"),
            max_frame_bytes=_integer(doc, "max_frame_bytes", "datapath_capability", minimum=1),
            zero_copy=_boolean(doc, "zero_copy", "datapath_capability"),
        )


SCHEMA_TO_MODEL = {
    "mohawk.node_manifest": NodeManifest,
    "mohawk.placement_plan": PlacementPlan,
    "mohawk.inference_job": InferenceJob,
    "mohawk.federated_round": FederatedRound,
    "mohawk.federated_adapter.beta": FederatedAdapter,
    "mohawk.datapath_capability": DatapathCapability,
}


def parse_contract(doc: Mapping[str, Any]) -> Any:
    """Parse one contract document, enforcing schema and semantic rules."""
    if not isinstance(doc, Mapping):
        raise ContractError("document: expected a JSON object")
    schema = doc.get("schema")
    model = SCHEMA_TO_MODEL.get(schema)
    if model is None:
        raise ContractError(f"document: unknown schema {schema!r}")
    return model.from_dict(doc)


def parse_contract_file(path: str) -> Any:
    with open(path, "r", encoding="utf-8") as handle:
        return parse_contract(json.load(handle))


def dumps_contract(document: Any) -> str:
    """Canonical JSON serialization of a parsed model."""
    return canonical_json(document.to_dict())
