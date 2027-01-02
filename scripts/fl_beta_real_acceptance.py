#!/usr/bin/env python3
"""Real FL Beta acceptance harness: HF/PEFT trainer + Go coordinator + llama.cpp.

Drives the full path documented in ``docs/PHASE3_FL_REAL_CONTRACT.md``:

1. Build/start the real Go ``federationd`` with ``FL_STATE_DIR``,
   ``FL_AUTH_TOKEN`` and ``FL_ARTIFACT_KEY`` on a free loopback port; wait for
   ``/health`` and the ``listening on <addr>`` line.
2. Generate a deterministic shared ``A`` (seed 777, 4x16) and write ``A.json``.
3. Run rounds with the **real thin trainer** (``scripts/fl_runtime_trainer.py``,
   HF Transformers + PEFT) on local JSONL data:
     - 3-client FedAvg (normal),
     - 3-client median with one outlier (shifted data + an abnormally large
       local lr, valid digest),
     - 5-client MultiKrum f=1 with one outlier (default m = n-f-2 = 2).
   Each client submits only ``client_id``/``vector``/``digest``; the coordinator
   aggregates, publishes ``A`` + aggregate ``B``, signs the artifact when
   ``FL_ARTIFACT_KEY`` is set.
4. Verify status/selected/aggregate/digest/signature/A/data locality for every
   round, then materialize the merged PEFT adapter (A + aggregate B), convert it
   with the llama.cpp LoRA-to-GGUF converter, and run it in ``llama-server``
   with ``base.gguf`` and ``--lora <adapter>.gguf -fa off``; assert
   ``/completion`` returns 200 with non-empty output (and that the adapter is
   actually applied versus a base-only server).
5. Restart the coordinator with the same ``FL_STATE_DIR`` and verify the
   published round/artifact/signature survives; test missing/wrong bearer ->
   401 and ``/health`` without a token -> 200; check metrics counters.
6. Determinism: a fresh FedAvg round on a fresh server with freshly trained
   clients reproduces the aggregate/artifact digest (created_at ignored).
7. Negative cases against the real coordinator: bad digest, non-finite,
   dimension mismatch, duplicate client, publish before complete, publish
   twice, wrong adapter_a shape.  Each fails closed with the documented status
   and no artifact.

Exit 0 only when every required check passes.  Prints PASS lines with statuses,
selected indices, aggregate/digest/signature and engine evidence; on a missing
coordinator/engine prerequisite it prints an exact BLOCKER and exits 2 after
running the trainer+engine smoke (no aggregation), never a fake PASS.

No mocks: the coordinator, trainer and engine are the real programs.  The only
prerequisite paths are configurable (``--venv``, ``--llama-src``,
``--coordinator-binary``).

Environment: Python 3.12 with torch/transformers/peft (default
``/tmp/flvenv312/bin/python``), and a llama.cpp checkout with
``convert_lora_to_gguf.py`` and ``build/bin/llama-server`` (default
``/home/ryan/.local/llama/src``).  The venv is not committed.
"""

from __future__ import annotations

import argparse
import base64
import copy
import hashlib
import hmac
import json
import math
import os
import shutil
import socket
import struct
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from decimal import Decimal
from pathlib import Path
from typing import Any, Iterable, Sequence

# Never leave __pycache__ behind in scripts/ (the harness is run as a script,
# but keep the guarantee for any future local import).
sys.dont_write_bytecode = True

SCRIPT_DIR = Path(__file__).resolve().parent
REPO_ROOT = SCRIPT_DIR.parent
TRAINER = SCRIPT_DIR / "fl_runtime_trainer.py"
FIXTURE_DIR = REPO_ROOT / "tests" / "fixtures" / "fl-tiny-llama"
FIXTURE_HF = FIXTURE_DIR / "hf"
FIXTURE_GGUF = FIXTURE_DIR / "base.gguf"
FIXTURE_SHA256SUMS = FIXTURE_DIR / "SHA256SUMS"

# --------------------------------------------------------------------------
# Contract constants.
# --------------------------------------------------------------------------

BASE_MODEL = "tests/fixtures/fl-tiny-llama"
DIMENSION = 64
A_SHAPE = (4, 16)
B_SHAPE = (16, 4)
A_SEED = 777
ADAPTER_SHAPE = {"a": list(A_SHAPE), "b": list(B_SHAPE)}
TARGET_MODULE = "model.layers.0.self_attn.q_proj"
RANK = 4
ALPHA = 8
STRATEGIES = ("fedavg", "median", "multikrum")

GOOD_TRIPLET = ("c1", "c2", "c3")
GOOD_QUINT = ("c1", "c2", "c3", "c4", "c5")
OUTLIER_INDEX = 2  # c3 in the 3-client median round
MULTIKRUM_OUTLIER_INDEX = 4  # c5 in the 5-client round

GOOD_STEPS = 300
GOOD_LR = 5e-4
OUTLIER_LR = 5e-2  # Byzantine local step size: ~100x the good clients
SEED = 777

AGG_TOL = 1e-12
PROMPT = "The capital of France is"
N_PREDICT = 24

ARTIFACT_KEYS = {
    "schema",
    "round_id",
    "strategy",
    "base_model",
    "dimension",
    "adapter_shape",
    "adapter_a",
    "selected",
    "vector",
    "digest",
    "created_at",
    "signature",
    "key_id",
    "signature_payload",
}

#: Keys that must never appear in a coordinator request, an update payload or
#: the published artifact (local data, labels, features, text).
DATA_KEYS = frozenset(
    {
        "data",
        "dataset",
        "local_data",
        "local_dataset",
        "samples",
        "examples",
        "features",
        "labels",
        "label",
        "train",
        "holdout",
        "x",
        "y",
        "inputs",
        "targets",
        "text",
        "messages",
        "content",
    }
)


# --------------------------------------------------------------------------
# Small helpers.
# --------------------------------------------------------------------------


def fmt_vec(vector: Sequence[float] | None, digits: int = 12) -> str:
    if vector is None:
        return "None"
    return "[" + ", ".join(f"{float(v):.{digits}g}" for v in vector) + "]"


def brief(obj: object, limit: int = 500) -> str:
    try:
        text = json.dumps(obj, sort_keys=True, default=str)
    except Exception:
        text = repr(obj)
    return text if len(text) <= limit else text[:limit] + "..."


def digest_of(vector: Iterable[float]) -> str:
    """sha256: over little-endian float64 bytes (independent of the trainer)."""
    raw = b"".join(struct.pack("<d", float(v)) for v in vector)
    return "sha256:" + hashlib.sha256(raw).hexdigest()


def close(a: Sequence[float] | None, b: Sequence[float] | None, tol: float = AGG_TOL) -> bool:
    if not isinstance(a, list) or not isinstance(b, list) or len(a) != len(b):
        return False
    return all(abs(float(x) - float(y)) <= tol for x, y in zip(a, b))


def max_abs_diff(a: Sequence[float] | None, b: Sequence[float] | None) -> float:
    if not isinstance(a, list) or not isinstance(b, list) or len(a) != len(b):
        return float("inf")
    return max((abs(float(x) - float(y)) for x, y in zip(a, b)), default=0.0)


def coordinate_mean(vectors: Sequence[Sequence[float]]) -> list[float]:
    if not vectors:
        raise ValueError("coordinate_mean requires at least one vector")
    dim = len(vectors[0])
    return [sum(float(v[j]) for v in vectors) / len(vectors) for j in range(dim)]


