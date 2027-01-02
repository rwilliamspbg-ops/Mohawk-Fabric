#!/usr/bin/env python3
"""End-to-end acceptance harness for the Phase 3 FL Beta slice.

Starts the real Go ``federationd`` (built from
``./control-plane/cmd/federationd``) on a free port, drives every scenario in
``docs/PHASE3_FL_CONTRACT.md`` against it, and exits 0 only when all required
scenarios pass.

Scenarios
---------
1. 3-client normal fedavg: aggregate == mean (1e-12), MSE(aggregate) < MSE(base),
   artifact digest matches, status published.
2. 3-client median with one extreme valid-digest outlier: aggregate == coordinate
   median, outlier excluded by the median, MSE < base, published.
3. 5-client MultiKrum f=1, m default (2): selected count 2, outlier not selected,
   aggregate == mean(selected), close to the good mean, MSE < base, published.
4. Negative cases: bad digest, non-finite, dimension mismatch, duplicate client,
   unknown participant, missing update at complete, publish before complete,
   publish twice, invalid strategy/parameters. Each fails closed (documented
   status, round failed, no artifact) and a valid round still works afterwards.
5. Determinism: scenario 1 repeated on a fresh server with freshly trained
   clients (same client ids, different round id); aggregate, selected and
   artifact digest must match (created_at ignored).
6. Data locality: trainer payloads carry only client_id/vector/digest, no
   coordinator request carries data, the published artifact carries no data.

Stdlib only (urllib/http.client, json, hashlib, struct, subprocess, socket,
time, tempfile).  No mocks: the harness talks to the real Go coordinator and
fails closed if it is unavailable or deviates from the contract.
"""

from __future__ import annotations

import argparse
import contextlib
import hashlib
import json
import os
import socket
import struct
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Callable, Iterable, Sequence

# Never leave __pycache__ behind in scripts/ when importing the trainer.
sys.dont_write_bytecode = True

SCRIPT_DIR = Path(__file__).resolve().parent
REPO_ROOT = SCRIPT_DIR.parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

import fl_trainer  # noqa: E402  (import after sys.path setup / dont_write_bytecode)

# --------------------------------------------------------------------------
# Contract constants.
# --------------------------------------------------------------------------

BASE_MODEL = "tiny-lora-v0"
DIMENSION = 2
ADAPTER_SHAPE = {"a": [2, 2], "b": [1, 2]}
STRATEGIES = ("fedavg", "median", "trimmed_mean", "multikrum")

GOOD_TRIPLET = ("c1", "c2", "c3")
GOOD_QUINT = ("c1", "c2", "c3", "c4", "c5")
OUTLIER_INDEX = 2
OUTLIER_VALUE = (-8.0, 8.0)
MULTIKRUM_OUTLIER_INDEX = 4
MULTIKRUM_OUTLIER_VALUE = (-9.0, 9.0)

AGG_TOL = 1e-12          # contract: aggregate equals the mean within 1e-12
ARTIFACT_KEYS = {
    "schema",
    "round_id",
    "strategy",
    "base_model",
    "dimension",
    "adapter_shape",
    "selected",
    "vector",
    "digest",
    "created_at",
}

# --------------------------------------------------------------------------
# Small helpers.
# --------------------------------------------------------------------------


def fmt_vec(vector: Sequence[float], digits: int = 17) -> str:
    return "[" + ", ".join(f"{float(v):.{digits}g}" for v in vector) + "]"


def brief(obj: object, limit: int = 400) -> str:
    try:
        text = json.dumps(obj, sort_keys=True, default=str)
    except Exception:
        text = repr(obj)
    return text if len(text) <= limit else text[:limit] + "..."


def check_error_body(ck: Checker, resp: object, label: str) -> None:
    """The contract's error envelope: {"error": "<code>", "message": "..."}."""
    ck.check(
        f"{label} carries an error code",
        isinstance(resp, dict) and isinstance(resp.get("error"), str) and bool(resp["error"]),
        brief(resp),
    )


def close(a: Sequence[float], b: Sequence[float], tol: float = AGG_TOL) -> bool:
    if len(a) != len(b):
        return False
    return all(abs(float(x) - float(y)) <= tol for x, y in zip(a, b))


def max_abs_diff(a: Sequence[float], b: Sequence[float]) -> float:
    return max((abs(float(x) - float(y)) for x, y in zip(a, b)), default=0.0)


def coordinate_mean(vectors: Sequence[Sequence[float]]) -> list[float]:
    if not vectors:
        raise ValueError("coordinate_mean requires at least one vector")
    n = len(vectors)
    dim = len(vectors[0])
    return [sum(float(v[j]) for v in vectors) / n for j in range(dim)]