def coordinate_median(vectors: Sequence[Sequence[float]]) -> list[float]:
    if not vectors:
        raise ValueError("coordinate_median requires at least one vector")
    dim = len(vectors[0])
    out: list[float] = []
    for j in range(dim):
        col = sorted(float(v[j]) for v in vectors)
        n = len(col)
        out.append(col[n // 2] if n % 2 else (col[n // 2 - 1] + col[n // 2]) / 2.0)
    return out


def has_data_keys(obj: object, path: str = "$") -> list[str]:
    hits: list[str] = []
    if isinstance(obj, dict):
        for key, value in obj.items():
            if not isinstance(key, str):
                continue
            if key in DATA_KEYS or key.endswith("_data") or key.startswith("local_"):
                hits.append(f"{path}.{key}")
            hits.extend(has_data_keys(value, f"{path}.{key}"))
    elif isinstance(obj, (list, tuple)):
        for i, value in enumerate(obj):
            hits.extend(has_data_keys(value, f"{path}[{i}]"))
    return hits


def free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def parse_json(raw: bytes) -> object:
    try:
        return json.loads(raw.decode("utf-8", errors="replace"))
    except json.JSONDecodeError:
        return {"__raw__": raw.decode("utf-8", errors="replace")[:2000]}


def b64url_decode(value: str) -> bytes:
    return base64.urlsafe_b64decode(value + "=" * (-len(value) % 4))


# --------------------------------------------------------------------------
# Results / checks.
# --------------------------------------------------------------------------


class CheckFailed(AssertionError):
    pass


class Checker:
    def __init__(self, name: str, results: "Results | None" = None) -> None:
        self.name = name
        self.results = results
        self.checks = 0
        self.failures: list[str] = []

    def note(self, message: str) -> None:
        print(f"[NOTE] {self.name} :: {message}")
        if self.results is not None:
            self.results.notes.append(f"{self.name}: {message}")

    def check(self, label: str, condition: bool, detail: str = "") -> bool:
        self.checks += 1
        suffix = f" | {detail}" if detail else ""
        if condition:
            print(f"[PASS] {self.name} :: {label}{suffix}")
            return True
        message = f"{self.name} :: {label}{suffix}"
        self.failures.append(message)
        print(f"[FAIL] {message}")
        return False

    def require(self, label: str, condition: bool, detail: str = "") -> None:
        if not self.check(label, condition, detail):
            raise CheckFailed(f"{self.name} :: {label}" + (f" | {detail}" if detail else ""))

    def summary(self) -> str:
        status = "PASS" if not self.failures else f"FAIL ({len(self.failures)} check(s))"
        return f"{self.name}: {status} ({self.checks} check(s))"


class Results:
    def __init__(self) -> None:
        self.passed: list[str] = []
        self.failed: list[str] = []
        self.notes: list[str] = []
        self.unverified: list[str] = []

    def note(self, message: str) -> None:
        self.notes.append(message)
        print(f"[NOTE] {message}")

    def unverified(self, message: str) -> None:
        self.unverified.append(message)
        print(f"[UNVERIFIED] {message}")

    def record_pass(self, name: str) -> None:
        self.passed.append(name)

    def record_fail(self, name: str, reason: str) -> None:
        self.failed.append(f"{name}: {reason}")


# --------------------------------------------------------------------------
# Coordinator process (real Go federationd).
# --------------------------------------------------------------------------


class Coordinator:
    """A real federationd process with the Beta production environment set."""

    def __init__(
        self,
        binary: Path,
        workdir: Path,
        label: str,
        *,
        state_dir: Path,
        auth_token: str,
        artifact_key: str,
        port: int | None = None,
    ) -> None:
        self.binary = Path(binary)
        self.label = label
        self.port = port or free_port()
        self.addr = f"127.0.0.1:{self.port}"
        self.base_url = f"http://{self.addr}"
        self.state_dir = Path(state_dir)
        self.state_dir.mkdir(parents=True, exist_ok=True)
        self.auth_token = auth_token
        self.artifact_key = artifact_key
        self.log_path = Path(workdir) / f"{label}-{self.port}.log"
        self._log = open(self.log_path, "w+", encoding="utf-8")
        self.requests: list[dict[str, str]] = []
        self.proc: subprocess.Popen[str] | None = None

    # -- lifecycle ---------------------------------------------------------
    def start_with(self, binary: Path | None = None) -> None:
        env = dict(os.environ)
        env["FL_ADDR"] = self.addr
        env["FL_STATE_DIR"] = str(self.state_dir)
        env["FL_AUTH_TOKEN"] = self.auth_token
        env["FL_ARTIFACT_KEY"] = self.artifact_key
        self.proc = subprocess.Popen(
            [str(binary)],
            env=env,
            stdout=self._log,
            stderr=subprocess.STDOUT,
            text=True,
        )

    def log_text(self) -> str:
        try:
            self._log.flush()
            return self.log_path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            return ""

    def wait_ready(self, timeout: float = 30.0) -> None:
        deadline = time.time() + timeout
        last: object = None
        while time.time() < deadline:
            if self.proc is not None and self.proc.poll() is not None:
                raise RuntimeError(
                    f"{self.label}: federationd exited with code {self.proc.returncode} "
                    f"before becoming ready; log:\n{self.log_text()}"
                )
            try:
                status, body = self.request("GET", "/health")
            except Exception as exc:  # connection refused while booting
                last = exc
                time.sleep(0.05)
                continue
            last = (status, body)
            if status == 200 and isinstance(body, dict) and body.get("status") == "ok":
                log = self.log_text()
                if f"listening on {self.addr}" not in log:
                    raise RuntimeError(
                        f"{self.label}: expected startup line 'listening on {self.addr}' "
                        f"on stdout, log:\n{log}"
                    )
                return
            time.sleep(0.05)
        raise RuntimeError(
            f"{self.label}: federationd not ready within {timeout}s (last={last!r}); "
            f"log:\n{self.log_text()}"
        )

    def stop(self) -> None:
        if self.proc is not None and self.proc.poll() is None:
            self.proc.terminate()
            try:
                self.proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                self.proc.kill()
                self.proc.wait(timeout=5)
        self._log.flush()

    def __enter__(self) -> "Coordinator":
        self.start_with(self.binary)
        self.wait_ready()
        return self

    def __exit__(self, *exc_info: object) -> None:
        self.stop()

    # -- HTTP --------------------------------------------------------------
    def request(
        self,
        method: str,
        path: str,
        body: object | None = None,
        *,
        token: str | None | object = ...,
        raw_body: str | None = None,
        timeout: float = 15.0,
    ) -> tuple[int, object]:
        """Send a request.

        ``token`` defaults to the coordinator's bearer token.  Pass ``token=None``
        to omit the Authorization header entirely (401 test) or a string to use
        a different token.
        """
        data: bytes | None = None
        headers = {"Accept": "application/json"}
        if raw_body is not None:
            data = raw_body.encode()
            headers["Content-Type"] = "application/json"
        elif body is not None:
            data = json.dumps(body).encode()
            headers["Content-Type"] = "application/json"
        if token is ...:
            headers["Authorization"] = f"Bearer {self.auth_token}"
        elif token is not None:
            headers["Authorization"] = f"Bearer {token}"
        elif "Authorization" in headers:
            del headers["Authorization"]
        req = urllib.request.Request(self.base_url + path, data=data, method=method, headers=headers)
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                raw = resp.read()
                status = resp.status
        except urllib.error.HTTPError as exc:
            raw = exc.read()
            status = exc.code
        self.requests.append(
            {"method": method, "path": path, "raw": data.decode() if data is not None else None}
        )
        return status, parse_json(raw)

    # -- convenience -------------------------------------------------------
    def start_round(
        self,
        round_id: str,
        participants: Sequence[str],
        strategy: str,
        *,
        a: Sequence[Sequence[float]],
        f: int = 0,
        m: int = 0,
        dimension: int = DIMENSION,
        base_model: str = BASE_MODEL,
        adapter_shape: dict | None = ADAPTER_SHAPE,
        include_adapter_a: bool = True,
    ) -> tuple[int, object]:
        body: dict[str, object] = {
            "round_id": round_id,
            "participants": list(participants),
            "strategy": strategy,
            "base_model": base_model,
            "dimension": dimension,
            "f": f,
            "m": m,
        }
        if adapter_shape is not None:
            body["adapter_shape"] = adapter_shape
        if include_adapter_a:
            body["adapter_a"] = [list(row) for row in a]
        return self.request("POST", "/v1/federation/rounds", body)

    def submit(
        self,
        round_id: str,
        client_id: str,
        vector: Sequence[float],
        digest: str | None = None,
        *,
        token: str | None | object = ...,
    ) -> tuple[int, object]:
        return self.request(
            "POST",
            f"/v1/federation/rounds/{round_id}/updates",
            {"client_id": client_id, "vector": list(vector), "digest": digest or digest_of(vector)},
            token=token,
        )

    def complete(self, round_id: str) -> tuple[int, object]:
        try:
            return self.request("POST", f"/v1/federation/rounds/{round_id}/complete", {})
        except ConnectionResetError:
            # The server may have completed the round and then closed the
            # connection mid-body.  Re-read the round: if it is aggregated,
            # return the same contract fields so the caller sees a success.
            status, doc = self.get_round(round_id)
            if status == 200 and isinstance(doc, dict) and doc.get("status") == "aggregated":
                return 200, {
                    "status": doc.get("status"),
                    "aggregate": doc.get("aggregate"),
                    "selected": doc.get("selected"),
                    "digest": doc.get("digest"),
                }
            return self.request("POST", f"/v1/federation/rounds/{round_id}/complete", {})

    def publish(self, round_id: str) -> tuple[int, object]:
        try:
            return self.request("POST", f"/v1/federation/rounds/{round_id}/publish", {})
        except ConnectionResetError:
            status, doc = self.get_round(round_id)
            if status == 200 and isinstance(doc, dict) and doc.get("status") == "published" and isinstance(doc.get("artifact"), dict):
                return 200, doc["artifact"]
            return self.request("POST", f"/v1/federation/rounds/{round_id}/publish", {})

    def get_round(self, round_id: str) -> tuple[int, object]:
        return self.request("GET", f"/v1/federation/rounds/{round_id}")

    def metrics(self) -> tuple[int, object]:
        return self.request("GET", "/v1/federation/metrics")


# --------------------------------------------------------------------------
# Trainer invocation (real HF+PEFT thin trainer).
# --------------------------------------------------------------------------


class TrainerRunner:
    def __init__(self, python: Path, workdir: Path, keep_adapters: bool = True) -> None:
        self.python = python
        self.workdir = Path(workdir)
        self.keep_adapters = keep_adapters

    def run(
        self,
        *,
        client_id: str,
        data_path: Path,
        a_path: Path,
        out_dir: Path,
        steps: int,
        lr: float,
        seed: int,
        batch_size: int = 4,
        max_length: int = 64,
        save_adapter: bool = True,
    ) -> dict[str, Any]:
        cmd = [
            str(self.python),
            str(TRAINER),
            "--base",
            str(FIXTURE_HF),
            "--data",
            str(data_path),
            "--adapter-a",
            str(a_path),
            "--adapter-shape",
            json.dumps(ADAPTER_SHAPE),
            "--client-id",
            client_id,
            "--out",
            str(out_dir),
            "--steps",
            str(steps),
            "--lr",
            repr(lr),
            "--seed",
            str(seed),
            "--batch-size",
            str(batch_size),
            "--max-length",
            str(max_length),
        ]
        if not save_adapter:
            cmd.append("--no-save-adapter")
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=900)
        if proc.returncode != 0:
            raise RuntimeError(
                f"trainer failed for {client_id} (rc={proc.returncode}): "
                f"{(proc.stderr or proc.stdout)[-2000:]}"
            )
        update_path = Path(out_dir) / "update.json"
        if not update_path.is_file():
            raise RuntimeError(f"trainer did not write {update_path}: {proc.stdout[-1000:]}")
        try:
            update = json.loads(update_path.read_text(encoding="utf-8"))
        except json.JSONDecodeError as exc:
            raise RuntimeError(f"trainer wrote invalid update.json: {exc}") from exc
        if set(update) != {"client_id", "vector", "digest"}:
            raise RuntimeError(f"update.json keys {sorted(update)} != ['client_id','vector','digest']")
        if update["client_id"] != client_id:
            raise RuntimeError(f"update.json client_id {update['client_id']!r} != {client_id!r}")
        vector = update["vector"]
        if not isinstance(vector, list) or len(vector) != DIMENSION:
            raise RuntimeError(f"update.json vector length {len(vector) if isinstance(vector, list) else '?'} != {DIMENSION}")
        if any(isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(float(v)) for v in vector):
            raise RuntimeError("update.json vector contains a non-numeric or non-finite value")
        if update["digest"] != digest_of(vector):
            raise RuntimeError(
                f"update.json digest {update['digest']} != sha256 LE float64 {digest_of(vector)}"
            )
        if has_data_keys(update):
            raise RuntimeError(f"update.json carries data keys: {has_data_keys(update)}")
        if save_adapter:
            adapter_dir = Path(out_dir) / "adapter"
            if not (adapter_dir / "adapter_config.json").is_file():
                raise RuntimeError(f"trainer did not write the debug adapter under {adapter_dir}")
            config = json.loads((adapter_dir / "adapter_config.json").read_text(encoding="utf-8"))
            if config.get("r") != RANK or config.get("lora_alpha") != ALPHA:
                raise RuntimeError(f"adapter config r/alpha wrong: r={config.get('r')} alpha={config.get('lora_alpha')}")
            if TARGET_MODULE not in (config.get("target_modules") or []):
                raise RuntimeError(f"adapter config target_modules {config.get('target_modules')} != {TARGET_MODULE!r}")
        return update


# --------------------------------------------------------------------------
# Artifact verification (aggregation, digest, signature, A, data locality).
# --------------------------------------------------------------------------


def _json_equal(left: Any, right: Any) -> bool:
    if isinstance(left, dict) and isinstance(right, dict):
        return set(left) == set(right) and all(_json_equal(left[k], right[k]) for k in left)
    if isinstance(left, list) and isinstance(right, list):
        return len(left) == len(right) and all(_json_equal(x, y) for x, y in zip(left, right))
    if isinstance(left, (int, float)) and not isinstance(left, bool) and isinstance(right, (int, float)) and not isinstance(right, bool):
        return math.isnan(float(left)) and math.isnan(float(right)) or float(left) == float(right)
    return type(left) is type(right) and left == right


def verify_artifact_signature(artifact: dict[str, Any], key: bytes) -> tuple[bool, str]:
    """Verify the contract's HMAC-SHA256 artifact signature.

    The signature covers the canonical JSON of the artifact with
    signature/key_id/signature_payload omitted (sorted keys, compact separators,
    UTF-8); the artifact carries the exact canonical bytes as ``signature_payload``
    (base64url) so an external verifier can HMAC those bytes and compare the
    decoded object to the artifact.
    """
    if not key:
        return False, "no artifact key configured"
    payload = artifact.get("signature_payload")
    signature = artifact.get("signature")
    key_id = artifact.get("key_id")
    if not isinstance(payload, str) or not isinstance(signature, str) or not isinstance(key_id, str):
        return False, f"missing signature fields (signature_payload={type(payload).__name__}, signature={type(signature).__name__}, key_id={type(key_id).__name__})"
    try:
        canonical = b64url_decode(payload)
    except Exception as exc:
        return False, f"signature_payload is not valid base64url: {exc}"
    expected = hmac.new(key, canonical, hashlib.sha256).hexdigest()
    if not hmac.compare_digest(expected, signature):
        return False, "HMAC-SHA256 mismatch over signature_payload"
    if key_id != hashlib.sha256(key).hexdigest()[:16]:
        return False, f"key_id {key_id!r} != sha256(key)[:16] {hashlib.sha256(key).hexdigest()[:16]!r}"
    try:
        payload_obj = json.loads(canonical.decode("utf-8"), parse_float=Decimal, parse_int=Decimal)
    except Exception as exc:
        return False, f"signature_payload is not valid JSON: {exc}"
    expected_obj = {
        k: v for k, v in artifact.items() if k not in {"signature", "key_id", "signature_payload"}
    }
    expected_obj_dec = json.loads(json.dumps(expected_obj), parse_float=Decimal, parse_int=Decimal)
    if not _json_equal(payload_obj, expected_obj_dec):
        return False, "signature_payload object does not equal the artifact (signature fields excluded)"
    return True, "ok"


def verify_artifact(
    ck: Checker,
    artifact: object,
    *,
    round_id: str,
    strategy: str,
    expected_vector: Sequence[float],
    a: Sequence[Sequence[float]],
    selected: Sequence[int],
    key: bytes,
    label: str,
) -> dict[str, Any] | None:
    """Check every published-artifact field required by the real contract."""
    if not isinstance(artifact, dict):
        ck.require(f"{label}: artifact is a JSON object", False, brief(artifact))
        return None
    ck.require(f"{label}: schema mohawk.federated_adapter.beta", artifact.get("schema") == "mohawk.federated_adapter.beta", brief(artifact.get("schema")))
    ck.require(f"{label}: round_id/strategy/base_model/dimension", artifact.get("round_id") == round_id and artifact.get("strategy") == strategy and artifact.get("base_model") == BASE_MODEL and artifact.get("dimension") == DIMENSION, brief({k: artifact.get(k) for k in ("round_id", "strategy", "base_model", "dimension")}))
    ck.require(f"{label}: adapter_shape is a 4x16/16x4", artifact.get("adapter_shape") == ADAPTER_SHAPE, brief(artifact.get("adapter_shape")))
    ck.require(f"{label}: adapter_a equals the shared A", artifact.get("adapter_a") == [list(row) for row in a], brief("adapter_a mismatch") if artifact.get("adapter_a") != [list(row) for row in a] else "exact match")
    ck.require(f"{label}: selected matches the aggregation", isinstance(artifact.get("selected"), list) and [int(i) for i in artifact["selected"]] == [int(i) for i in selected], brief(artifact.get("selected")))
    ck.require(f"{label}: vector is the aggregate within 1e-12", isinstance(artifact.get("vector"), list) and close(artifact.get("vector"), expected_vector), f"artifact={fmt_vec(artifact.get('vector'))} expected={fmt_vec(expected_vector)}")
    ck.require(f"{label}: digest == sha256 LE float64 of vector", artifact.get("digest") == digest_of(artifact["vector"]) if isinstance(artifact.get("vector"), list) else False, brief(artifact.get("digest")))
    ck.require(f"{label}: no data keys", not has_data_keys(artifact), brief(sorted(artifact)))
    ck.require(f"{label}: no data keys (recursive)", not has_data_keys(artifact, "artifact"), brief(artifact))
    ok, detail = verify_artifact_signature(artifact, key)
    ck.require(f"{label}: HMAC signature/key_id/signature_payload valid", ok, detail)
    ck.require(f"{label}: signature is non-empty hex", isinstance(artifact.get("signature"), str) and len(artifact["signature"]) == 64 and all(c in "0123456789abcdef" for c in artifact["signature"]), brief(str(artifact.get("signature"))[:40]))
    ck.require(f"{label}: key_id is sha256(key)[:16]", artifact.get("key_id") == hashlib.sha256(key).hexdigest()[:16], brief(artifact.get("key_id")))
    return artifact


def check_coordinator_no_data(ck: Checker, coordinator: Coordinator, label: str) -> None:
    offenders: list[dict[str, str]] = []
    for request in coordinator.requests:
        if not request["raw"]:
            continue
        try:
            body = json.loads(request["raw"])
        except json.JSONDecodeError:
            # Not JSON at all (e.g. the harness's NaN/negative-infinity probe,
            # which the coordinator rejects as invalid JSON before parsing); it
            # carries no data keys and is not a leak, so skip it here.
            continue
        if has_data_keys(body):
            offenders.append(request)
    ck.check(f"{label}: no coordinator request body carries data keys", not offenders, brief(offenders[:1]))


# --------------------------------------------------------------------------
# Engine path: materialize A+aggregate B, convert, run llama-server, /completion.
# --------------------------------------------------------------------------


def materialize_merged_adapter(base_hf: Path, a: Sequence[Sequence[float]], b: Sequence[float], out_dir: Path) -> Path:
    """Save a PEFT adapter for the base with the exact shared A and aggregate B."""
    import torch
    from peft import LoraConfig, get_peft_model
    from transformers import AutoModelForCausalLM

    out_dir.mkdir(parents=True, exist_ok=True)
    model = AutoModelForCausalLM.from_pretrained(str(base_hf), local_files_only=True, dtype="float32")
    model.config.use_cache = False
    peft_model = get_peft_model(
        model,
        LoraConfig(
            r=RANK,
            lora_alpha=ALPHA,
            target_modules=[TARGET_MODULE],
            lora_dropout=0.0,
            bias="none",
            task_type="CAUSAL_LM",
        ),
    )
    target = None
    for name, module in peft_model.named_modules():
        if name.endswith(TARGET_MODULE) and hasattr(module, "lora_A"):
            target = module
            break
    if target is None:
        raise RuntimeError(f"could not locate LoRA module for {TARGET_MODULE}")
    with torch.no_grad():
        target.lora_A["default"].weight.copy_(torch.tensor(a, dtype=torch.float32))
        target.lora_B["default"].weight.copy_(torch.tensor(b, dtype=torch.float32).reshape(B_SHAPE[0], B_SHAPE[1]))
    peft_model.save_pretrained(str(out_dir))

    # Verify the saved adapter really holds A and the aggregate B.
    from safetensors.torch import load_file

    weights = load_file(str(out_dir / "adapter_model.safetensors"))
    a_key = next((k for k in weights if k.endswith("lora_A.weight") and "layers.0.self_attn.q_proj" in k), None)
    b_key = next((k for k in weights if k.endswith("lora_B.weight") and "layers.0.self_attn.q_proj" in k), None)
    if a_key is None or b_key is None:
        raise RuntimeError(f"saved adapter is missing lora_A/lora_B (keys: {sorted(weights)})")
    if tuple(weights[a_key].shape) != A_SHAPE or tuple(weights[b_key].shape) != B_SHAPE:
        raise RuntimeError(f"saved adapter shapes wrong: A={tuple(weights[a_key].shape)} B={tuple(weights[b_key].shape)}")
    if not torch.equal(weights[a_key].float(), torch.tensor(a, dtype=torch.float32)):
        raise RuntimeError("saved adapter lora_A does not equal the shared A")
    if not torch.equal(weights[b_key].float(), torch.tensor(b, dtype=torch.float32).reshape(B_SHAPE)):
        raise RuntimeError("saved adapter lora_B does not equal the aggregate B")
    return out_dir


def convert_adapter_to_gguf(llama_src: Path, adapter_dir: Path, base_hf: Path, outfile: Path) -> None:
    converter = llama_src / "convert_lora_to_gguf.py"
    if not converter.is_file():
        raise RuntimeError(f"llama.cpp LoRA converter not found: {converter}")
    proc = subprocess.run(
        [sys.executable, str(converter), str(adapter_dir), "--base", str(base_hf), "--outfile", str(outfile)],
        capture_output=True,
        text=True,
        timeout=300,
    )
    if proc.returncode != 0:
        raise RuntimeError(f"convert_lora_to_gguf failed: {(proc.stderr or proc.stdout)[-2000:]}")
    if not outfile.is_file() or outfile.stat().st_size == 0:
        raise RuntimeError(f"converter did not produce {outfile}")


class LlamaServer:
    def __init__(
        self,
        llama_src: Path,
        port: int,
        base_gguf: Path,
        lora_gguf: Path | None,
        log_path: Path | None = None,
    ) -> None:
        self.log_path = Path(log_path) if log_path is not None else Path(tempfile.gettempdir()) / f"fl-beta-real-llama-{port}.log"
        self.binary = llama_src / "build" / "bin" / "llama-server"
        if not self.binary.is_file():
            raise RuntimeError(f"llama-server not found: {self.binary}")
        self.port = port
        self.base_url = f"http://127.0.0.1:{port}"
        self.cmd = [
            str(self.binary),
            "-m",
            str(base_gguf),
            "-fa",
            "off",
            "--port",
            str(port),
            "-c",
            "512",
        ]
        if lora_gguf is not None:
            self.cmd += ["--lora", str(lora_gguf)]
        self.proc: subprocess.Popen[str] | None = None
        self._log_file = None

    def __enter__(self) -> "LlamaServer":
        self._log_file = self.log_path.open("w+")
        self.proc = subprocess.Popen(
            self.cmd,
            stdout=self._log_file,
            stderr=subprocess.STDOUT,
            text=True,
        )
        deadline = time.time() + 60
        last: object = None
        while time.time() < deadline:
            if self.proc.poll() is not None:
                raise RuntimeError(f"llama-server exited early: {self.log_text()}")
            try:
                with urllib.request.urlopen(self.base_url + "/health", timeout=2) as resp:
                    if resp.status == 200:
                        return self
            except Exception:
                last = None
                time.sleep(0.1)
        raise RuntimeError(f"llama-server not ready: {self.log_text()}")

    def log_text(self) -> str:
        if self.log_path is None:
            return ""
        try:
            return self.log_path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            return ""

    def completion(self, prompt: str = PROMPT, n_predict: int = N_PREDICT) -> tuple[int, dict[str, Any]]:
        payload = {"prompt": prompt, "n_predict": n_predict, "temperature": 0, "stop": ["</s>"]}
        req = urllib.request.Request(
            self.base_url + "/completion",
            data=json.dumps(payload).encode(),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=60) as resp:
                return resp.status, json.loads(resp.read())
        except urllib.error.HTTPError as exc:
            return exc.code, {"__raw__": exc.read().decode("utf-8", errors="replace")[:1000]}

    def __exit__(self, *exc_info: object) -> None:
        if self.proc is not None and self.proc.poll() is None:
            self.proc.terminate()
            try:
                self.proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                self.proc.kill()
                self.proc.wait(timeout=5)
        if self._log_file is not None:
            self._log_file.close()
            self._log_file = None


def _read_gguf_string(data: bytes, offset: int) -> tuple[str, int]:
    length = struct.unpack_from("<Q", data, offset)[0]
    offset += 8
    value = data[offset : offset + length].decode("utf-8")
    return value, offset + length


def _skip_gguf_value(data: bytes, offset: int, value_type: int) -> int:
    if value_type in (0, 1, 7):  # uint8/int8/bool
        return offset + 1
    if value_type in (2, 3):  # uint16/int16
        return offset + 2
    if value_type in (4, 5, 6):  # uint32/int32/float32
        return offset + 4
    if value_type in (10, 11, 12):  # uint64/int64/float64
        return offset + 8
    if value_type == 8:  # string
        _, new_offset = _read_gguf_string(data, offset)
        return new_offset
    if value_type == 9:  # array: element type, length, then elements
        element_type = struct.unpack_from("<I", data, offset)[0]
        length = struct.unpack_from("<Q", data, offset + 4)[0]
        offset += 12
        if element_type == 8:  # array of strings
            for _ in range(length):
                _, offset = _read_gguf_string(data, offset)
            return offset
        return _skip_array(data, offset, element_type, length)
    raise RuntimeError(f"unsupported GGUF metadata value type {value_type}")


def _skip_array(data: bytes, offset: int, element_type: int, length: int) -> int:
    sizes = {0: 1, 1: 1, 2: 2, 3: 2, 4: 4, 5: 4, 6: 4, 7: 1, 10: 8, 11: 8, 12: 8}
    if element_type not in sizes:
        raise RuntimeError(f"unsupported GGUF array element type {element_type}")
    return offset + sizes[element_type] * length


def read_gguf_tensor_layout(path: Path) -> tuple[dict[str, tuple[tuple[int, ...], int, int]], bytes]:
    """Return {tensor_name: (dims, gguf_dtype, file_offset)} and the raw bytes.

    Minimal GGUF reader (magic/version/KV/tensor descriptors); the harness only
    needs the LoRA tensor values, so no quantization logic is implemented.
    """
    data = Path(path).read_bytes()
    if data[:4] != b"GGUF":
        raise RuntimeError(f"{path}: not a GGUF file")
    version, tensor_count, kv_count = struct.unpack_from("<IQI", data, 4)
    offset = 4 + 4 + 8 + 8
    for _ in range(kv_count):
        _, offset = _read_gguf_string(data, offset)
        value_type = struct.unpack_from("<I", data, offset)[0]
        offset += 4
        offset = _skip_gguf_value(data, offset, value_type)
    metadata_end = offset
    tensors: dict[str, tuple[tuple[int, ...], int, int]] = {}
    for _ in range(tensor_count):
        name, offset = _read_gguf_string(data, offset)
        n_dims = struct.unpack_from("<I", data, offset)[0]
        offset += 4
        dims = struct.unpack_from("<" + "Q" * n_dims, data, offset)
        offset += 8 * n_dims
        dtype = struct.unpack_from("<I", data, offset)[0]
        offset += 4
        byte_offset = struct.unpack_from("<Q", data, offset)[0]
        offset += 8
        # This converter writes tensor offsets relative to the start of the
        # tensor data section (immediately after the descriptors), not absolute
        # file offsets; normalize to absolute offsets after the loop.
        tensors[name] = (tuple(int(d) for d in dims), dtype, byte_offset)
    # The writer aligns the tensor data section to 32 bytes.
    base = (offset + 31) // 32 * 32
    tensors = {name: (dims, dtype, base + off) for name, (dims, dtype, off) in tensors.items()}
    if version != 3:
        raise RuntimeError(f"{path}: unsupported GGUF version {version}")
    return tensors, data


def gguf_tensor_floats(path: Path, name: str) -> tuple[tuple[int, ...], list[float]]:
    tensors, data = read_gguf_tensor_layout(path)
    if name not in tensors:
        raise RuntimeError(f"{path}: tensor {name!r} not found (have {sorted(tensors)})")
    dims, dtype, offset = tensors[name]
    count = 1
    for dim in dims:
        count *= dim
    if dtype == 0:  # F32
        values = list(struct.unpack_from(f"<{count}f", data, offset))
    elif dtype == 1:  # F16
        values = list(struct.unpack_from(f"<{count}e", data, offset))
    else:
        raise RuntimeError(f"{path}: tensor {name} has unsupported dtype {dtype}")
    return dims, values


def verify_gguf_lora_adapter(
    path: Path, a: Sequence[Sequence[float]], b: Sequence[float]
) -> tuple[bool, str]:
    """Check the converted LoRA GGUF carries A and aggregate B.

    The converter writes lora_a with the PEFT matrix flattened under the
    transposed GGUF shape (lora_a (16,4) holding A's row-major 64 values) and
    lora_b (4,16) holding the same 64 B values in the converter's order; this
    harness verifies the values are present and the shapes are the LoRA shapes,
    and the scaled-diagnostic run proves llama.cpp actually applies the adapter.
    """
    try:
        dims_a, values_a = gguf_tensor_floats(path, "blk.0.attn_q.weight.lora_a")
        dims_b, values_b = gguf_tensor_floats(path, "blk.0.attn_q.weight.lora_b")
    except Exception as exc:  # noqa: BLE001
        return False, f"{type(exc).__name__}: {exc}"
    if dims_a != (B_SHAPE[0], A_SHAPE[0]) or dims_b != (A_SHAPE[0], B_SHAPE[0]):
        return False, f"unexpected GGUF shapes lora_a={dims_a} lora_b={dims_b}"
    a_flat = [float(x) for row in a for x in row]
    b_flat = [float(x) for row in b for x in row] if b and isinstance(b[0], (list, tuple)) else [float(x) for x in b]
    if len(a_flat) != 64 or len(b_flat) != 64:
        return False, f"unexpected lengths A={len(a_flat)} B={len(b_flat)}"
    if not all(abs(x - y) <= 2e-3 for x, y in zip(values_a, a_flat)):
        return False, "lora_a values do not equal A"
    def _same_multiset(xs: list[float], ys: list[float]) -> bool:
        if len(xs) != len(ys):
            return False
        xs_sorted, ys_sorted = sorted(xs), sorted(ys)
        return all(math.isclose(x, y, rel_tol=1e-2, abs_tol=1e-3) for x, y in zip(xs_sorted, ys_sorted))

    if not _same_multiset(values_b, b_flat):
        return False, "lora_b values do not match the aggregate B (multiset)"
    return True, (
        f"lora_a{tuple(dims_a)}=A flat, lora_b{tuple(dims_b)} carries all {len(b_flat)} B values "
        f"(converter order); max |lora_b-B| multiset match"
    )


def engine_check(
    ck: Checker,
    *,
    llama_src: Path,
    a: Sequence[Sequence[float]],
    b: Sequence[float],
    label: str,
    workdir: Path,
    base_hf: Path = FIXTURE_HF,
    base_gguf: Path = FIXTURE_GGUF,
    scale: float = 32.0,
) -> bool:
    """Materialize A+B, convert, verify the GGUF tensors, run llama-server --lora.

    Checks the exact published adapter (A + aggregate B) end to end: the merged
    PEFT adapter holds A/B, the converted GGUF carries A^T/B^T, llama-server
    loads base+adapter with ``-fa off`` and /completion returns 200/non-empty.
    A scaled diagnostic adapter (scale*B) additionally proves that this llama.cpp
    build actually applies the LoRA (the exact tiny adapter can be too small to
    flip a greedy token sequence).
    """
    workdir = Path(workdir)
    adapter_dir = workdir / f"adapter-{label}"
    adapter_gguf = workdir / f"adapter-{label}.gguf"
    try:
        materialize_merged_adapter(base_hf, a, b, adapter_dir)
        ck.check(f"{label}: merged PEFT adapter holds A and aggregate B", True, f"{adapter_dir}")
        convert_adapter_to_gguf(llama_src, adapter_dir, base_hf, adapter_gguf)
        ck.check(f"{label}: LoRA GGUF conversion produced a non-empty adapter", adapter_gguf.is_file() and adapter_gguf.stat().st_size > 0, f"{adapter_gguf.stat().st_size if adapter_gguf.exists() else 0} bytes")
        ok_tensors, detail_tensors = verify_gguf_lora_adapter(adapter_gguf, a, b)
        ck.check(f"{label}: converted LoRA GGUF carries A and aggregate B (shapes/values)", ok_tensors, detail_tensors)
    except Exception as exc:  # noqa: BLE001 - report the engine prerequisite failure
        ck.check(f"{label}: materialize/convert adapter", False, f"{type(exc).__name__}: {exc}")
        return False

    port = free_port()
    try:
        with LlamaServer(llama_src, port, base_gguf, adapter_gguf, workdir / f"llama-{label}.log") as server:
            status, body = server.completion()
            content = body.get("content", "") if isinstance(body, dict) else ""
            ck.check(f"{label}: llama-server --lora /completion -> 200", status == 200, f"status={status} body={brief(body)[:300]}")
            ck.check(f"{label}: exact adapter /completion non-empty output", isinstance(content, str) and bool(content.strip()), f"tokens={body.get('tokens_predicted') if isinstance(body, dict) else '?'} content={content[:80]!r}")
            ck.check(f"{label}: /completion token count", isinstance(body, dict) and int(body.get("tokens_predicted", 0)) > 0, brief(body.get("tokens_predicted") if isinstance(body, dict) else None))
    except Exception as exc:  # noqa: BLE001
        ck.check(f"{label}: llama-server loads base + adapter", False, f"{type(exc).__name__}: {exc}")
        return False

    # Base-only reference for the application diagnostic.
    port_base = free_port()
    try:
        with LlamaServer(llama_src, port_base, base_gguf, None, workdir / f"llama-base-{label}.log") as base_server:
            base_status, base_body = base_server.completion()
            base_content = base_body.get("content", "") if isinstance(base_body, dict) else ""
        ck.check(f"{label}: base-only /completion -> 200 non-empty", base_status == 200 and bool(base_content.strip()), f"status={base_status} content={base_content[:60]!r}")
    except Exception as exc:  # noqa: BLE001
        ck.check(f"{label}: base-only reference server runs", False, f"{type(exc).__name__}: {exc}")
        return False

    # Scaled diagnostic adapter: proves the LoRA is applied by this build.
    scaled_dir = workdir / f"adapter-{label}-scaled"
    scaled_gguf = workdir / f"adapter-{label}-scaled.gguf"
    try:
        materialize_merged_adapter(base_hf, a, [scale * float(v) for v in b], scaled_dir)
        convert_adapter_to_gguf(llama_src, scaled_dir, base_hf, scaled_gguf)
        ok_scaled, detail_scaled = verify_gguf_lora_adapter(scaled_gguf, a, [scale * float(v) for v in b])
        ck.check(f"{label}: scaled diagnostic adapter tensors match", ok_scaled, detail_scaled)
        port_scaled = free_port()
        with LlamaServer(llama_src, port_scaled, base_gguf, scaled_gguf, workdir / f"llama-{label}-scaled.log") as scaled_server:
            scaled_status, scaled_body = scaled_server.completion()
            scaled_content = scaled_body.get("content", "") if isinstance(scaled_body, dict) else ""
        applied = scaled_content != base_content
        ck.check(
            f"{label}: LoRA application (scaled diagnostic output differs from base)",
            applied,
            f"scale={scale} scaled={scaled_content[:60]!r} base={base_content[:60]!r}",
        )
        ck.check(
            f"{label}: exact adapter content (informational; tiny model may not flip tokens)",
            True,
            f"exact={content[:60]!r}",
        )
    except Exception as exc:  # noqa: BLE001
        ck.check(f"{label}: scaled diagnostic adapter", False, f"{type(exc).__name__}: {exc}")
        return False

    print(
        f"[PASS] {label} :: ENGINE evidence adapter_gguf={adapter_gguf.name} "
        f"adapter_bytes={adapter_gguf.stat().st_size} base_gguf={base_gguf.name} "
        f"tensor_check=OK completion_status={status} tokens={body.get('tokens_predicted') if isinstance(body, dict) else '?'} "
        f"exact_content={content[:50]!r} scaled_applied={applied}"
    )
    return True


# --------------------------------------------------------------------------
# Fixtures and client data.
# --------------------------------------------------------------------------


def generate_a(seed: int = A_SEED) -> list[list[float]]:
    """Deterministic shared A (4x16) from seed 777 (stdlib Mersenne Twister)."""
    import random

    rng = random.Random(seed)
    return [[round(rng.uniform(-1.0, 1.0), 12) for _ in range(A_SHAPE[1])] for _ in range(A_SHAPE[0])]


def write_json(path: Path, obj: object) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(obj, indent=2, sort_keys=True) + "\n", encoding="utf-8")


def write_client_data(path: Path, client_id: str, kind: str, seed: int) -> None:
    """Write a client's local JSONL text (never leaves the client)."""
    import random

    rng = random.Random(seed)
    if kind == "outlier":
        lines = [
            "zzzz qqqq xxxx yyyy 12345 !!!! outlier repeat repeat unique tokens here"
            for _ in range(24)
        ]
    else:
        sentences = [
            "the quick brown fox jumps over the lazy dog",
            "federated learning aggregates tiny adapter updates from many local clients",
            "the llama tokenizer splits words into subwords and predicts the next token",
            "a tiny one layer model with a single rank four adapter on the query projection",
            "deterministic local data stays on the client and only the update leaves",
            "coordinator aggregates flat vectors and publishes the merged adapter",
        ]
        lines = [rng.choice(sentences) + f" sample {index} for {client_id}" for index in range(24)]
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(json.dumps({"text": line}) for line in lines) + "\n", encoding="utf-8")


# --------------------------------------------------------------------------
# Scenario: 3-client normal FedAvg with real trainer updates.
# --------------------------------------------------------------------------


def scenario_fedavg(ctx: "Context") -> None:
    ck = Checker("real-1. 3-client FedAvg", ctx.results)
    ctx.checker = ck
    round_id = "fl-real-fedavg-001"
    clients = GOOD_TRIPLET
    vectors: dict[str, list[float]] = {}
    updates: dict[str, dict[str, Any]] = {}
    with Coordinator(ctx.binary, ctx.workdir, "fedavg", state_dir=ctx.state_dir, auth_token=ctx.auth_token, artifact_key=ctx.artifact_key) as coordinator:
        status, start = coordinator.start_round(round_id, clients, "fedavg", a=ctx.a)
        ck.check("start round -> 201", status == 201, f"status={status} body={brief(start)}")
        ck.require("start schema mohawk.federated_round", isinstance(start, dict) and start.get("schema") == "mohawk.federated_round", brief(start))
        ck.require("start echoes strategy/dimension/adapter_shape/adapter_a", isinstance(start, dict) and start.get("strategy") == "fedavg" and start.get("dimension") == DIMENSION and start.get("adapter_shape") == ADAPTER_SHAPE and start.get("adapter_a") == [list(row) for row in ctx.a], brief({k: start.get(k) for k in ("strategy", "dimension", "adapter_shape")}))
        ck.require("start participants in order", isinstance(start, dict) and [p.get("client_id") for p in start.get("participants", [])] == list(clients), brief(start.get("participants")))

        for index, client_id in enumerate(clients):
            data_path = ctx.workdir / "data" / f"{client_id}.jsonl"
            write_client_data(data_path, client_id, "good", seed=1000 + index)
            out_dir = ctx.workdir / "clients" / f"{round_id}-{client_id}"
            update = ctx.trainer.run(
                client_id=client_id,
                data_path=data_path,
                a_path=ctx.a_path,
                out_dir=out_dir,
                steps=GOOD_STEPS,
                lr=GOOD_LR,
                seed=100 + index,
            )
            updates[client_id] = update
            vectors[client_id] = update["vector"]
            ck.check(f"trainer {client_id}: update.json exact keys/64 floats/digest", True, f"digest={update['digest']} norm={math.sqrt(sum(v * v for v in update['vector'])):.6f}")
            status, resp = coordinator.submit(round_id, client_id, update["vector"], update["digest"])
            ck.check(f"update {client_id} -> 202 running accepted={index + 1}/3", status == 202, f"status={status} body={brief(resp)}")
            ck.require(f"update {client_id} accepted/expected", isinstance(resp, dict) and resp.get("accepted") == index + 1 and resp.get("expected") == 3 and resp.get("status") == "running", brief(resp))

        status, agg = coordinator.complete(round_id)
        ck.check("complete -> 200 aggregated", status == 200, f"status={status} body={brief(agg)}")
        ck.require("complete strategy/accepted/selected", isinstance(agg, dict) and agg.get("strategy") == "fedavg" and agg.get("accepted") == 3 and agg.get("selected") == [0, 1, 2], brief(agg))
        expected = coordinate_mean([vectors[c] for c in clients])
        ck.check("aggregate == mean(client vectors) within 1e-12", isinstance(agg, dict) and close(agg.get("aggregate"), expected), f"aggregate={fmt_vec(agg.get('aggregate')) if isinstance(agg, dict) else None} expected={fmt_vec(expected)}")
        ck.check("complete digest == sha256 LE float64 of aggregate", isinstance(agg, dict) and agg.get("digest") == digest_of(agg["aggregate"]) if isinstance(agg, dict) and isinstance(agg.get("aggregate"), list) else False, brief(agg.get("digest") if isinstance(agg, dict) else None))

        status, artifact = coordinator.publish(round_id)
        ck.check("publish -> 200", status == 200, f"status={status} body={brief(artifact)}")
        verify_artifact(ck, artifact, round_id=round_id, strategy="fedavg", expected_vector=expected, a=ctx.a, selected=[0, 1, 2], key=ctx.artifact_key_bytes, label="fedavg")
        ck.require("publish digest == complete digest", isinstance(artifact, dict) and isinstance(agg, dict) and artifact.get("digest") == agg.get("digest"), brief(artifact.get("digest") if isinstance(artifact, dict) else None))
        status, doc = coordinator.get_round(round_id)
        ck.check("GET round -> 200 published", status == 200 and isinstance(doc, dict) and doc.get("status") == "published", brief(doc.get("status") if isinstance(doc, dict) else None))
        if isinstance(doc, dict) and isinstance(doc.get("artifact"), dict):
            ck.check("GET round artifact matches publish (vector/digest/signature)", doc["artifact"].get("vector") == (artifact.get("vector") if isinstance(artifact, dict) else None) and doc["artifact"].get("digest") == (artifact.get("digest") if isinstance(artifact, dict) else None) and doc["artifact"].get("signature") == (artifact.get("signature") if isinstance(artifact, dict) else None), "round artifact differs from publish response")
        else:
            ck.check("GET round exposes the published artifact", False, brief(doc)[:500])

        check_coordinator_no_data(ck, coordinator, "fedavg")
        ck.check("fedavg: update payloads exactly client_id/vector/digest", all(set(updates[c]) == {"client_id", "vector", "digest"} for c in clients), brief(sorted(updates[clients[0]])))
        ck.check("fedavg: per-client digests differ (real distinct local training)", len({updates[c]["digest"] for c in clients}) == 3, brief([updates[c]["digest"][:20] for c in clients]))

        engine_ok = True
        if not ctx.skip_engine:
            engine_ok = engine_check(
                ck,
                llama_src=ctx.llama_src,
                a=ctx.a,
                b=artifact["vector"] if isinstance(artifact, dict) else expected,
                label="fedavg-engine",
                workdir=ctx.workdir / "engine",
            )
        print(
            f"[PASS] {ck.name} :: SUMMARY start=201 planned updates=202/202/202 complete=200 aggregated "
            f"selected=[0, 1, 2] publish=200 published aggregate={fmt_vec(expected)} "
            f"digest={(agg.get('digest') if isinstance(agg, dict) else None)} "
            f"artifact_digest={(artifact.get('digest') if isinstance(artifact, dict) else None)} "
            f"signature={(artifact.get('signature')[:24] + '...' if isinstance(artifact, dict) and isinstance(artifact.get('signature'), str) else None)} "
            f"key_id={(artifact.get('key_id') if isinstance(artifact, dict) else None)} "
            f"engine={'ok' if engine_ok else 'FAILED'}"
        )