def coordinate_median(vectors: Sequence[Sequence[float]]) -> list[float]:
    """Coordinate-wise median; averages the two middle values for even n."""
    if not vectors:
        raise ValueError("coordinate_median requires at least one vector")
    dim = len(vectors[0])
    out: list[float] = []
    for j in range(dim):
        col = sorted(float(v[j]) for v in vectors)
        n = len(col)
        if n % 2:
            out.append(col[n // 2])
        else:
            out.append((col[n // 2 - 1] + col[n // 2]) / 2.0)
    return out


def digest_of(vector: Iterable[float]) -> str:
    """Independent digest helper (stdlib) for arbitrary-length vectors."""
    raw = b"".join(struct.pack("<d", float(v)) for v in vector)
    return "sha256:" + hashlib.sha256(raw).hexdigest()


def has_data_keys(obj: object, path: str = "$") -> list[str]:
    """Return dotted paths carrying data-bearing keys (empty list == clean)."""
    hits: list[str] = []
    if isinstance(obj, dict):
        for key, value in obj.items():
            if not isinstance(key, str):
                continue
            if key in fl_trainer.DATA_KEYS or key.endswith("_data") or key.startswith("local_"):
                hits.append(f"{path}.{key}")
            hits.extend(has_data_keys(value, f"{path}.{key}"))
    elif isinstance(obj, (list, tuple)):
        for i, value in enumerate(obj):
            hits.extend(has_data_keys(value, f"{path}[{i}]"))
    return hits


def published_vector_digest(doc: object) -> tuple[list[float], str] | None:
    """Extract (vector, digest) for the published artifact from a GET-round doc.

    Accepts the documented top-level aggregate/digest, a top-level artifact
    vector/digest, or a nested ``artifact`` object; returns None when the round
    has no published artifact.
    """
    if not isinstance(doc, dict):
        return None
    candidates: list[object] = []
    if isinstance(doc.get("artifact"), dict):
        candidates.append(doc["artifact"])
    if isinstance(doc.get("vector"), list):
        candidates.append(doc)
    if isinstance(doc.get("aggregate"), list):
        candidates.append(doc)
    for candidate in candidates:
        if not isinstance(candidate, dict):
            continue
        vector = candidate.get("vector")
        digest = candidate.get("digest")
        if isinstance(vector, list) and isinstance(digest, str):
            return vector, digest
    return None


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
        """Record a non-failing contract observation for the final summary."""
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

    def note(self, message: str) -> None:
        self.notes.append(message)
        print(f"[NOTE] {message}")

    def record_pass(self, name: str) -> None:
        self.passed.append(name)

    def record_fail(self, name: str, reason: str) -> None:
        self.failed.append(f"{name}: {reason}")


# --------------------------------------------------------------------------
# Go federationd process management.
# --------------------------------------------------------------------------


def free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def parse_json(raw: bytes) -> object:
    text = raw.decode("utf-8", errors="replace")
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        return {"__raw__": text}


class Server:
    """A real federationd process on a free port, with request logging."""

    def __init__(self, binary: Path, log_dir: Path, label: str) -> None:
        self.label = label
        self.port = free_port()
        self.addr = f"127.0.0.1:{self.port}"
        self.base_url = f"http://{self.addr}"
        self.log_path = Path(log_dir) / f"{label}-{self.port}.log"
        self._log = open(self.log_path, "w+", encoding="utf-8")
        self.requests: list[dict[str, str]] = []
        env = dict(os.environ)
        env["FL_ADDR"] = self.addr
        self.proc = subprocess.Popen(
            [str(binary)],
            cwd=str(REPO_ROOT),
            env=env,
            stdout=self._log,
            stderr=subprocess.STDOUT,
            text=True,
        )

    # -- lifecycle ---------------------------------------------------------
    def log_text(self) -> str:
        try:
            self._log.flush()
            return self.log_path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            return ""

    def wait_ready(self, timeout: float = 20.0) -> None:
        deadline = time.time() + timeout
        last: object = None
        while time.time() < deadline:
            if self.proc.poll() is not None:
                raise RuntimeError(
                    f"{self.label}: federationd exited with code {self.proc.returncode} "
                    f"before becoming ready; log:\n{self.log_text()}"
                )
            try:
                status, body = self.request("GET", "/v1/federation/status")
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
        if self.proc.poll() is None:
            self.proc.terminate()
            try:
                self.proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                self.proc.kill()
                self.proc.wait(timeout=5)
        self._log.flush()

    def __enter__(self) -> "Server":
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
        raw_body: str | None = None,
    ) -> tuple[int, object]:
        data: bytes | None = None
        headers = {"Accept": "application/json"}
        if raw_body is not None:
            data = raw_body.encode()
            headers["Content-Type"] = "application/json"
        elif body is not None:
            data = json.dumps(body).encode()
            headers["Content-Type"] = "application/json"
        req = urllib.request.Request(self.base_url + path, data=data, method=method, headers=headers)
        try:
            with urllib.request.urlopen(req, timeout=10) as resp:
                raw = resp.read()
                status = resp.status
        except urllib.error.HTTPError as exc:
            raw = exc.read()
            status = exc.code
        self.requests.append(
            {"method": method, "path": path, "raw": data.decode() if data is not None else None}
        )
        return status, parse_json(raw)


@contextlib.contextmanager
def running_server(binary: Path, log_dir: Path, label: str) -> Iterable[Server]:
    server = Server(binary, log_dir, label)
    try:
        server.wait_ready()
        yield server
    finally:
        server.stop()


# --------------------------------------------------------------------------
# Round helpers.
# --------------------------------------------------------------------------


def start_round(
    server: Server,
    round_id: str,
    participants: Sequence[str],
    strategy: str,
    f: int = 0,
    m: int = 0,
    dimension: int = DIMENSION,
    base_model: str = BASE_MODEL,
    adapter_shape: dict | None = ADAPTER_SHAPE,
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
    return server.request("POST", "/v1/federation/rounds", body)


def submit_update(
    server: Server,
    round_id: str,
    client_id: str,
    vector: Sequence[float],
    digest: str | None = None,
) -> tuple[int, object]:
    return server.request(
        "POST",
        f"/v1/federation/rounds/{round_id}/updates",
        {"client_id": client_id, "vector": list(vector), "digest": digest or fl_trainer.update_digest(vector)},
    )


def complete_round(server: Server, round_id: str) -> tuple[int, object]:
    try:
        return server.request("POST", f"/v1/federation/rounds/{round_id}/complete", {})
    except ConnectionResetError:
        # The server may have completed the round and closed the connection
        # before the response was read; re-read it and treat aggregated as success.
        status, doc = get_round(server, round_id)
        if status == 200 and isinstance(doc, dict) and doc.get("status") == "aggregated":
            return 200, doc
        return server.request("POST", f"/v1/federation/rounds/{round_id}/complete", {})


def publish_round(server: Server, round_id: str) -> tuple[int, object]:
    try:
        return server.request("POST", f"/v1/federation/rounds/{round_id}/publish", {})
    except ConnectionResetError:
        status, doc = get_round(server, round_id)
        if status == 200 and isinstance(doc, dict) and doc.get("status") == "published" and isinstance(doc.get("artifact"), dict):
            return 200, doc["artifact"]
        return server.request("POST", f"/v1/federation/rounds/{round_id}/publish", {})


def get_round(server: Server, round_id: str) -> tuple[int, object]:
    return server.request("GET", f"/v1/federation/rounds/{round_id}")


# --------------------------------------------------------------------------
# Scenario 1: 3-client normal fedavg.
# --------------------------------------------------------------------------


def scenario_normal_fedavg(binary: Path, log_dir: Path, ck: Checker) -> None:
    round_id = "fl-001"
    clients = GOOD_TRIPLET
    payloads = [fl_trainer.client_payload(c) for c in clients]
    for payload in payloads:
        fl_trainer.assert_payload_is_blind(payload)

    with running_server(binary, log_dir, "scenario1-fedavg") as server:
        status, start = start_round(server, round_id, clients, "fedavg")
        ck.check("start round -> 201", status == 201, f"status={status} body={brief(start)}")
        ck.require("start schema mohawk.federated_round", isinstance(start, dict) and start.get("schema") == "mohawk.federated_round", brief(start))
        ck.require("start status planned", isinstance(start, dict) and start.get("status") == "planned", brief(start))
        ck.require(
            "start echoes participants in order",
            isinstance(start, dict)
            and [p.get("client_id") for p in start.get("participants", [])] == list(clients),
            brief(start.get("participants")),
        )
        ck.require(
            "start echoes strategy/dimension/f/m/base_model/adapter_shape",
            isinstance(start, dict)
            and start.get("strategy") == "fedavg"
            and start.get("dimension") == DIMENSION
            and start.get("f") == 0
            and start.get("m") == 0
            and start.get("base_model") == BASE_MODEL
            and start.get("adapter_shape") == ADAPTER_SHAPE,
            brief({k: start.get(k) for k in ("strategy", "dimension", "f", "m", "base_model", "adapter_shape")}),
        )

        accepted: list[int] = []
        for index, payload in enumerate(payloads):
            status, resp = submit_update(server, round_id, str(payload["client_id"]), payload["vector"], str(payload["digest"]))
            accepted.append(status)
            ck.check(f"update {payload['client_id']} -> 202 running accepted={index + 1}/3", status == 202, f"status={status} body={brief(resp)}")
            if status == 202 and isinstance(resp, dict):
                ck.check(
                    f"update {payload['client_id']} response accepted/expected",
                    resp.get("accepted") == index + 1 and resp.get("expected") == len(clients) and resp.get("status") == "running",
                    brief(resp),
                )
        ck.check("all 3 updates accepted (202 each)", accepted == [202, 202, 202], f"statuses={accepted}")

        status, agg = complete_round(server, round_id)
        ck.check("complete -> 200 aggregated", status == 200, f"status={status} body={brief(agg)}")
        ck.require("complete status aggregated", isinstance(agg, dict) and agg.get("status") == "aggregated", brief(agg))
        ck.require("complete strategy fedavg", isinstance(agg, dict) and agg.get("strategy") == "fedavg", brief(agg.get("strategy")))
        ck.require("complete accepted=3", isinstance(agg, dict) and agg.get("accepted") == 3, brief(agg.get("accepted")))
        ck.require("complete selected=[0,1,2] (all indices for non-MultiKrum)", isinstance(agg, dict) and agg.get("selected") == [0, 1, 2], brief(agg.get("selected")))

        expected_mean = coordinate_mean([p["vector"] for p in payloads])
        actual_aggregate = agg.get("aggregate") if isinstance(agg, dict) else None
        ck.check(
            "aggregate equals trainer mean within 1e-12",
            isinstance(actual_aggregate, list) and close(actual_aggregate, expected_mean, AGG_TOL),
            f"aggregate={fmt_vec(actual_aggregate) if actual_aggregate else None} expected={fmt_vec(expected_mean)}",
        )
        ck.check(
            "complete digest == sha256 LE float64 of aggregate",
            isinstance(agg, dict)
            and isinstance(agg.get("digest"), str)
            and agg["digest"] == fl_trainer.update_digest(agg["aggregate"]),
            brief(agg.get("digest")),
        )

        status, artifact = publish_round(server, round_id)
        ck.check("publish -> 200", status == 200, f"status={status} body={brief(artifact)}")
        ck.require("publish schema mohawk.federated_adapter.beta", isinstance(artifact, dict) and artifact.get("schema") == "mohawk.federated_adapter.beta", brief(artifact.get("schema")))
        ck.require("publish round_id/strategy/base_model/dimension", isinstance(artifact, dict) and artifact.get("round_id") == round_id and artifact.get("strategy") == "fedavg" and artifact.get("base_model") == BASE_MODEL and artifact.get("dimension") == DIMENSION, brief(artifact))
        ck.require("publish selected=[0,1,2]", isinstance(artifact, dict) and artifact.get("selected") == [0, 1, 2], brief(artifact.get("selected")))
        ck.require(
            "publish vector == aggregate within 1e-12",
            isinstance(artifact, dict)
            and isinstance(agg, dict)
            and close(artifact.get("vector", []), agg.get("aggregate", []), AGG_TOL),
            f"artifact={fmt_vec(artifact.get('vector')) if isinstance(artifact, dict) else None} aggregate={fmt_vec(agg.get('aggregate')) if isinstance(agg, dict) else None}",
        )
        ck.require(
            "artifact digest == sha256 LE float64 of artifact vector",
            isinstance(artifact, dict)
            and isinstance(artifact.get("digest"), str)
            and artifact["digest"] == fl_trainer.update_digest(artifact["vector"]),
            brief(artifact.get("digest")),
        )
        ck.require(
            "artifact digest == complete digest",
            isinstance(artifact, dict) and isinstance(agg, dict) and artifact.get("digest") == agg.get("digest"),
            f"artifact={artifact.get('digest') if isinstance(artifact, dict) else None} complete={agg.get('digest') if isinstance(agg, dict) else None}",
        )

        status, doc = get_round(server, round_id)
        ck.check("GET round -> 200", status == 200, f"status={status} body={brief(doc)}")
        ck.require("GET round status published", isinstance(doc, dict) and doc.get("status") == "published", brief(doc.get("status")))
        ck.require(
            "GET round exposes the published artifact (vector/digest match)",
            isinstance(doc, dict)
            and (published := published_vector_digest(doc)) is not None
            and close(published[0], expected_mean, AGG_TOL)
            and published[1] == (artifact.get("digest") if isinstance(artifact, dict) else None),
            brief(published) if isinstance(doc, dict) else brief(doc),
        )

        engine = fl_trainer.ReferenceEngine()
        base_mse = engine.base_mse(clients)
        aggregated_mse = engine.held_out_mse(artifact["vector"], clients) if isinstance(artifact, dict) else float("nan")
        ck.check("held-out MSE(aggregate) < MSE(base)", aggregated_mse < base_mse, f"base={base_mse:.12e} aggregate={aggregated_mse:.12e} delta={base_mse - aggregated_mse:.12e}")
        ck.check("held-out MSE(aggregate) is tiny (< 1e-9)", aggregated_mse < 1e-9, f"{aggregated_mse:.12e}")

        print(
            f"[PASS] {ck.name} :: SUMMARY start=201 planned updates=202/202/202 complete=200 aggregated "
            f"selected=[0, 1, 2] publish=200 published aggregate={fmt_vec(agg['aggregate']) if isinstance(agg, dict) else None} "
            f"aggregate_digest={(agg.get('digest') if isinstance(agg, dict) else None)} artifact_digest={(artifact.get('digest') if isinstance(artifact, dict) else None)} "
            f"mse_base={base_mse:.12e} mse_aggregate={aggregated_mse:.12e} improvement={base_mse / aggregated_mse:.6g}x"
        )


# --------------------------------------------------------------------------
# Scenario 2: 3-client median with one extreme valid-digest outlier.
# --------------------------------------------------------------------------


def scenario_median_outlier(binary: Path, log_dir: Path, ck: Checker) -> None:
    round_id = "fl-002"
    good_clients = GOOD_TRIPLET[:2]
    good_payloads = [fl_trainer.client_payload(c) for c in good_clients]
    outlier_vector = list(OUTLIER_VALUE)
    outlier = {"client_id": "c3", "vector": outlier_vector, "digest": fl_trainer.update_digest(outlier_vector)}
    fl_trainer.assert_payload_is_blind(outlier)
    payloads = good_payloads + [outlier]

    with running_server(binary, log_dir, "scenario2-median") as server:
        status, start = start_round(server, round_id, GOOD_TRIPLET, "median")
        ck.check("start round -> 201", status == 201, f"status={status} body={brief(start)}")
        ck.require("start strategy median", isinstance(start, dict) and start.get("strategy") == "median", brief(start.get("strategy")))

        for payload in payloads:
            status, resp = submit_update(server, round_id, str(payload["client_id"]), payload["vector"], str(payload["digest"]))
            ck.check(f"update {payload['client_id']} -> 202", status == 202, f"status={status} body={brief(resp)}")

        status, agg = complete_round(server, round_id)
        ck.check("complete -> 200 aggregated", status == 200, f"status={status} body={brief(agg)}")
        ck.require("complete strategy median", isinstance(agg, dict) and agg.get("strategy") == "median", brief(agg.get("strategy")))
        ck.require("complete selected=[0,1,2] (all indices for non-MultiKrum)", isinstance(agg, dict) and agg.get("selected") == [0, 1, 2], brief(agg.get("selected")))

        expected_median = coordinate_median([p["vector"] for p in payloads])
        actual = agg.get("aggregate") if isinstance(agg, dict) else None
        ck.check(
            "aggregate equals coordinate median within 1e-12",
            isinstance(actual, list) and close(actual, expected_median, AGG_TOL),
            f"aggregate={fmt_vec(actual) if actual else None} median={fmt_vec(expected_median)}",
        )
        # The outlier must not be the median: with 2 good clients the median is the
        # good value, and the aggregate must sit inside the good range.
        good_vectors = [p["vector"] for p in good_payloads]
        good_mean = coordinate_mean(good_vectors)
        in_good_range = all(
            min(v[j] for v in good_vectors) - AGG_TOL <= actual[j] <= max(v[j] for v in good_vectors) + AGG_TOL
            for j in range(DIMENSION)
        ) if isinstance(actual, list) else False
        ck.check("aggregate lies within the two good clients' range (outlier not majority)", in_good_range, f"aggregate={fmt_vec(actual) if actual else None} good_range=[{fmt_vec([min(v[j] for v in good_vectors) for j in range(DIMENSION)])}, {fmt_vec([max(v[j] for v in good_vectors) for j in range(DIMENSION)])}]")
        ck.check(
            "aggregate ~= good mean within 1e-6 (outlier excluded by median)",
            isinstance(actual, list) and max(abs(actual[j] - good_mean[j]) for j in range(DIMENSION)) <= 1e-6,
            f"aggregate={fmt_vec(actual) if actual else None} good_mean={fmt_vec(good_mean)}",
        )
        ck.check("outlier is not the aggregate", isinstance(actual, list) and max(abs(actual[j] - outlier_vector[j]) for j in range(DIMENSION)) > 1.0, f"outlier={fmt_vec(outlier_vector)}")
        ck.check(
            "complete digest == sha256 LE float64 of aggregate",
            isinstance(agg, dict) and isinstance(agg.get("digest"), str) and agg["digest"] == fl_trainer.update_digest(agg["aggregate"]),
            brief(agg.get("digest")),
        )

        status, artifact = publish_round(server, round_id)
        ck.check("publish -> 200", status == 200, f"status={status} body={brief(artifact)}")
        ck.require("publish schema/round/strategy/dimension", isinstance(artifact, dict) and artifact.get("schema") == "mohawk.federated_adapter.beta" and artifact.get("round_id") == round_id and artifact.get("strategy") == "median" and artifact.get("dimension") == DIMENSION, brief(artifact))
        ck.require("publish vector == aggregate and digest matches", isinstance(artifact, dict) and isinstance(agg, dict) and close(artifact.get("vector", []), agg.get("aggregate", []), AGG_TOL) and artifact.get("digest") == agg.get("digest"), brief(artifact.get("digest")))

        status, doc = get_round(server, round_id)
        ck.check("GET round -> 200 published", status == 200 and isinstance(doc, dict) and doc.get("status") == "published", brief(doc.get("status")))

        engine = fl_trainer.ReferenceEngine()
        base_mse = engine.base_mse(GOOD_TRIPLET)
        aggregated_mse = engine.held_out_mse(artifact["vector"], GOOD_TRIPLET) if isinstance(artifact, dict) else float("nan")
        outlier_mse = engine.held_out_mse(outlier_vector, GOOD_TRIPLET)
        ck.check("held-out MSE(aggregate) < MSE(base)", aggregated_mse < base_mse, f"base={base_mse:.12e} aggregate={aggregated_mse:.12e} delta={base_mse - aggregated_mse:.12e}")
        ck.check("held-out MSE(aggregate) < MSE(outlier alone)", aggregated_mse < outlier_mse, f"aggregate={aggregated_mse:.12e} outlier={outlier_mse:.12e}")

        print(
            f"[PASS] {ck.name} :: SUMMARY start=201 planned updates=202/202/202 complete=200 aggregated "
            f"selected=[0, 1, 2] publish=200 published median_aggregate={fmt_vec(actual)} "
            f"outlier_index={OUTLIER_INDEX} vector={fmt_vec(outlier_vector)} (excluded by median) "
            f"aggregate_digest={(agg.get('digest') if isinstance(agg, dict) else None)} artifact_digest={(artifact.get('digest') if isinstance(artifact, dict) else None)} "
            f"mse_base={base_mse:.12e} mse_aggregate={aggregated_mse:.12e} mse_outlier={outlier_mse:.12e}"
        )


# --------------------------------------------------------------------------
# Scenario 3: 5-client MultiKrum f=1 with one outlier.
# --------------------------------------------------------------------------


def scenario_multikrum_f1(binary: Path, log_dir: Path, ck: Checker) -> None:
    round_id = "fl-003"
    good_clients = GOOD_QUINT[:4]
    good_payloads = [fl_trainer.client_payload(c) for c in good_clients]
    outlier_vector = list(MULTIKRUM_OUTLIER_VALUE)
    outlier = {"client_id": "c5", "vector": outlier_vector, "digest": fl_trainer.update_digest(outlier_vector)}
    fl_trainer.assert_payload_is_blind(outlier)
    payloads = good_payloads + [outlier]

    with running_server(binary, log_dir, "scenario3-multikrum") as server:
        status, start = start_round(server, round_id, GOOD_QUINT, "multikrum", f=1, m=0)
        ck.check("start round -> 201", status == 201, f"status={status} body={brief(start)}")
        ck.require(
            "start strategy multikrum f=1 m=0",
            isinstance(start, dict)
            and start.get("strategy") == "multikrum"
            and start.get("f") == 1
            and start.get("m") == 0,
            brief({k: start.get(k) for k in ("strategy", "f", "m")}),
        )

        for payload in payloads:
            status, resp = submit_update(server, round_id, str(payload["client_id"]), payload["vector"], str(payload["digest"]))
            ck.check(f"update {payload['client_id']} -> 202", status == 202, f"status={status} body={brief(resp)}")

        status, agg = complete_round(server, round_id)
        ck.check("complete -> 200 aggregated", status == 200, f"status={status} body={brief(agg)}")
        ck.require("complete strategy multikrum", isinstance(agg, dict) and agg.get("strategy") == "multikrum", brief(agg.get("strategy")))
        selected = agg.get("selected") if isinstance(agg, dict) else None
        ck.check("selected count == 2 (default m = n-f-2 = 2)", isinstance(selected, list) and len(selected) == 2, brief(selected))
        ck.require(
            "selected excludes the outlier index 4",
            isinstance(selected, list) and MULTIKRUM_OUTLIER_INDEX not in selected,
            brief(selected),
        )
        ck.require(
            "selected indices are in range",
            isinstance(selected, list) and all(isinstance(i, int) and 0 <= i < len(GOOD_QUINT) for i in selected),
            brief(selected),
        )

        if isinstance(selected, list) and len(selected) == 2 and all(isinstance(i, int) for i in selected):
            selected_vectors = [payloads[i]["vector"] for i in selected]
            expected = coordinate_mean(selected_vectors)
            actual = agg.get("aggregate")
            ck.check(
                "aggregate == mean(selected) within 1e-12",
                isinstance(actual, list) and close(actual, expected, AGG_TOL),
                f"aggregate={fmt_vec(actual) if actual else None} mean(selected={selected})={fmt_vec(expected)}",
            )
            good_vectors = [p["vector"] for p in good_payloads]
            good_mean = coordinate_mean(good_vectors)
            in_good_range = all(
                min(v[j] for v in good_vectors) - AGG_TOL <= actual[j] <= max(v[j] for v in good_vectors) + AGG_TOL
                for j in range(DIMENSION)
            )
            ck.check("aggregate within the good clients' range (outlier not selected)", in_good_range, f"aggregate={fmt_vec(actual)} good_range=[{fmt_vec([min(v[j] for v in good_vectors) for j in range(DIMENSION)])}, {fmt_vec([max(v[j] for v in good_vectors) for j in range(DIMENSION)])}]")
            ck.check(
                "aggregate close to good mean within 1e-6",
                max(abs(actual[j] - good_mean[j]) for j in range(DIMENSION)) <= 1e-6,
                f"aggregate={fmt_vec(actual)} good_mean={fmt_vec(good_mean)} diff={max(abs(actual[j] - good_mean[j]) for j in range(DIMENSION)):.3e}",
            )
        else:
            ck.check("aggregate == mean(selected) within 1e-12", False, f"selected={brief(selected)} aggregate={brief(agg.get('aggregate')) if isinstance(agg, dict) else None}")

        ck.check(
            "complete digest == sha256 LE float64 of aggregate",
            isinstance(agg, dict) and isinstance(agg.get("digest"), str) and agg["digest"] == fl_trainer.update_digest(agg["aggregate"]),
            brief(agg.get("digest")),
        )

        status, artifact = publish_round(server, round_id)
        ck.check("publish -> 200", status == 200, f"status={status} body={brief(artifact)}")
        ck.require("publish schema/round/strategy/dimension", isinstance(artifact, dict) and artifact.get("schema") == "mohawk.federated_adapter.beta" and artifact.get("round_id") == round_id and artifact.get("strategy") == "multikrum" and artifact.get("dimension") == DIMENSION, brief(artifact))
        ck.require("publish selected == complete selected", isinstance(artifact, dict) and isinstance(agg, dict) and artifact.get("selected") == agg.get("selected"), brief(artifact.get("selected")))
        ck.require("publish vector/digest match aggregate", isinstance(artifact, dict) and isinstance(agg, dict) and close(artifact.get("vector", []), agg.get("aggregate", []), AGG_TOL) and artifact.get("digest") == agg.get("digest"), brief(artifact.get("digest")))

        status, doc = get_round(server, round_id)
        ck.check("GET round -> 200 published", status == 200 and isinstance(doc, dict) and doc.get("status") == "published", brief(doc.get("status")))

        engine = fl_trainer.ReferenceEngine()
        base_mse = engine.base_mse(GOOD_QUINT)
        aggregated_mse = engine.held_out_mse(artifact["vector"], GOOD_QUINT) if isinstance(artifact, dict) else float("nan")
        outlier_mse = engine.held_out_mse(outlier_vector, GOOD_QUINT)
        ck.check("held-out MSE(aggregate) < MSE(base)", aggregated_mse < base_mse, f"base={base_mse:.12e} aggregate={aggregated_mse:.12e} delta={base_mse - aggregated_mse:.12e}")
        ck.check("held-out MSE(aggregate) < MSE(outlier alone)", aggregated_mse < outlier_mse, f"aggregate={aggregated_mse:.12e} outlier={outlier_mse:.12e}")

        print(
            f"[PASS] {ck.name} :: SUMMARY start=201 planned updates=202/202/202/202/202 complete=200 aggregated "
            f"selected={selected} (clients {[GOOD_QUINT[i] for i in selected] if isinstance(selected, list) else []}) "
            f"outlier_index={MULTIKRUM_OUTLIER_INDEX} excluded publish=200 published "
            f"aggregate={fmt_vec(agg['aggregate']) if isinstance(agg, dict) else None} "
            f"aggregate_digest={agg['digest'] if isinstance(agg, dict) else None} artifact_digest={artifact['digest'] if isinstance(artifact, dict) else None} "
            f"mse_base={base_mse:.12e} mse_aggregate={aggregated_mse:.12e} mse_outlier={outlier_mse:.12e}"
        )


# --------------------------------------------------------------------------
# Negative cases.  Each runs on a fresh server so a failure cannot leak.
# --------------------------------------------------------------------------


def _neg_setup(clients: Sequence[str]) -> list[dict[str, object]]:
    return [fl_trainer.client_payload(c) for c in clients]


def scenario_negative_bad_digest(binary: Path, log_dir: Path, ck: Checker) -> None:
    round_id = "neg-bad-digest"
    payloads = _neg_setup(GOOD_TRIPLET)
    good = payloads[0]
    bad_digest = "sha256:" + "00" * 32

    with running_server(binary, log_dir, "neg-bad-digest") as server:
        status, start = start_round(server, round_id, GOOD_TRIPLET, "fedavg")
        ck.check("round created (201)", status == 201, f"status={status} body={brief(start)}")
        status, resp = submit_update(server, round_id, str(good["client_id"]), good["vector"], bad_digest)
        ck.check("update with bad digest -> 409", status == 409, f"status={status} body={brief(resp)}")
        check_error_body(ck, resp, "bad digest rejection")
        status, doc = get_round(server, round_id)
        ck.check("round marked failed", status == 200 and isinstance(doc, dict) and doc.get("status") == "failed", f"status={status} doc_status={doc.get('status') if isinstance(doc, dict) else None}")
        status, resp = publish_round(server, round_id)
        ck.check("publish after failed round -> 409", status == 409, f"status={status} body={brief(resp)}")
        ck.check("no artifact published", not (isinstance(resp, dict) and "vector" in resp), brief(resp))


def scenario_negative_nonfinite(binary: Path, log_dir: Path, ck: Checker) -> None:
    round_id = "neg-nonfinite"
    with running_server(binary, log_dir, "neg-nonfinite") as server:
        status, start = start_round(server, round_id, GOOD_TRIPLET, "fedavg")
        ck.check("round created (201)", status == 201, f"status={status} body={brief(start)}")

        # NaN is not representable in JSON; send the raw literal so the value
        # reaches the coordinator's validation if it can decode it.
        raw = '{"client_id":"c1","vector":[NaN,0.0],"digest":"' + fl_trainer.update_digest([0.0, 0.0]) + '"}'
        status, resp = server.request("POST", f"/v1/federation/rounds/{round_id}/updates", raw_body=raw)
        ck.check("non-finite update rejected with 422 (documented)", status == 422, f"status={status} body={brief(resp)}")
        check_error_body(ck, resp, "non-finite rejection")
        if status == 422:
            status, doc = get_round(server, round_id)
            ck.check("round marked failed", status == 200 and isinstance(doc, dict) and doc.get("status") == "failed", f"doc_status={doc.get('status') if isinstance(doc, dict) else None}")
            status, resp = publish_round(server, round_id)
            ck.check("publish after failed round -> 409", status == 409, f"status={status} body={brief(resp)}")
        else:
            # JSON has no NaN/Infinity literals, so a strict JSON decoder can only
            # reject the body itself (400) before the coordinator sees a value.
            rejected = status == 400 and isinstance(resp, dict) and ("error" in resp or "__raw__" in resp)
            ck.check("non-finite update rejected before acceptance (422 documented; 400 JSON-layer)", status == 422 or rejected, f"status={status} body={brief(resp)}")
            if rejected:
                ck.note(
                    f"non-finite: server returned 400 (JSON layer) instead of the documented 422; "
                    f"JSON cannot express NaN/Infinity, so the 422 path is unreachable over this API. "
                    f"Fail-closed verified: update not accepted."
                )
            status, doc = get_round(server, round_id)
            ck.check("round not published after rejected non-finite update", status == 200 and isinstance(doc, dict) and doc.get("status") != "published", f"doc_status={doc.get('status') if isinstance(doc, dict) else None}")
            status, resp = publish_round(server, round_id)
            ck.check("publish -> 409 (no artifact)", status == 409, f"status={status} body={brief(resp)}")


def scenario_negative_dimension_mismatch(binary: Path, log_dir: Path, ck: Checker) -> None:
    round_id = "neg-dimension"
    bad_vector = [0.1, 0.2, 0.3]  # length 3, round dimension 2, correct digest for length 3
    bad_digest = digest_of(bad_vector)

    with running_server(binary, log_dir, "neg-dimension") as server:
        status, start = start_round(server, round_id, GOOD_TRIPLET, "fedavg", dimension=DIMENSION)
        ck.check("round created (201, dimension 2)", status == 201 and isinstance(start, dict) and start.get("dimension") == DIMENSION, f"status={status} body={brief(start)}")
        status, resp = submit_update(server, round_id, "c1", bad_vector, bad_digest)
        ck.check("dimension mismatch -> 422", status == 422, f"status={status} body={brief(resp)}")
        check_error_body(ck, resp, "dimension mismatch rejection")
        status, doc = get_round(server, round_id)
        ck.check("round marked failed", status == 200 and isinstance(doc, dict) and doc.get("status") == "failed", f"doc_status={doc.get('status') if isinstance(doc, dict) else None}")
        status, resp = publish_round(server, round_id)
        ck.check("publish after failed round -> 409", status == 409, f"status={status} body={brief(resp)}")
        ck.check("no artifact published", not (isinstance(resp, dict) and "vector" in resp), brief(resp))


def scenario_negative_duplicate_client(binary: Path, log_dir: Path, ck: Checker) -> None:
    round_id = "neg-duplicate"
    payloads = _neg_setup(GOOD_TRIPLET)
    first, second, third = payloads
    duplicate_vector = [0.5, -0.5]
    duplicate_digest = fl_trainer.update_digest(duplicate_vector)

    with running_server(binary, log_dir, "neg-duplicate") as server:
        status, start = start_round(server, round_id, GOOD_TRIPLET, "fedavg")
        ck.check("round created (201)", status == 201, f"status={status} body={brief(start)}")
        status, resp = submit_update(server, round_id, str(first["client_id"]), first["vector"], str(first["digest"]))
        ck.check("first update for c1 -> 202", status == 202, f"status={status} body={brief(resp)}")
        status, resp = submit_update(server, round_id, str(first["client_id"]), duplicate_vector, duplicate_digest)
        ck.check("duplicate client_id -> 409", status == 409, f"status={status} body={brief(resp)}")
        check_error_body(ck, resp, "duplicate client rejection")
        status, doc = get_round(server, round_id)
        ck.check(
            "rejected duplicate is not accepted (accepted stays 1/3)",
            status == 200 and isinstance(doc, dict) and doc.get("accepted") == 1,
            f"doc_status={(doc.get('status') if isinstance(doc, dict) else None)} accepted={(doc.get('accepted') if isinstance(doc, dict) else None)}",
        )
        # The contract's per-endpoint bullet for a duplicate client_id says only
        # "409" (unlike dimension/non-finite/digest, which say "and round
        # failed"), so the round is still running and must remain usable with the
        # three distinct participants while excluding the rejected vector.
        ck.check(
            "round still running after rejected duplicate (not corrupted)",
            status == 200 and isinstance(doc, dict) and doc.get("status") == "running",
            f"doc_status={doc.get('status') if isinstance(doc, dict) else None}",
        )
        ck.note(
            "duplicate client_id -> 409 but the round stays 'running' (not 'failed'); "
            "the contract now states duplicate/unknown are rejected/ignored and "
            "leave the round valid, so the duplicate is excluded."
        )
        for payload in (second, third):
            status, resp = submit_update(server, round_id, str(payload["client_id"]), payload["vector"], str(payload["digest"]))
            ck.check(f"update {payload['client_id']} -> 202", status == 202, f"status={status} body={brief(resp)}")
        status, agg = complete_round(server, round_id)
        ck.check(
            "complete with 3 distinct updates -> 200 aggregated",
            status == 200 and isinstance(agg, dict) and agg.get("status") == "aggregated",
            f"status={status} body={brief(agg)}",
        )
        expected = coordinate_mean([p["vector"] for p in (first, second, third)])
        ck.check(
            "aggregate == mean of the 3 distinct clients within 1e-12 (duplicate excluded)",
            isinstance(agg, dict) and isinstance(agg.get("aggregate"), list) and close(agg["aggregate"], expected, AGG_TOL),
            f"aggregate={fmt_vec(agg['aggregate']) if isinstance(agg, dict) else None} expected={fmt_vec(expected)}",
        )
        ck.check(
            "rejected duplicate vector is not in the aggregate",
            isinstance(agg, dict)
            and isinstance(agg.get("aggregate"), list)
            and max(abs(agg["aggregate"][j] - duplicate_vector[j]) for j in range(DIMENSION)) > 1.0,
            f"duplicate={fmt_vec(duplicate_vector)} aggregate={fmt_vec(agg['aggregate']) if isinstance(agg, dict) else None}",
        )
        status, artifact = publish_round(server, round_id)
        ck.check(
            "publish -> 200 with the distinct-client aggregate",
            status == 200 and isinstance(artifact, dict) and close(artifact.get("vector", []), expected, AGG_TOL),
            f"status={status} artifact={fmt_vec(artifact['vector']) if isinstance(artifact, dict) else None}",
        )


def scenario_negative_unknown_participant(binary: Path, log_dir: Path, ck: Checker) -> None:
    round_id = "neg-unknown"
    payloads = _neg_setup(GOOD_TRIPLET)
    # A clearly out-of-family vector so exclusion is measurable, with a valid digest.
    unknown = {"client_id": "cX", "vector": [-7.0, 7.0], "digest": digest_of([-7.0, 7.0])}

    with running_server(binary, log_dir, "neg-unknown") as server:
        status, start = start_round(server, round_id, GOOD_TRIPLET, "fedavg")
        ck.check("round created (201)", status == 201, f"status={status} body={brief(start)}")
        status, resp = submit_update(server, round_id, "cX", unknown["vector"], unknown["digest"])
        ck.check("unknown participant -> 409", status == 409, f"status={status} body={brief(resp)}")
        check_error_body(ck, resp, "unknown participant rejection")
        status, doc = get_round(server, round_id)
        ck.check(
            "rejected unknown is not accepted (accepted stays 0/3)",
            status == 200 and isinstance(doc, dict) and doc.get("accepted") == 0,
            f"doc_status={(doc.get('status') if isinstance(doc, dict) else None)} accepted={(doc.get('accepted') if isinstance(doc, dict) else None)}",
        )
        ck.note(
            "unknown participant -> 409 but the round stays 'planned' (not 'failed'); "
            "the contract now states duplicate/unknown are rejected/ignored and "
            "leave the round valid, so the unknown participant is excluded."
        )
        for payload in payloads:
            status, resp = submit_update(server, round_id, str(payload["client_id"]), payload["vector"], str(payload["digest"]))
            ck.check(f"update {payload['client_id']} -> 202", status == 202, f"status={status} body={brief(resp)}")
        status, agg = complete_round(server, round_id)
        ck.check(
            "complete with the 3 real participants -> 200 aggregated",
            status == 200 and isinstance(agg, dict) and agg.get("status") == "aggregated",
            f"status={status} body={brief(agg)}",
        )
        expected = coordinate_mean([p["vector"] for p in payloads])
        ck.check(
            "aggregate == mean of participants within 1e-12 (unknown excluded)",
            isinstance(agg, dict) and isinstance(agg.get("aggregate"), list) and close(agg["aggregate"], expected, AGG_TOL),
            f"aggregate={fmt_vec(agg['aggregate']) if isinstance(agg, dict) else None} expected={fmt_vec(expected)}",
        )
        ck.check(
            "unknown vector is not in the aggregate",
            isinstance(agg, dict)
            and isinstance(agg.get("aggregate"), list)
            and max(abs(agg["aggregate"][j] - unknown["vector"][j]) for j in range(DIMENSION)) > 1.0,
            f"unknown={fmt_vec(unknown['vector'])} aggregate={fmt_vec(agg['aggregate']) if isinstance(agg, dict) else None}",
        )
        status, artifact = publish_round(server, round_id)
        ck.check(
            "publish -> 200 with the participant aggregate",
            status == 200 and isinstance(artifact, dict) and close(artifact.get("vector", []), expected, AGG_TOL),
            f"status={status}",
        )


def scenario_negative_missing_update(binary: Path, log_dir: Path, ck: Checker) -> None:
    round_id = "neg-missing"
    payloads = _neg_setup(GOOD_TRIPLET)

    with running_server(binary, log_dir, "neg-missing") as server:
        status, start = start_round(server, round_id, GOOD_TRIPLET, "fedavg")
        ck.check("round created (201)", status == 201, f"status={status} body={brief(start)}")
        for payload in payloads[:2]:
            status, resp = submit_update(server, round_id, str(payload["client_id"]), payload["vector"], str(payload["digest"]))
            ck.check(f"update {payload['client_id']} -> 202", status == 202, f"status={status} body={brief(resp)}")
        status, resp = complete_round(server, round_id)
        ck.check("complete with missing update -> 409", status == 409, f"status={status} body={brief(resp)}")
        check_error_body(ck, resp, "missing update rejection")
        status, doc = get_round(server, round_id)
        ck.check("round marked failed", status == 200 and isinstance(doc, dict) and doc.get("status") == "failed", f"doc_status={doc.get('status') if isinstance(doc, dict) else None}")
        status, resp = publish_round(server, round_id)
        ck.check("publish after failed round -> 409", status == 409, f"status={status} body={brief(resp)}")
        ck.check("no artifact published", not (isinstance(resp, dict) and "vector" in resp), brief(resp))


def scenario_negative_publish_before_complete(binary: Path, log_dir: Path, ck: Checker) -> None:
    round_id = "neg-publish-early"
    payloads = _neg_setup(GOOD_TRIPLET)

    with running_server(binary, log_dir, "neg-publish-early") as server:
        status, start = start_round(server, round_id, GOOD_TRIPLET, "fedavg")
        ck.check("round created (201)", status == 201, f"status={status} body={brief(start)}")
        for payload in payloads:
            status, resp = submit_update(server, round_id, str(payload["client_id"]), payload["vector"], str(payload["digest"]))
            ck.check(f"update {payload['client_id']} -> 202", status == 202, f"status={status} body={brief(resp)}")
        status, resp = publish_round(server, round_id)
        ck.check("publish before complete -> 409", status == 409, f"status={status} body={brief(resp)}")
        check_error_body(ck, resp, "publish-before-complete rejection")
        status, doc = get_round(server, round_id)
        ck.check("round still running (not published)", status == 200 and isinstance(doc, dict) and doc.get("status") == "running", f"doc_status={doc.get('status') if isinstance(doc, dict) else None}")
        # The rejected publish must not have corrupted the round: complete/publish still work.
        status, agg = complete_round(server, round_id)
        ck.check("complete after rejected publish -> 200 aggregated", status == 200 and isinstance(agg, dict) and agg.get("status") == "aggregated", f"status={status} body={brief(agg)}")
        status, artifact = publish_round(server, round_id)
        ck.check("publish after complete -> 200", status == 200 and isinstance(artifact, dict) and "vector" in artifact, f"status={status} body={brief(artifact)}")


def scenario_negative_publish_twice(binary: Path, log_dir: Path, ck: Checker) -> None:
    round_id = "neg-publish-twice"
    payloads = _neg_setup(GOOD_TRIPLET)

    with running_server(binary, log_dir, "neg-publish-twice") as server:
        status, start = start_round(server, round_id, GOOD_TRIPLET, "fedavg")
        ck.check("round created (201)", status == 201, f"status={status} body={brief(start)}")
        for payload in payloads:
            status, resp = submit_update(server, round_id, str(payload["client_id"]), payload["vector"], str(payload["digest"]))
            ck.check(f"update {payload['client_id']} -> 202", status == 202, f"status={status} body={brief(resp)}")
        status, agg = complete_round(server, round_id)
        ck.check("complete -> 200 aggregated", status == 200 and isinstance(agg, dict) and agg.get("status") == "aggregated", f"status={status} body={brief(agg)}")
        status, first = publish_round(server, round_id)
        ck.check("first publish -> 200", status == 200 and isinstance(first, dict) and "vector" in first, f"status={status} body={brief(first)}")
        status, second = publish_round(server, round_id)
        ck.check("second publish -> 409", status == 409, f"status={status} body={brief(second)}")
        check_error_body(ck, second, "second publish rejection")
        status, doc = get_round(server, round_id)
        ck.check("GET round status published (single artifact)", status == 200 and isinstance(doc, dict) and doc.get("status") == "published", brief(doc.get("status")))
        published = published_vector_digest(doc) if isinstance(doc, dict) else None
        ck.check(
            "GET round exposes the same published artifact (vector/digest match first publish)",
            published is not None
            and close(published[0], first["vector"], AGG_TOL)
            and published[1] == first["digest"],
            brief(published) if published else brief(doc),
        )


def scenario_negative_invalid_parameters(binary: Path, log_dir: Path, ck: Checker) -> None:
    round_id_base = "neg-invalid"

    cases: list[tuple[str, dict[str, object]]] = [
        ("unknown strategy 'bogus'", {"strategy": "bogus"}),
        ("wrong-case strategy 'FedAvg'", {"strategy": "FedAvg"}),
        ("dimension 0", {"dimension": 0}),
        ("dimension -1", {"dimension": -1}),
        ("empty participants", {"participants": []}),
        ("duplicate participants", {"participants": ["c1", "c1", "c2"]}),
        ("negative f", {"f": -1}),
        ("empty base_model", {"base_model": ""}),
        ("missing participants", {"__drop__": "participants"}),
        ("missing strategy", {"__drop__": "strategy"}),
    ]

    with running_server(binary, log_dir, "neg-invalid") as server:
        for index, (label, overrides) in enumerate(cases):
            round_id = f"{round_id_base}-{index}"
            body: dict[str, object] = {
                "round_id": round_id,
                "participants": list(GOOD_TRIPLET),
                "strategy": "fedavg",
                "base_model": BASE_MODEL,
                "dimension": DIMENSION,
                "f": 0,
                "m": 0,
                "adapter_shape": ADAPTER_SHAPE,
            }
            for key, value in overrides.items():
                if key == "__drop__":
                    body.pop(value, None)
                else:
                    body[key] = value
            status, resp = server.request("POST", "/v1/federation/rounds", body)
            ck.check(f"invalid start ({label}) -> 400", status == 400, f"status={status} body={brief(resp)}")
            ck.check(
                f"invalid start ({label}) returns an error code",
                isinstance(resp, dict) and "error" in resp,
                brief(resp),
            )
            status, doc = get_round(server, round_id)
            ck.check(f"invalid start ({label}) creates no round (GET 404)", status == 404, f"status={status} body={brief(doc)}")

        # Recovery: a valid round on the same server still works.
        recovery_id = "neg-invalid-recovery"
        recovery_payloads = [fl_trainer.client_payload(c) for c in GOOD_TRIPLET]
        status, start = start_round(server, recovery_id, GOOD_TRIPLET, "fedavg")
        ck.check("recovery round created (201)", status == 201, f"status={status} body={brief(start)}")
        for payload in recovery_payloads:
            status, resp = submit_update(server, recovery_id, str(payload["client_id"]), payload["vector"], str(payload["digest"]))
            ck.check(f"recovery update {payload['client_id']} -> 202", status == 202, f"status={status} body={brief(resp)}")
        status, agg = complete_round(server, recovery_id)
        ck.check("recovery complete -> 200 aggregated", status == 200 and isinstance(agg, dict) and agg.get("status") == "aggregated", f"status={status} body={brief(agg)}")
        status, artifact = publish_round(server, recovery_id)
        ck.check("recovery publish -> 200", status == 200 and isinstance(artifact, dict) and "vector" in artifact, f"status={status} body={brief(artifact)}")


# --------------------------------------------------------------------------
# Scenario 5: determinism (fresh server, freshly trained clients, same ids).
# --------------------------------------------------------------------------


def _drive_fedavg_round(server: Server, round_id: str, clients: Sequence[str]) -> dict[str, object]:
    payloads = [fl_trainer.client_payload(c) for c in clients]
    for payload in payloads:
        fl_trainer.assert_payload_is_blind(payload)
    status, start = start_round(server, round_id, clients, "fedavg")
    if status != 201:
        raise RuntimeError(f"start failed: {status} {brief(start)}")
    for payload in payloads:
        status, resp = submit_update(server, round_id, str(payload["client_id"]), payload["vector"], str(payload["digest"]))
        if status != 202:
            raise RuntimeError(f"update {payload['client_id']} failed: {status} {brief(resp)}")
    status, agg = complete_round(server, round_id)
    if status != 200:
        raise RuntimeError(f"complete failed: {status} {brief(agg)}")
    status, artifact = publish_round(server, round_id)
    if status != 200:
        raise RuntimeError(f"publish failed: {status} {brief(artifact)}")
    return {
        "round_id": round_id,
        "payloads": payloads,
        "start": start,
        "aggregate": agg["aggregate"],
        "selected": agg["selected"],
        "digest": agg["digest"],
        "artifact": artifact,
        "doc": get_round(server, round_id)[1],
    }


def scenario_determinism(binary: Path, log_dir: Path, ck: Checker) -> None:
    clients = GOOD_TRIPLET
    with running_server(binary, log_dir, "scenario5-det-a") as server_a:
        first = _drive_fedavg_round(server_a, "fl-001", clients)
    with running_server(binary, log_dir, "scenario5-det-b") as server_b:
        second = _drive_fedavg_round(server_b, "fl-det-2", clients)

    ck.check("repeat run is a full 200/200/200 round", True, "both runs completed and published")
    ck.check(
        "aggregate bit-identical (ignore created_at)",
        first["aggregate"] == second["aggregate"],
        f"run1={fmt_vec(first['aggregate'])} run2={fmt_vec(second['aggregate'])} max_diff={max_abs_diff(first['aggregate'], second['aggregate']):.3e}",
    )
    ck.check("selected identical", first["selected"] == second["selected"], f"run1={first['selected']} run2={second['selected']}")
    ck.check(
        "artifact digest identical",
        first["digest"] == second["digest"],
        f"run1={first['digest']} run2={second['digest']}",
    )
    ck.check(
        "artifact vector identical",
        first["artifact"]["vector"] == second["artifact"]["vector"],
        f"run1={fmt_vec(first['artifact']['vector'])} run2={fmt_vec(second['artifact']['vector'])}",
    )
    ck.check(
        "freshly retrained clients reproduce identical payloads",
        first["payloads"] == second["payloads"],
        f"run1={[p['digest'] for p in first['payloads']]} run2={[p['digest'] for p in second['payloads']]}",
    )
    ck.check(
        "different round ids still produce the same artifact digest",
        first["artifact"]["digest"] == second["artifact"]["digest"],
        f"round1={first['round_id']} digest={first['artifact']['digest']} round2={second['round_id']} digest={second['artifact']['digest']}",
    )
    ck.check(
        "created_at differs (ignored) but statuses agree",
        first["start"].get("created_at") != second["start"].get("created_at")
        and first["doc"].get("status") == second["doc"].get("status") == "published",
        f"created_at run1={first['start'].get('created_at')} run2={second['start'].get('created_at')} statuses={first['doc'].get('status')}/{second['doc'].get('status')}",
    )


# --------------------------------------------------------------------------
# Scenario 6: data locality.
# --------------------------------------------------------------------------


def scenario_data_locality(binary: Path, log_dir: Path, ck: Checker) -> None:
    round_id = "fl-locality"
    clients = GOOD_QUINT
    payloads = [fl_trainer.client_payload(c) for c in clients]
    for payload in payloads:
        fl_trainer.assert_payload_is_blind(payload)

    locality_participants = ("c1", "c2", "c3", "c4")

    with running_server(binary, log_dir, "scenario6-locality") as server:
        status, start = start_round(server, round_id, locality_participants, "fedavg")
        ck.check("round created (201, 4 participants)", status == 201, f"status={status} body={brief(start)}")
        for payload in payloads[:3]:
            status, resp = submit_update(server, round_id, str(payload["client_id"]), payload["vector"], str(payload["digest"]))
            ck.check(f"update {payload['client_id']} -> 202", status == 202, f"status={status} body={brief(resp)}")
        # c4 never updates and c9 is not a participant: both must be rejected/left
        # incomplete, and the round must not publish a partial artifact.
        status, resp = submit_update(server, round_id, "c9", payloads[3]["vector"], payloads[3]["digest"])
        ck.check("update for non-participant c9 -> 409", status == 409, f"status={status} body={brief(resp)}")
        status, agg = complete_round(server, round_id)
        ck.check(
            "complete with missing c4 -> 409 missing_updates (not the rejected c9 error)",
            status == 409 and isinstance(agg, dict) and agg.get("error") == "missing_updates",
            f"status={status} body={brief(agg)}",
        )
        status, doc = get_round(server, round_id)
        ck.check(
            "incomplete round not published (3/4 accepted, no artifact)",
            status == 200 and isinstance(doc, dict) and doc.get("status") != "published" and doc.get("accepted") == 3,
            f"status={status} doc_status={(doc.get('status') if isinstance(doc, dict) else None)} accepted={(doc.get('accepted') if isinstance(doc, dict) else None)}",
        )
        # Rebuild a clean round for the artifact inspection.
        clean_id = "fl-locality-clean"
        status, start = start_round(server, clean_id, GOOD_TRIPLET, "fedavg")
        ck.check("clean round created (201)", status == 201, f"status={status} body={brief(start)}")
        clean_payloads = [fl_trainer.client_payload(c) for c in GOOD_TRIPLET]
        for payload in clean_payloads:
            status, resp = submit_update(server, clean_id, str(payload["client_id"]), payload["vector"], str(payload["digest"]))
            ck.check(f"clean update {payload['client_id']} -> 202", status == 202, f"status={status} body={brief(resp)}")
        status, agg = complete_round(server, clean_id)
        ck.check("clean complete -> 200 aggregated", status == 200 and isinstance(agg, dict) and agg.get("status") == "aggregated", f"status={status} body={brief(agg)}")
        status, artifact = publish_round(server, clean_id)
        ck.check("clean publish -> 200", status == 200 and isinstance(artifact, dict) and "vector" in artifact, f"status={status} body={brief(artifact)}")

        ck.check(
            "trainer payload keys are exactly client_id/vector/digest",
            all(set(payload) == {"client_id", "vector", "digest"} for payload in payloads + clean_payloads),
            brief(sorted(set(payloads[0]))),
        )
        ck.check(
            "trainer exposes the documented payload shape",
            fl_trainer.PAYLOAD_KEYS == {"client_id", "vector", "digest"},
            brief(sorted(fl_trainer.PAYLOAD_KEYS)),
        )
        try:
            fl_trainer.assert_payload_is_blind({**clean_payloads[0], "data": [[0.1, 0.2]]})
            ck.check("guard rejects a payload with an injected data key", False, "no AssertionError")
        except AssertionError:
            ck.check("guard rejects a payload with an injected data key", True)

        update_bodies = [
            json.loads(request["raw"])
            for request in server.requests
            if request["path"].endswith("/updates") and request["raw"]
        ]
        ck.check(
            "every coordinator update body is exactly 3 keys (client_id/vector/digest)",
            all(set(body) == {"client_id", "vector", "digest"} for body in update_bodies),
            f"update_bodies={len(update_bodies)}",
        )
        offenders = [r for r in server.requests if r["raw"] and has_data_keys(json.loads(r["raw"]))]
        ck.check("no coordinator request body carries data keys", not offenders, brief(offenders[:1]))
        ck.check(
            "published artifact has no data keys",
            not has_data_keys(artifact),
            brief(sorted(artifact)) if isinstance(artifact, dict) else brief(artifact),
        )
        ck.check(
            "published artifact keys are exactly the documented adapter artifact",
            isinstance(artifact, dict) and set(artifact) == ARTIFACT_KEYS,
            brief(sorted(artifact)) if isinstance(artifact, dict) else brief(artifact),
        )
        ck.check(
            "published artifact has no data keys (recursive)",
            isinstance(artifact, dict) and not has_data_keys(artifact),
            brief(sorted(artifact)),
        )
        status, doc = get_round(server, clean_id)
        ck.check("GET round -> 200", status == 200, f"status={status}")
        ck.check(
            "GET round has no data keys",
            isinstance(doc, dict) and not has_data_keys(doc),
            brief(sorted(doc)) if isinstance(doc, dict) else brief(doc),
        )
        ck.check(
            "start request carries no data keys",
            isinstance(start, dict) and not has_data_keys(start),
            brief(sorted(start)),
        )
        # The trainer's local data is genuinely local: it is not in the payload.
        ck.check(
            "trainer payload equals blind rebuild (no local data leaked)",
            clean_payloads[0]["vector"] == fl_trainer.update_vector(str(clean_payloads[0]["client_id"]))
            and clean_payloads[0]["digest"] == fl_trainer.update_digest(clean_payloads[0]["vector"]),
            brief(clean_payloads[0]["digest"]),
        )


# --------------------------------------------------------------------------
# Runner.
# --------------------------------------------------------------------------


SCENARIOS: list[tuple[str, Callable[[Path, Path, Checker], None]]] = [
    ("1. 3-client normal fedavg", scenario_normal_fedavg),
    ("2. 3-client median with valid-digest outlier", scenario_median_outlier),
    ("3. 5-client MultiKrum f=1 with outlier", scenario_multikrum_f1),
    ("4a. negative: bad digest", scenario_negative_bad_digest),
    ("4b. negative: non-finite value", scenario_negative_nonfinite),
    ("4c. negative: dimension mismatch", scenario_negative_dimension_mismatch),
    ("4d. negative: duplicate client", scenario_negative_duplicate_client),
    ("4e. negative: unknown participant", scenario_negative_unknown_participant),
    ("4f. negative: missing update at complete", scenario_negative_missing_update),
    ("4g. negative: publish before complete", scenario_negative_publish_before_complete),
    ("4h. negative: publish twice", scenario_negative_publish_twice),
    ("4i. negative: invalid strategy/parameters (+ recovery)", scenario_negative_invalid_parameters),
    ("5. determinism repeat of scenario 1", scenario_determinism),
    ("6. data locality", scenario_data_locality),
]


def build_server(binary: Path, repo: Path, wait: float) -> tuple[bool, str, str]:
    """Build the real Go coordinator; retry briefly while the coordinator lands.

    The contract's command (``go build ... ./control-plane/cmd/federationd``
    from the repo root) requires a root Go module; this repo has the module in
    ``control-plane/go.mod``, so fall back to building the same package from
    there when the root invocation fails with "cannot find main module".
    Returns (ok, error, command_used).
    """
    attempts: list[tuple[list[str], Path]] = [
        (["go", "build", "-o", str(binary), "./control-plane/cmd/federationd"], repo),
    ]
    control_plane = repo / "control-plane"
    if (control_plane / "go.mod").is_file():
        # The repo keeps the Go module in control-plane/go.mod, so the contract's
        # repo-root path only works with a root go.work/go.mod; build the same
        # package from the module directory as the fallback.
        attempts.append((["go", "build", "-o", str(binary), "./cmd/federationd"], control_plane))
    deadline = time.time() + wait
    last_error = ""
    while True:
        for command, cwd in attempts:
            if not cwd.is_dir():
                last_error = f"working directory does not exist: {cwd}"
                continue
            try:
                proc = subprocess.run(command, cwd=str(cwd), capture_output=True, text=True, timeout=120)
            except FileNotFoundError:
                return False, "go toolchain not found on PATH", ""
            except subprocess.TimeoutExpired:
                last_error = f"{' '.join(command)}: timed out after 120s"
                continue
            if proc.returncode == 0:
                return True, "", " ".join(command)
            last_error = (proc.stderr or proc.stdout or "").strip()
        if time.time() >= deadline:
            return False, last_error, ""
        time.sleep(2.0)


def run_all(binary: Path, log_dir: Path, results: Results) -> None:
    for name, scenario in SCENARIOS:
        print(f"\n=== {name} ===")
        ck = Checker(name, results)
        started = time.time()
        try:
            scenario(binary, log_dir, ck)
        except CheckFailed as exc:
            ck.failures.append(str(exc))
            print(f"[FAIL] {name} :: aborted: {exc}")
        except Exception as exc:  # noqa: BLE001 - harness must report, not traceback-only
            ck.failures.append(f"{name} :: unexpected {type(exc).__name__}: {exc}")
            print(f"[FAIL] {name} :: unexpected {type(exc).__name__}: {exc}")
        elapsed = time.time() - started
        if ck.failures:
            results.record_fail(name, f"{len(ck.failures)} check(s) failed; first: {ck.failures[0]}")
        else:
            results.record_pass(name)
        print(f"--- {ck.summary()} ({elapsed:.2f}s) ---")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Phase 3 FL Beta end-to-end acceptance harness (real Go federationd).")
    parser.add_argument("--repo", default=str(REPO_ROOT), help="repo root (default: parent of scripts/)")
    parser.add_argument("--binary", default="/tmp/federationd-under-test", help="built coordinator path")
    parser.add_argument("--build-wait", type=float, default=60.0, help="seconds to retry the Go build (default 60)")
    parser.add_argument("--keep-logs", action="store_true", help="keep the temp directory with server logs")
    args = parser.parse_args(argv)

    repo = Path(args.repo).resolve()
    binary = Path(args.binary).resolve()
    print("Phase 3 FL Beta acceptance harness")
    print(f"  repo:     {repo}")
    print(f"  binary:   {binary}")
    print(f"  python:   {sys.version.split()[0]}")
    print(f"  trainer:  {fl_trainer.__file__}")
    print(f"  model:    W={fl_trainer.W} A={fl_trainer.A} B_true={fl_trainer.B_TRUE} "
          f"steps={fl_trainer.DEFAULT_STEPS} lr={fl_trainer.DEFAULT_LR}")

    ok, build_error, build_cmd = build_server(binary, repo, args.build_wait)
    if not ok:
        print("\n[FAIL] cannot build the real Go coordinator", file=sys.stderr)
        print(f"  command: go build -o {binary} ./control-plane/cmd/federationd (cwd={repo})", file=sys.stderr)
        print(f"  error:   {build_error}", file=sys.stderr)
        print("  blocker: the Go federationd from the contract is not available/buildable; "
              "no mock or substitute was used.", file=sys.stderr)
        return 1

    print(f"built: {binary} ({binary.stat().st_size} bytes) via: {build_cmd}")

    results = Results()
    log_dir_obj = tempfile.TemporaryDirectory(prefix="fl-beta-acceptance-")
    log_dir = Path(log_dir_obj.name)
    try:
        run_all(binary, log_dir, results)
    finally:
        if args.keep_logs:
            print(f"\nlogs kept in: {log_dir}")
        else:
            log_dir_obj.cleanup()

    print("\n" + "=" * 72)
    print(f"SUMMARY: {len(results.passed)} passed, {len(results.failed)} failed, {len(results.notes)} note(s)")
    for note in results.notes:
        print(f"  NOTE: {note}")
    if results.failed:
        print("RESULT: FAIL")
        for failure in results.failed:
            print(f"  - {failure}")
        print("=" * 72)
        return 1
    print("RESULT: PASS - all required scenarios passed against the real Go federationd")
    print("=" * 72)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())