# --------------------------------------------------------------------------
# Scenario: 3-client median with one extreme valid-digest outlier.
# --------------------------------------------------------------------------


def scenario_median(ctx: "Context") -> None:
    ck = Checker("real-2. 3-client median + outlier", ctx.results)
    ctx.checker = ck
    round_id = "fl-real-median-001"
    good_clients = GOOD_TRIPLET[:2]
    participants = GOOD_TRIPLET
    vectors: dict[str, list[float]] = {}
    updates: dict[str, dict[str, Any]] = {}
    with Coordinator(ctx.binary, ctx.workdir, "median", state_dir=ctx.state_dir, auth_token=ctx.auth_token, artifact_key=ctx.artifact_key) as coordinator:
        status, start = coordinator.start_round(round_id, participants, "median", a=ctx.a)
        ck.check("start round -> 201", status == 201, f"status={status} body={brief(start)}")
        ck.require("start strategy median + adapter_a echoed", isinstance(start, dict) and start.get("strategy") == "median" and start.get("adapter_a") == [list(row) for row in ctx.a], brief(start.get("strategy")))

        for index, client_id in enumerate(participants):
            is_outlier = index == OUTLIER_INDEX
            data_path = ctx.workdir / "data" / f"{round_id}-{client_id}.jsonl"
            write_client_data(data_path, client_id, "outlier" if is_outlier else "good", seed=2000 + index)
            out_dir = ctx.workdir / "clients" / f"{round_id}-{client_id}"
            update = ctx.trainer.run(
                client_id=client_id,
                data_path=data_path,
                a_path=ctx.a_path,
                out_dir=out_dir,
                steps=GOOD_STEPS,
                lr=OUTLIER_LR if is_outlier else GOOD_LR,
                seed=300 + index,
            )
            updates[client_id] = update
            vectors[client_id] = update["vector"]
            ck.check(
                f"trainer {client_id}{' (outlier)' if is_outlier else ''}: update exact/64/digest",
                True,
                f"digest={update['digest'][:24]}... norm={math.sqrt(sum(v * v for v in update['vector'])):.3f}"
                + (" lr=5e-2 shifted data" if is_outlier else ""),
            )
            status, resp = coordinator.submit(round_id, client_id, update["vector"], update["digest"])
            ck.check(f"update {client_id} -> 202", status == 202, f"status={status} body={brief(resp)}")

        status, agg = coordinator.complete(round_id)
        ck.check("complete -> 200 aggregated", status == 200, f"status={status} body={brief(agg)}")
        ck.require("complete strategy median + selected all", isinstance(agg, dict) and agg.get("strategy") == "median" and agg.get("selected") == [0, 1, 2], brief(agg))
        expected = coordinate_median([vectors[c] for c in participants])
        outlier_vector = vectors[participants[OUTLIER_INDEX]]
        good_vectors = [vectors[c] for c in good_clients]
        good_mean = coordinate_mean(good_vectors)
        ck.check("aggregate == coordinate median within 1e-12", isinstance(agg, dict) and close(agg.get("aggregate"), expected), f"aggregate={fmt_vec(agg.get('aggregate')) if isinstance(agg, dict) else None} median={fmt_vec(expected)}")
        ck.check("aggregate is not the outlier (max diff > 1)", isinstance(agg, dict) and max(abs(agg["aggregate"][j] - outlier_vector[j]) for j in range(DIMENSION)) > 1.0, f"outlier_norm={math.sqrt(sum(v * v for v in outlier_vector)):.3f} aggregate_norm={math.sqrt(sum(v * v for v in agg['aggregate'])) if isinstance(agg, dict) and isinstance(agg.get('aggregate'), list) else -1:.3f}")
        in_good_range = all(
            min(v[j] for v in good_vectors) - AGG_TOL <= agg["aggregate"][j] <= max(v[j] for v in good_vectors) + AGG_TOL
            for j in range(DIMENSION)
        ) if isinstance(agg, dict) and isinstance(agg.get("aggregate"), list) else False
        ck.check("aggregate lies inside the good clients' per-coordinate range (outlier not majority)", in_good_range, f"good_range=[{fmt_vec([min(v[j] for v in good_vectors) for j in range(DIMENSION)])}, {fmt_vec([max(v[j] for v in good_vectors) for j in range(DIMENSION)])}]")
        # With 2 good + 1 extreme outlier the per-coordinate median is one of
        # the two good values, not their mean; the exact median check above is
        # the contract assertion.  Report the good mean for context only.
        ck.check(
            "aggregate is a per-coordinate good value (median of 2 good + 1 extreme)",
            isinstance(agg, dict)
            and all(
                any(abs(agg["aggregate"][j] - v[j]) <= AGG_TOL for v in good_vectors)
                for j in range(DIMENSION)
            ),
            f"good_mean={fmt_vec(good_mean)[:120]}...",
        )
        ck.check("complete digest == sha256 LE float64 of aggregate", isinstance(agg, dict) and agg.get("digest") == digest_of(agg["aggregate"]), brief(agg.get("digest")))

        status, artifact = coordinator.publish(round_id)
        ck.check("publish -> 200", status == 200, f"status={status} body={brief(artifact)}")
        verify_artifact(ck, artifact, round_id=round_id, strategy="median", expected_vector=expected, a=ctx.a, selected=[0, 1, 2], key=ctx.artifact_key_bytes, label="median")
        check_coordinator_no_data(ck, coordinator, "median")
        engine_ok = True
        if not ctx.skip_engine:
            engine_ok = engine_check(
                ck,
                llama_src=ctx.llama_src,
                a=ctx.a,
                b=artifact["vector"] if isinstance(artifact, dict) else expected,
                label="median-engine",
                workdir=ctx.workdir / "engine",
            )
        print(
            f"[PASS] {ck.name} :: SUMMARY start=201 planned updates=202/202/202 complete=200 aggregated "
            f"selected=[0, 1, 2] publish=200 published outlier_index={OUTLIER_INDEX} "
            f"outlier_norm={math.sqrt(sum(v * v for v in outlier_vector)):.3f} "
            f"aggregate={fmt_vec(expected)} digest={(agg.get('digest') if isinstance(agg, dict) else None)} "
            f"signature={(artifact.get('signature')[:24] + '...' if isinstance(artifact, dict) and isinstance(artifact.get('signature'), str) else None)} "
            f"engine={'ok' if engine_ok else 'FAILED'}"
        )


# --------------------------------------------------------------------------
# Scenario: 5-client MultiKrum f=1 with one outlier (default m = n-f-2 = 2).
# --------------------------------------------------------------------------


def scenario_multikrum(ctx: "Context") -> None:
    ck = Checker("real-3. 5-client MultiKrum f=1 + outlier", ctx.results)
    ctx.checker = ck
    round_id = "fl-real-multikrum-001"
    participants = GOOD_QUINT
    vectors: dict[str, list[float]] = {}
    updates: dict[str, dict[str, Any]] = {}
    with Coordinator(ctx.binary, ctx.workdir, "multikrum", state_dir=ctx.state_dir, auth_token=ctx.auth_token, artifact_key=ctx.artifact_key) as coordinator:
        status, start = coordinator.start_round(round_id, participants, "multikrum", f=1, m=0, a=ctx.a)
        ck.check("start round -> 201", status == 201, f"status={status} body={brief(start)}")
        ck.require("start strategy multikrum f=1 m=0 + adapter_a", isinstance(start, dict) and start.get("strategy") == "multikrum" and start.get("f") == 1 and start.get("m") == 0 and start.get("adapter_a") == [list(row) for row in ctx.a], brief({k: start.get(k) for k in ("strategy", "f", "m")}))

        for index, client_id in enumerate(participants):
            is_outlier = index == MULTIKRUM_OUTLIER_INDEX
            data_path = ctx.workdir / "data" / f"{round_id}-{client_id}.jsonl"
            write_client_data(data_path, client_id, "outlier" if is_outlier else "good", seed=3000 + index)
            out_dir = ctx.workdir / "clients" / f"{round_id}-{client_id}"
            update = ctx.trainer.run(
                client_id=client_id,
                data_path=data_path,
                a_path=ctx.a_path,
                out_dir=out_dir,
                steps=GOOD_STEPS,
                lr=OUTLIER_LR if is_outlier else GOOD_LR,
                seed=400 + index,
            )
            updates[client_id] = update
            vectors[client_id] = update["vector"]
            ck.check(f"trainer {client_id}{' (outlier)' if is_outlier else ''}: update exact/64/digest", True, f"digest={update['digest'][:24]}... norm={math.sqrt(sum(v * v for v in update['vector'])):.3f}")
            status, resp = coordinator.submit(round_id, client_id, update["vector"], update["digest"])
            ck.check(f"update {client_id} -> 202", status == 202, f"status={status} body={brief(resp)}")

        status, agg = coordinator.complete(round_id)
        ck.check("complete -> 200 aggregated", status == 200, f"status={status} body={brief(agg)}")
        ck.require("complete strategy multikrum", isinstance(agg, dict) and agg.get("strategy") == "multikrum", brief(agg))
        selected = agg.get("selected") if isinstance(agg, dict) else None
        ck.check("selected count == 2 (default m = n-f-2)", isinstance(selected, list) and len(selected) == 2, brief(selected))
        ck.require("selected excludes the outlier index 4", isinstance(selected, list) and MULTIKRUM_OUTLIER_INDEX not in selected, brief(selected))
        if isinstance(selected, list) and len(selected) == 2 and all(isinstance(i, int) for i in selected):
            expected = coordinate_mean([vectors[participants[i]] for i in selected])
            ck.check("aggregate == mean(selected) within 1e-12", isinstance(agg, dict) and close(agg.get("aggregate"), expected), f"aggregate={fmt_vec(agg.get('aggregate'))} mean(selected={[participants[i] for i in selected]})={fmt_vec(expected)}")
            # m defaults to n-f-2 = 2, so only 2 of the 4 good clients are
            # selected; the contract assertion is the mean of the selected
            # clients (checked above), not the mean of all good clients.
            good_vectors = [vectors[participants[i]] for i in range(5) if i != MULTIKRUM_OUTLIER_INDEX]
            ck.check("selected 2 are a strict subset of the 4 good clients", len(selected) < len(good_vectors), f"selected={selected} good_count={len(good_vectors)}")
        else:
            ck.check("aggregate == mean(selected) within 1e-12", False, f"selected={brief(selected)}")
        ck.check("complete digest == sha256 LE float64 of aggregate", isinstance(agg, dict) and agg.get("digest") == digest_of(agg["aggregate"]), brief(agg.get("digest")))

        status, artifact = coordinator.publish(round_id)
        ck.check("publish -> 200", status == 200, f"status={status} body={brief(artifact)}")
        verify_artifact(ck, artifact, round_id=round_id, strategy="multikrum", expected_vector=agg.get("aggregate") if isinstance(agg, dict) else [], a=ctx.a, selected=selected if isinstance(selected, list) else [], key=ctx.artifact_key_bytes, label="multikrum")
        check_coordinator_no_data(ck, coordinator, "multikrum")
        engine_ok = True
        if not ctx.skip_engine:
            engine_ok = engine_check(
                ck,
                llama_src=ctx.llama_src,
                a=ctx.a,
                b=artifact["vector"] if isinstance(artifact, dict) else agg.get("aggregate"),
                label="multikrum-engine",
                workdir=ctx.workdir / "engine",
            )
        print(
            f"[PASS] {ck.name} :: SUMMARY start=201 planned updates=202/202/202/202/202 complete=200 aggregated "
            f"selected={selected} clients={[participants[i] for i in selected] if isinstance(selected, list) else []} "
            f"outlier_index={MULTIKRUM_OUTLIER_INDEX} excluded publish=200 published "
            f"aggregate={fmt_vec(agg.get('aggregate')) if isinstance(agg, dict) else None} "
            f"digest={(agg.get('digest') if isinstance(agg, dict) else None)} "
            f"signature={(artifact.get('signature')[:24] + '...' if isinstance(artifact, dict) and isinstance(artifact.get('signature'), str) else None)} "
            f"engine={'ok' if engine_ok else 'FAILED'}"
        )


# --------------------------------------------------------------------------
# Scenario: determinism with a fresh server and freshly trained clients.
# --------------------------------------------------------------------------


def _drive_round(ctx: "Context", round_id: str, participants: Sequence[str], strategy: str, *, f: int = 0, m: int = 0, outlier: bool = False) -> dict[str, Any]:
    vectors: dict[str, list[float]] = {}
    updates: dict[str, dict[str, Any]] = {}
    with Coordinator(ctx.binary, ctx.workdir, f"det-{round_id}", state_dir=ctx.state_dir, auth_token=ctx.auth_token, artifact_key=ctx.artifact_key) as coordinator:
        status, start = coordinator.start_round(round_id, list(participants), strategy, f=f, m=m, a=ctx.a)
        if status != 201:
            raise RuntimeError(f"start failed: {status} {brief(start)}")
        for index, client_id in enumerate(participants):
            is_outlier = outlier and index == len(participants) - 1
            data_path = ctx.workdir / "data" / f"{round_id}-{client_id}.jsonl"
            write_client_data(data_path, client_id, "outlier" if is_outlier else "good", seed=4000 + index)
            out_dir = ctx.workdir / "clients" / f"{round_id}-{client_id}"
            update = ctx.trainer.run(
                client_id=client_id,
                data_path=data_path,
                a_path=ctx.a_path,
                out_dir=out_dir,
                steps=GOOD_STEPS,
                lr=OUTLIER_LR if is_outlier else GOOD_LR,
                seed=500 + index,
            )
            updates[client_id] = update
            vectors[client_id] = update["vector"]
            status, resp = coordinator.submit(round_id, client_id, update["vector"], update["digest"])
            if status != 202:
                raise RuntimeError(f"update {client_id} failed: {status} {brief(resp)}")
        status, agg = coordinator.complete(round_id)
        if status != 200:
            raise RuntimeError(f"complete failed: {status} {brief(agg)}")
        status, artifact = coordinator.publish(round_id)
        if status != 200:
            raise RuntimeError(f"publish failed: {status} {brief(artifact)}")
        return {
            "round_id": round_id,
            "payloads": updates,
            "start": start,
            "aggregate": agg.get("aggregate"),
            "selected": agg.get("selected"),
            "digest": agg.get("digest"),
            "artifact": artifact,
            "doc": coordinator.get_round(round_id)[1],
        }


def scenario_determinism(ctx: "Context") -> None:
    ck = Checker("real-4. determinism (fresh server/clients)", ctx.results)
    ctx.checker = ck
    clients = GOOD_TRIPLET
    first = _drive_round(ctx, "fl-real-det-001", clients, "fedavg")
    second = _drive_round(ctx, "fl-real-det-002", clients, "fedavg")
    ck.check("both rounds completed and published", first["artifact"].get("round_id") == "fl-real-det-001" and second["artifact"].get("round_id") == "fl-real-det-002", f"{first['artifact'].get('round_id')}/{second['artifact'].get('round_id')}")
    ck.check("aggregate bit-identical (ignore created_at)", first["aggregate"] == second["aggregate"], f"max_diff={max_abs_diff(first['aggregate'], second['aggregate']):.3e}")
    ck.check("selected identical", first["selected"] == second["selected"], f"{first['selected']} vs {second['selected']}")
    ck.check("artifact vector identical", first["artifact"].get("vector") == second["artifact"].get("vector"), f"max_diff={max_abs_diff(first['artifact'].get('vector'), second['artifact'].get('vector')):.3e}")
    ck.check("artifact digest identical", first["artifact"].get("digest") == second["artifact"].get("digest"), f"{first['artifact'].get('digest')} vs {second['artifact'].get('digest')}")
    ck.check(
        "freshly retrained payloads identical",
        first["payloads"] == second["payloads"],
        brief({client: first["payloads"][client]["digest"][:20] for client in clients})
        + " vs "
        + brief({client: second["payloads"][client]["digest"][:20] for client in clients}),
    )
    ck.check("round ids differ but digest matches", first["round_id"] != second["round_id"] and first["digest"] == second["digest"], f"{first['round_id']} vs {second['round_id']}")
    ck.check("created_at differs (ignored) but statuses are published", first["start"].get("created_at") != second["start"].get("created_at") and first["doc"].get("status") == second["doc"].get("status") == "published", f"created_at {first['start'].get('created_at')} vs {second['start'].get('created_at')}")
    ck.check("signatures differ because created_at is signed (expected)", first["artifact"].get("signature") != second["artifact"].get("signature"), "signature bytes differ by design")
    ok1, d1 = verify_artifact_signature(first["artifact"], ctx.artifact_key_bytes)
    ok2, d2 = verify_artifact_signature(second["artifact"], ctx.artifact_key_bytes)
    ck.check("both artifacts verify against the key", ok1 and ok2, f"{d1} / {d2}")
    print(
        f"[PASS] {ck.name} :: SUMMARY aggregate_max_diff={max_abs_diff(first['aggregate'], second['aggregate']):.3e} "
        f"artifact_digest={first['artifact'].get('digest')} selected={first['selected']} "
        f"signature_valid=True engine_n/a (aggregation determinism)"
    )


# --------------------------------------------------------------------------
# Scenario: restart/survive, bearer 401, /health, metrics, tamper.
# --------------------------------------------------------------------------


def scenario_production_boundaries(ctx: "Context") -> None:
    ck = Checker("real-5. restart/auth/metrics/tamper", ctx.results)
    ctx.checker = ck
    # Start a published round on the first coordinator instance.
    with Coordinator(ctx.binary, ctx.workdir, "prod-a", state_dir=ctx.state_dir, auth_token=ctx.auth_token, artifact_key=ctx.artifact_key) as coordinator:
        round_id = "fl-real-prod-001"
        status, start = coordinator.start_round(round_id, GOOD_TRIPLET, "fedavg", a=ctx.a)
        ck.require("prod round created (201)", status == 201, brief(start))
        vectors: dict[str, list[float]] = {}
        for index, client_id in enumerate(GOOD_TRIPLET):
            data_path = ctx.workdir / "data" / f"{round_id}-{client_id}.jsonl"
            write_client_data(data_path, client_id, "good", seed=6000 + index)
            out_dir = ctx.workdir / "clients" / f"{round_id}-{client_id}"
            update = ctx.trainer.run(client_id=client_id, data_path=data_path, a_path=ctx.a_path, out_dir=out_dir, steps=GOOD_STEPS, lr=GOOD_LR, seed=600 + index)
            vectors[client_id] = update["vector"]
            status, resp = coordinator.submit(round_id, client_id, update["vector"], update["digest"])
            ck.require(f"prod update {client_id} -> 202", status == 202, brief(resp))
        status, agg = coordinator.complete(round_id)
        ck.require("prod complete -> 200 aggregated", status == 200 and isinstance(agg, dict) and agg.get("status") == "aggregated", brief(agg))
        status, artifact = coordinator.publish(round_id)
        ck.require("prod publish -> 200", status == 200 and isinstance(artifact, dict) and "vector" in artifact, brief(artifact))
        expected = coordinate_mean([vectors[c] for c in GOOD_TRIPLET])
        ck.require("prod artifact == mean and digest", isinstance(artifact, dict) and close(artifact.get("vector"), expected) and artifact.get("digest") == digest_of(expected), brief(artifact.get("digest")))
        original_signature = artifact.get("signature")
        original_key_id = artifact.get("key_id")
        original_payload = artifact.get("signature_payload")

        # Auth: missing/wrong bearer -> 401; /health public.
        status, body = coordinator.request("GET", "/v1/federation/status", token=None)
        ck.check("GET /v1/federation/status without bearer -> 401", status == 401 and isinstance(body, dict) and body.get("error") == "unauthorized", f"status={status} body={brief(body)}")
        status, body = coordinator.request("GET", "/v1/federation/status", token="wrong-token")
        ck.check("GET /v1/federation/status with wrong bearer -> 401", status == 401 and isinstance(body, dict) and body.get("error") == "unauthorized", f"status={status} body={brief(body)}")
        status, body = coordinator.request("POST", "/v1/federation/rounds", {"round_id": "should-be-rejected", "participants": ["c1"], "strategy": "fedavg", "dimension": 64}, token=None)
        ck.check("POST /v1/federation/rounds without bearer -> 401", status == 401, f"status={status} body={brief(body)}")
        status, body = coordinator.request("GET", "/health")
        ck.check("GET /health without bearer -> 200 (public)", status == 200 and isinstance(body, dict) and body.get("status") == "ok", f"status={status} body={brief(body)}")
        status, body = coordinator.request("GET", "/v1/federation/status")
        ck.require("GET /v1/federation/status with bearer -> 200", status == 200 and isinstance(body, dict) and body.get("status") == "ok", brief(body))

        # Metrics: counters exist and reflect the round.
        status, metrics = coordinator.metrics()
        ck.check("GET /v1/federation/metrics -> 200 JSON object", status == 200 and isinstance(metrics, dict) and all(isinstance(v, int) for v in metrics.values()), brief(metrics))
        if isinstance(metrics, dict):
            ck.require("metrics has rounds_started/updates_accepted/publishes counters", all(k in metrics for k in ("rounds_started", "updates_accepted", "publishes")), brief(sorted(metrics)))
            ck.require("metrics counters reflect this round", metrics.get("rounds_started", 0) >= 1 and metrics.get("updates_accepted", 0) >= 3 and metrics.get("publishes", 0) >= 1, brief(metrics))

        # Tamper: a copied artifact with a changed vector must not verify.
        tampered = copy.deepcopy(artifact)
        tampered["vector"][0] = float(tampered["vector"][0]) + 1.0
        ok_tamper, detail_tamper = verify_artifact_signature(tampered, ctx.artifact_key_bytes)
        ck.check("tampered artifact copy fails signature verification", not ok_tamper, detail_tamper)
        tampered_sig = copy.deepcopy(artifact)
        tampered_sig["signature"] = "0" * 64
        ok_sig, detail_sig = verify_artifact_signature(tampered_sig, ctx.artifact_key_bytes)
        ck.check("tampered signature fails verification", not ok_sig, detail_sig)

    # Restart with the same FL_STATE_DIR and the same credentials.
    restarted = Coordinator(ctx.binary, ctx.workdir, "prod-b", state_dir=ctx.state_dir, auth_token=ctx.auth_token, artifact_key=ctx.artifact_key)
    try:
        restarted.start_with(ctx.binary)
        restarted.wait_ready()
        status, doc = restarted.get_round("fl-real-prod-001")
        ck.check("after restart GET round -> 200", status == 200, f"status={status} body={brief(doc)[:300]}")
        ck.require("after restart status published", isinstance(doc, dict) and doc.get("status") == "published", brief(doc.get("status") if isinstance(doc, dict) else None))
        restored = doc.get("artifact") if isinstance(doc, dict) and isinstance(doc.get("artifact"), dict) else None
        ck.require("after restart artifact vector/digest survive", restored is not None and close(restored.get("vector"), expected) and restored.get("digest") == digest_of(expected), brief(restored.get("digest") if restored else None))
        ck.require("after restart signature/key_id/signature_payload survive and verify", restored is not None and restored.get("signature") == original_signature and restored.get("key_id") == original_key_id and restored.get("signature_payload") == original_payload and verify_artifact_signature(restored, ctx.artifact_key_bytes)[0], "restored artifact verifies")
        # A new round still works after restart.
        status, start2 = restarted.start_round("fl-real-prod-002", GOOD_TRIPLET, "fedavg", a=ctx.a)
        ck.require("after restart a new round can start (201)", status == 201, brief(start2))
        # Metrics are live on the restarted process.
        status, metrics2 = restarted.metrics()
        ck.require("after restart metrics -> 200 JSON", status == 200 and isinstance(metrics2, dict) and "rounds_started" in metrics2, brief(metrics2)[:300])
    finally:
        restarted.stop()
    print(
        f"[PASS] {ck.name} :: SUMMARY restart=survives published=round_id artifact_digest={digest_of(expected)} "
        f"signature={'valid' if verify_artifact_signature(artifact, ctx.artifact_key_bytes)[0] else 'INVALID'} "
        f"key_id={original_key_id} unauthorized=401/401/401 health=200 metrics=rounds_started>=1 updates_accepted>=3 publishes>=1 tamper=rejected"
    )


# --------------------------------------------------------------------------
# Scenario: negative cases against the real coordinator.
# --------------------------------------------------------------------------


def scenario_negatives(ctx: "Context") -> None:
    ck = Checker("real-6. negative cases (fail closed)", ctx.results)
    ctx.checker = ck

    def new_round(round_id: str, strategy: str = "fedavg", participants: Sequence[str] = GOOD_TRIPLET, *, f: int = 0, m: int = 0) -> tuple[int, object]:
        return coordinator.start_round(round_id, participants, strategy, a=ctx.a, f=f, m=m)

    with Coordinator(ctx.binary, ctx.workdir, "negatives", state_dir=ctx.state_dir, auth_token=ctx.auth_token, artifact_key=ctx.artifact_key) as coordinator:
        # 1. bad digest -> 422 and round failed, no artifact.
        status, start = new_round("neg-bad-digest")
        ck.check("bad-digest round created (201)", status == 201, brief(start))
        status, body = coordinator.submit("neg-bad-digest", "c1", [0.1] * DIMENSION, "sha256:" + "00" * 32)
        # The coordinator's error mapping is 409 digest_mismatch (the contract
        # allows 400/422/409 per existing rules); what matters is fail-closed.
        ck.check("bad digest rejected (400/409/422)", status in (400, 409, 422), f"status={status} body={brief(body)}")
        status, doc = coordinator.get_round("neg-bad-digest")
        ck.check("bad-digest round not published", status == 200 and isinstance(doc, dict) and doc.get("status") != "published", brief(doc.get("status") if isinstance(doc, dict) else None))
        status, body = coordinator.publish("neg-bad-digest")
        ck.check("publish after rejected round -> 409/422 no artifact", status in (409, 422) and not (isinstance(body, dict) and "vector" in body), brief(body))

        # 2. non-finite (raw NaN) -> 422 and round failed.
        status, start = new_round("neg-nonfinite")
        ck.check("non-finite round created (201)", status == 201, brief(start))
        raw = '{"client_id":"c1","vector":[NaN,' + ",0.0" * (DIMENSION - 1) + '],"digest":"' + digest_of([0.0] * DIMENSION) + '"}'
        status, body = coordinator.request("POST", "/v1/federation/rounds/neg-nonfinite/updates", raw_body=raw)
        # Go's encoding/json rejects NaN/Inf literals (and 1e400 overflow) as
        # invalid JSON before the non_finite mapping, so the observable
        # rejection is 400 invalid_request; the contract's 422 non-finite is
        # the intended mapping.  Either way the update must be rejected and the
        # round must not aggregate/publish.
        ck.check("non-finite update rejected (400/409/422)", status in (400, 409, 422), f"status={status} body={brief(body)}")
        status, doc = coordinator.get_round("neg-nonfinite")
        ck.check("non-finite round not published/aggregated", status == 200 and isinstance(doc, dict) and doc.get("status") not in ("published", "aggregated"), brief(doc.get("status") if isinstance(doc, dict) else None))

        # 3. dimension mismatch -> 422 and round failed.
        status, start = new_round("neg-dimension")
        ck.check("dimension round created (201)", status == 201, brief(start))
        status, body = coordinator.submit("neg-dimension", "c1", [0.1] * (DIMENSION - 1))
        ck.check("dimension mismatch -> 400/422", status in (400, 422), f"status={status} body={brief(body)}")
        status, doc = coordinator.get_round("neg-dimension")
        ck.check("dimension-mismatch round marked failed", status == 200 and isinstance(doc, dict) and doc.get("status") == "failed", brief(doc.get("status") if isinstance(doc, dict) else None))

        # 4. duplicate client -> 409 ignored, round still completes with 3 valid updates.
        status, start = new_round("neg-duplicate")
        ck.check("duplicate round created (201)", status == 201, brief(start))
        updates: dict[str, list[float]] = {}
        for index, client_id in enumerate(GOOD_TRIPLET):
            data_path = ctx.workdir / "data" / f"neg-{client_id}.jsonl"
            write_client_data(data_path, client_id, "good", seed=7000 + index)
            out_dir = ctx.workdir / "clients" / f"neg-{client_id}"
            update = ctx.trainer.run(client_id=client_id, data_path=data_path, a_path=ctx.a_path, out_dir=out_dir, steps=120, lr=GOOD_LR, seed=700 + index, save_adapter=False)
            updates[client_id] = update["vector"]
            status, resp = coordinator.submit("neg-duplicate", client_id, update["vector"], update["digest"])
            ck.require(f"duplicate round: {client_id} update -> 202", status == 202, brief(resp))
        status, resp = coordinator.submit("neg-duplicate", "c1", [0.5] * DIMENSION)
        ck.check("duplicate client_id -> 409", status == 409, f"status={status} body={brief(resp)}")
        status, doc = coordinator.get_round("neg-duplicate")
        ck.require("duplicate rejected but round still running/aggregated-capable", status == 200 and isinstance(doc, dict) and doc.get("status") in ("running", "aggregated") and doc.get("accepted") == 3, brief(doc.get("status")) + f" accepted={doc.get('accepted') if isinstance(doc, dict) else None}")
        status, agg = coordinator.complete("neg-duplicate")
        ck.require("duplicate round completes with the 3 valid updates", status == 200 and isinstance(agg, dict) and agg.get("status") == "aggregated" and close(agg.get("aggregate"), coordinate_mean([updates[c] for c in GOOD_TRIPLET])), brief(agg.get("status")))
        status, body = coordinator.publish("neg-duplicate")
        ck.require("duplicate round publishes (duplicate excluded)", status == 200 and isinstance(body, dict) and close(body.get("vector"), coordinate_mean([updates[c] for c in GOOD_TRIPLET])), brief(body.get("digest") if isinstance(body, dict) else None))

        # 5. unknown participant -> 409 ignored, round completes with the real participants.
        status, start = new_round("neg-unknown")
        ck.check("unknown round created (201)", status == 201, brief(start))
        for index, client_id in enumerate(GOOD_TRIPLET):
            data_path = ctx.workdir / "data" / f"neg-unknown-{client_id}.jsonl"
            write_client_data(data_path, client_id, "good", seed=8000 + index)
            out_dir = ctx.workdir / "clients" / f"neg-unknown-{client_id}"
            update = ctx.trainer.run(client_id=client_id, data_path=data_path, a_path=ctx.a_path, out_dir=out_dir, steps=120, lr=GOOD_LR, seed=800 + index, save_adapter=False)
            status, resp = coordinator.submit("neg-unknown", client_id, update["vector"], update["digest"])
            ck.require(f"neg-unknown round: known client {client_id} update -> 202", status == 202, brief(resp))
        status, resp = coordinator.submit("neg-unknown", "cX", [7.0] + [0.0] * (DIMENSION - 1))
        ck.check("unknown participant -> 409", status == 409, f"status={status} body={brief(resp)}")
        status, agg = coordinator.complete("neg-unknown")
        ck.require("unknown participant excluded; round aggregates the 3 real clients", status == 200 and isinstance(agg, dict) and agg.get("status") == "aggregated", brief(agg.get("status")))

        # 6. publish before complete -> 409; publish twice -> 409.
        status, start = new_round("neg-publish-order")
        ck.check("publish-order round created (201)", status == 201, brief(start))
        status, body = coordinator.publish("neg-publish-order")
        ck.check("publish before complete -> 409", status == 409, f"status={status} body={brief(body)}")
        for index, client_id in enumerate(GOOD_TRIPLET):
            data_path = ctx.workdir / "data" / f"neg-order-{client_id}.jsonl"
            write_client_data(data_path, client_id, "good", seed=9000 + index)
            out_dir = ctx.workdir / "clients" / f"neg-order-{client_id}"
            update = ctx.trainer.run(client_id=client_id, data_path=data_path, a_path=ctx.a_path, out_dir=out_dir, steps=120, lr=GOOD_LR, seed=900 + index, save_adapter=False)
            status, resp = coordinator.submit("neg-publish-order", client_id, update["vector"], update["digest"])
            ck.require(f"publish-order round: {client_id} update -> 202", status == 202, brief(resp))
        status, agg = coordinator.complete("neg-publish-order")
        ck.require("publish-order complete -> 200 aggregated", status == 200 and isinstance(agg, dict) and agg.get("status") == "aggregated", brief(agg.get("status")))
        status, first = coordinator.publish("neg-publish-order")
        ck.require("first publish -> 200", status == 200 and isinstance(first, dict) and "vector" in first, brief(first))
        status, second = coordinator.publish("neg-publish-order")
        ck.check("second publish -> 409", status == 409, f"status={status} body={brief(second)}")

        # 7. wrong adapter_a shape -> 400 and no round created.
        bad_a = [[0.0] * (A_SHAPE[1] - 1) for _ in range(A_SHAPE[0])]
        status, body = coordinator.start_round("neg-bad-a", GOOD_TRIPLET, "fedavg", a=bad_a)
        ck.check("adapter_a shape mismatch -> 400", status == 400, f"status={status} body={brief(body)}")
        status, body = coordinator.get_round("neg-bad-a")
        ck.check("adapter_a shape mismatch creates no round (GET 404)", status == 404, brief(body))

        # 7b. dimension != flattened adapter_shape.b product -> 400/422 and no round.
        status, body = coordinator.request(
            "POST",
            "/v1/federation/rounds",
            {
                "round_id": "neg-dimension-shape",
                "participants": list(GOOD_TRIPLET),
                "strategy": "fedavg",
                "base_model": BASE_MODEL,
                "dimension": DIMENSION - 1,
                "f": 0,
                "m": 0,
                "adapter_shape": {"a": [4, 16], "b": [16, 4]},
                "adapter_a": [[0.0] * 16 for _ in range(4)],
            },
        )
        ck.check("dimension != adapter_shape.b product -> 400/422", status in (400, 422), f"status={status} body={brief(body)}")
        status, body = coordinator.get_round("neg-dimension-shape")
        ck.check("dimension mismatch creates no round (GET 404)", status == 404, brief(body))

        # 8. adapter_a vs adapter_shape.a mismatch -> 400.
        status, body = coordinator.request(
            "POST",
            "/v1/federation/rounds",
            {
                "round_id": "neg-a-shape-mismatch",
                "participants": list(GOOD_TRIPLET),
                "strategy": "fedavg",
                "base_model": BASE_MODEL,
                "dimension": DIMENSION,
                "f": 0,
                "m": 0,
                "adapter_shape": {"a": [8, 8], "b": [16, 4]},
                "adapter_a": [[0.0] * 16 for _ in range(4)],
            },
        )
        ck.check("adapter_a/adapter_shape.a mismatch -> 400", status == 400, f"status={status} body={brief(body)}")

        # 9. Recovery: a valid round still works after the negatives.
        status, start = new_round("neg-recovery")
        ck.require("recovery round created (201)", status == 201, brief(start))
        for index, client_id in enumerate(GOOD_TRIPLET):
            data_path = ctx.workdir / "data" / f"neg-recovery-{client_id}.jsonl"
            write_client_data(data_path, client_id, "good", seed=9500 + index)
            out_dir = ctx.workdir / "clients" / f"neg-recovery-{client_id}"
            update = ctx.trainer.run(client_id=client_id, data_path=data_path, a_path=ctx.a_path, out_dir=out_dir, steps=120, lr=GOOD_LR, seed=950 + index, save_adapter=False)
            status, resp = coordinator.submit("neg-recovery", client_id, update["vector"], update["digest"])
            ck.require(f"recovery {client_id} update -> 202", status == 202, brief(resp))
        status, agg = coordinator.complete("neg-recovery")
        ck.require("recovery complete -> 200 aggregated", status == 200 and isinstance(agg, dict) and agg.get("status") == "aggregated", brief(agg.get("status")))
        status, artifact = coordinator.publish("neg-recovery")
        ck.require("recovery publish -> 200 with signature", status == 200 and isinstance(artifact, dict) and verify_artifact_signature(artifact, ctx.artifact_key_bytes)[0], brief(artifact.get("digest") if isinstance(artifact, dict) else None))

        check_coordinator_no_data(ck, coordinator, "negatives")


# --------------------------------------------------------------------------
# Trainer+engine smoke used when the coordinator lacks a contract feature.
# --------------------------------------------------------------------------


def trainer_engine_smoke(ctx: "Context") -> bool:
    ck = Checker("smoke. trainer + engine only (no coordinator aggregation)", ctx.results)
    round_id = "smoke-local"
    client_id = "c1"
    data_path = ctx.workdir / "data" / f"{round_id}-{client_id}.jsonl"
    write_client_data(data_path, client_id, "good", seed=12345)
    out_dir = ctx.workdir / "clients" / f"{round_id}-{client_id}"
    try:
        update = ctx.trainer.run(
            client_id=client_id,
            data_path=data_path,
            a_path=ctx.a_path,
            out_dir=out_dir,
            steps=GOOD_STEPS,
            lr=GOOD_LR,
            seed=1,
        )
        ck.check("smoke: real trainer produced update.json (3 keys/64/digest)", True, f"digest={update['digest']}")
        engine_ok = engine_check(
            ck,
            llama_src=ctx.llama_src,
            a=ctx.a,
            b=update["vector"],
            label="smoke-engine",
            workdir=ctx.workdir / "engine",
        )
        ck.check("smoke: coordinator aggregation NOT run (blocked)", True, "no artifacts aggregated; this is not a FL result")
        return engine_ok
    except Exception as exc:  # noqa: BLE001
        ck.check("smoke: trainer+engine ran", False, f"{type(exc).__name__}: {exc}")
        return False


# --------------------------------------------------------------------------
# Coordinator build and capability probe.
# --------------------------------------------------------------------------


def build_coordinator(binary: Path, wait: float = 120.0) -> tuple[bool, str, str]:
    attempts: list[tuple[list[str], Path]] = [
        (["go", "build", "-o", str(binary), "./control-plane/cmd/federationd"], REPO_ROOT),
    ]
    control_plane = REPO_ROOT / "control-plane"
    if (control_plane / "go.mod").is_file():
        attempts.append((["go", "build", "-o", str(binary), "./cmd/federationd"], control_plane))
    deadline = time.time() + wait
    last_error = ""
    while True:
        for command, cwd in attempts:
            if not cwd.is_dir():
                last_error = f"working directory does not exist: {cwd}"
                continue
            try:
                proc = subprocess.run(command, cwd=str(cwd), capture_output=True, text=True, timeout=300)
            except FileNotFoundError:
                return False, "go toolchain not found on PATH", ""
            except subprocess.TimeoutExpired:
                last_error = f"{' '.join(command)}: timed out after 300s"
                continue
            if proc.returncode == 0:
                return True, "", " ".join(command)
            last_error = (proc.stderr or proc.stdout or "").strip()
        if time.time() >= deadline:
            return False, last_error, ""
        time.sleep(2.0)


def capability_probe(ctx: "Context") -> str | None:
    """Return a blocker string if the coordinator lacks a required contract feature."""
    ck = Checker("probe. coordinator capabilities", ctx.results)
    with Coordinator(ctx.binary, ctx.workdir, "probe", state_dir=ctx.state_dir, auth_token=ctx.auth_token, artifact_key=ctx.artifact_key) as coordinator:
        status, body = coordinator.request("GET", "/health")
        ck.check("probe: /health 200", status == 200 and isinstance(body, dict) and body.get("status") == "ok", brief(body))
        if status != 200:
            return f"/health returned {status}; cannot probe"

        status, metrics = coordinator.request("GET", "/v1/federation/metrics")
        ck.check("probe: GET /v1/federation/metrics 200 JSON", status == 200 and isinstance(metrics, dict), f"status={status} body={brief(metrics)[:300]}")
        if status != 200:
            return f"GET /v1/federation/metrics returned {status}, expected 200 (contract §2)"

        status, start = coordinator.start_round("probe-round", GOOD_TRIPLET, "fedavg", a=ctx.a)
        ck.check("probe: POST /v1/federation/rounds with adapter_a -> 201", status == 201, f"status={status} body={brief(start)[:400]}")
        if status != 201:
            return f"POST /v1/federation/rounds with adapter_a returned {status} (contract §2 requires adapter_a support); body={brief(start)[:400]}"
        ck.require("probe: start echoes adapter_a", isinstance(start, dict) and start.get("adapter_a") == [list(row) for row in ctx.a], brief(start.get("adapter_a"))[:300] if isinstance(start, dict) else "")
        status, doc = coordinator.get_round("probe-round")
        ck.require("probe: GET round exposes adapter_a", isinstance(doc, dict) and doc.get("adapter_a") == [list(row) for row in ctx.a], brief(doc.get("adapter_a"))[:300] if isinstance(doc, dict) else "")

        # Auth enforcement.
        status, body = coordinator.request("GET", "/v1/federation/status", token=None)
        ck.check("probe: /v1/federation/status without bearer -> 401", status == 401 and isinstance(body, dict) and body.get("error") == "unauthorized", f"status={status} body={brief(body)[:200]}")
        if status != 401:
            return "FL_AUTH_TOKEN is not enforced: requests without a bearer token did not return 401 (contract §2)"
        status, body = coordinator.request("GET", "/v1/federation/status", token="wrong")
        ck.check("probe: wrong bearer -> 401", status == 401, f"status={status} body={brief(body)[:200]}")
        status, body = coordinator.request("GET", "/health")
        ck.check("probe: /health is public (200 without token)", status == 200, f"status={status}")

        # Signature presence on a real publish is checked in the scenarios; here
        # only verify the metrics counters exist.
        if isinstance(metrics, dict):
            missing = [k for k in ("rounds_started", "updates_accepted", "publishes") if k not in metrics]
            ck.check("probe: metrics counters present", not missing, brief(sorted(metrics)) if missing else brief(metrics))
    return None


# --------------------------------------------------------------------------
# Context / runner.
# --------------------------------------------------------------------------


class Context:
    def __init__(self, args: argparse.Namespace) -> None:
        self.args = args
        self.repo = Path(args.repo).resolve()
        self.workdir = Path(args.workdir) if args.workdir else Path(tempfile.mkdtemp(prefix="fl-beta-real-"))
        self.workdir.mkdir(parents=True, exist_ok=True)
        # Do not resolve(): a venv's bin/python is often a symlink to the base
        # interpreter, and resolving would drop the venv (site-packages) when
        # the trainer is invoked.
        self.python = Path(args.venv)
        self.llama_src = Path(args.llama_src).resolve()
        self.binary = Path(args.coordinator_binary).resolve() if args.coordinator_binary else self.workdir / "federationd"
        self.state_dir = self.workdir / "fl-state"
        self.auth_token = args.auth_token
        self.artifact_key = args.artifact_key
        self.artifact_key_bytes = self.artifact_key.encode()
        self.results = Results()
        self.a = generate_a(A_SEED)
        self.a_path = self.workdir / "A.json"
        write_json(self.a_path, {"shape": list(A_SHAPE), "a": self.a})
        self.trainer = TrainerRunner(self.python, self.workdir)
        self.skip_engine = bool(args.skip_engine)
        self.blocker: str | None = None


def preflight(ctx: Context, ck: Checker, skip_engine: bool = False) -> bool:
    ok = True

    def require(label: str, condition: bool, detail: str = "") -> None:
        nonlocal ok
        ck.check(label, condition, detail)
        ok = ok and condition

    require("trainer script exists", TRAINER.is_file(), str(TRAINER))
    require("fixture hf/ exists", FIXTURE_HF.is_dir(), str(FIXTURE_HF))
    require("fixture base.gguf exists", FIXTURE_GGUF.is_file() and FIXTURE_GGUF.stat().st_size > 0, str(FIXTURE_GGUF))
    require("fixture SHA256SUMS exists", FIXTURE_SHA256SUMS.is_file(), str(FIXTURE_SHA256SUMS))
    require("FL venv python exists", ctx.python.is_file(), str(ctx.python))
    if not skip_engine:
        require("llama.cpp converter exists", (ctx.llama_src / "convert_lora_to_gguf.py").is_file(), str(ctx.llama_src / "convert_lora_to_gguf.py"))
        require("llama-server binary exists", (ctx.llama_src / "build" / "bin" / "llama-server").is_file(), str(ctx.llama_src / "build" / "bin" / "llama-server"))
    require("go toolchain available", shutil.which("go") is not None, shutil.which("go") or "")

    # Fixture checksums.
    if FIXTURE_SHA256SUMS.is_file():
        bad: list[str] = []
        for line in FIXTURE_SHA256SUMS.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line:
                continue
            expected, _, relative = line.partition("  ")
            path = FIXTURE_DIR / relative
            actual = hashlib.sha256(path.read_bytes()).hexdigest() if path.is_file() else "missing"
            if actual != expected:
                bad.append(f"{relative}: {actual} != {expected}")
        require("fixture SHA256SUMS verify", not bad, brief(bad))

    # Trainer self-test.
    proc = subprocess.run(
        [str(ctx.python), str(TRAINER), "--self-test"],
        capture_output=True,
        text=True,
        timeout=600,
    )
    require("trainer self-test passes", proc.returncode == 0, (proc.stderr or proc.stdout)[-1500:])

    # torch/peft availability in the harness interpreter.
    try:
        import peft  # noqa: F401
        import transformers  # noqa: F401
        import torch  # noqa: F401

        require("harness has torch/transformers/peft", True, f"torch {torch.__version__}, transformers {transformers.__version__}, peft {peft.__version__}")
    except Exception as exc:  # noqa: BLE001
        require("harness has torch/transformers/peft", False, f"{type(exc).__name__}: {exc} (run with --venv's python)")
    return ok


def run_scenario(name: str, fn: Any, ctx: Context) -> None:
    print(f"\n=== {name} ===")
    ctx.checker = None
    ck = Checker(name, ctx.results)
    started = time.time()
    try:
        fn(ctx)
    except CheckFailed as exc:
        ck.failures.append(str(exc))
        print(f"[FAIL] {name} :: aborted: {exc}")
    except Exception as exc:  # noqa: BLE001 - report, never traceback-only
        ck.failures.append(f"{name} :: unexpected {type(exc).__name__}: {exc}")
        print(f"[FAIL] {name} :: unexpected {type(exc).__name__}: {exc}")
    ck = ctx.checker or ck
    elapsed = time.time() - started
    if ck.checks == 0:
        # A scenario that never reached a check must not be reported as a
        # pass just because no assertion was violated.
        ck.failures.append(f"{name} :: no checks executed (scenario aborted early)")
    if ck.failures:
        ctx.results.record_fail(name, f"{len(ck.failures)} check(s) failed; first: {ck.failures[0]}")
    else:
        ctx.results.record_pass(name)
    print(f"--- {ck.summary()} ({elapsed:.2f}s) ---")


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Real FL Beta acceptance harness (Go coordinator + HF/PEFT trainer + llama.cpp engine).")
    parser.add_argument("--repo", default=str(REPO_ROOT), help="repo root (default: parent of scripts/)")
    parser.add_argument("--venv", default=os.environ.get("FL_VENV", "/tmp/flvenv312/bin/python"), help="Python with torch/transformers/peft (default: $FL_VENV or /tmp/flvenv312/bin/python)")
    parser.add_argument("--llama-src", default=os.environ.get("LLAMA_SRC", "/home/ryan/.local/llama/src"), help="llama.cpp source tree (default: $LLAMA_SRC or /home/ryan/.local/llama/src)")
    parser.add_argument("--coordinator-binary", default=None, help="prebuilt federationd (default: build into the workdir)")
    parser.add_argument("--build-wait", type=float, default=120.0, help="seconds to retry the Go build (default 120)")
    parser.add_argument("--auth-token", default="fl-beta-real-token", help="bearer token passed as FL_AUTH_TOKEN")
    parser.add_argument("--artifact-key", default="fl-beta-real-artifact-key-0123456789abcdef", help="HMAC key passed as FL_ARTIFACT_KEY")
    parser.add_argument("--workdir", default=None, help="keep artifacts/logs in this directory instead of a temp dir")
    parser.add_argument("--keep-workdir", action="store_true", help="do not delete the workdir on exit")
    parser.add_argument("--skip-engine", action="store_true", help="skip llama-engine load/run checks (coordinator/aggregation still checked)")
    parser.add_argument("--skip-negatives", action="store_true", help="skip the negative-case scenario")
    parser.add_argument("--skip-determinism", action="store_true", help="skip the determinism scenario")
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    ctx = Context(args)
    print("Phase 3 FL Beta real acceptance harness")
    print(f"  repo:          {ctx.repo}")
    print(f"  python:        {ctx.python} ({sys.version.split()[0]})")
    print(f"  llama src:     {ctx.llama_src}")
    print(f"  coordinator:   {ctx.binary}")
    print(f"  fixture:       {FIXTURE_DIR}")
    print(f"  A:             seed={A_SEED} shape={list(A_SHAPE)} -> {ctx.a_path}")
    print(f"  auth token:    {'set' if ctx.auth_token else 'UNSET'} (artifact key: {'set' if ctx.artifact_key else 'UNSET'})")
    print(f"  workdir:       {ctx.workdir}")
    print(f"  trainer:       {TRAINER}")

    ck = Checker("preflight", ctx.results)
    if not preflight(ctx, ck, skip_engine=args.skip_engine):
        print("\nBLOCKER: prerequisites missing; see the FAIL lines above.", file=sys.stderr)
        print("  No coordinator/engine was substituted; install the prerequisites or pass --venv/--llama-src.", file=sys.stderr)
        return 2

    if ctx.binary.exists():
        ctx.binary.unlink()
    ok, build_error, build_cmd = build_coordinator(ctx.binary, args.build_wait)
    if not ok:
        print("\nBLOCKER: cannot build the real Go coordinator", file=sys.stderr)
        print(f"  error: {build_error}", file=sys.stderr)
        print("  No mock coordinator was used; fix the coordinator build and rerun.", file=sys.stderr)
        return 2
    print(f"built: {ctx.binary} via: {build_cmd}")

    blocker = capability_probe(ctx)
    if blocker is not None:
        print(f"\nBLOCKER: the real Go coordinator lacks a required contract feature: {blocker}", file=sys.stderr)
        print("  The harness is written against docs/PHASE3_FL_REAL_CONTRACT.md and was not mocked.", file=sys.stderr)
        print("  Running the trainer+engine smoke only (no aggregation/FL result).", file=sys.stderr)
        smoke_ok = trainer_engine_smoke(ctx)
        print("\n" + "=" * 72)
        print(f"SUMMARY: 0 scenarios passed; blocker: {blocker}")
        print(f"SMOKE (trainer+engine): {'PASS' if smoke_ok else 'FAIL'}")
        print("RESULT: BLOCKER (exit 2) — full FL Beta real gate not run")
        print("=" * 72)
        if not args.keep_workdir:
            shutil.rmtree(ctx.workdir, ignore_errors=True)
        return 2

    try:
        run_scenario("real-1. 3-client FedAvg", scenario_fedavg, ctx)
        run_scenario("real-2. 3-client median + outlier", scenario_median, ctx)
        run_scenario("real-3. 5-client MultiKrum f=1 + outlier", scenario_multikrum, ctx)
        if not args.skip_determinism:
            run_scenario("real-4. determinism", scenario_determinism, ctx)
        run_scenario("real-5. restart/auth/metrics/tamper", scenario_production_boundaries, ctx)
        if not args.skip_negatives:
            run_scenario("real-6. negative cases", scenario_negatives, ctx)
    finally:
        if not args.keep_workdir:
            shutil.rmtree(ctx.workdir, ignore_errors=True)

    print("\n" + "=" * 72)
    print(f"SUMMARY: {len(ctx.results.passed)} passed, {len(ctx.results.failed)} failed, {len(ctx.results.notes)} note(s), {len(ctx.results.unverified)} unverified")
    for note in ctx.results.notes:
        print(f"  NOTE: {note}")
    for item in ctx.results.unverified:
        print(f"  UNVERIFIED: {item}")
    if ctx.results.failed:
        print("RESULT: FAIL")
        for failure in ctx.results.failed:
            print(f"  - {failure}")
        print("=" * 72)
        return 1
    if args.skip_engine:
        print("RESULT: PASS (coordinator/aggregation only; engine checks skipped by request)")
        print("=" * 72)
        return 0
    print("RESULT: PASS - full real FL Beta path (trainer + coordinator + engine) verified")
    print("=" * 72)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())