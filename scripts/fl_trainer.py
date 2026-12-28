#!/usr/bin/env python3
"""Phase 3 FL Beta reference trainer and engine (Python stdlib only).

Tiny LoRA-style reference model::

    W = [0.7, -0.4]                 fixed base weights (1x2)
    A = [[1.0, 0.3], [0.2, 0.9]]    fixed basis (2x2)
    B = [0.0, 0.0]                  trainable adapter (1x2, flattened to 2 floats)

    prediction(x) = W.x + B.A.x
    target(x)     = W.x + B_true.A.x     with B_true = [1.5, -0.8]

Each client trains ``B`` locally on deterministic local data with SGD.  Only
the flat 2-float update and its SHA-256 digest leave the client; no local data
is ever part of a payload.  The published aggregate ``B`` is applied by
:class:`ReferenceEngine` against the same ``W``/``A`` (not the Rust Ghostlink
engine, which is a tracked gate blocker).

Pure stdlib: math/hashlib/struct/json/argparse.  No numpy, no torch.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import struct
import sys
from typing import Callable, Iterable, Sequence

# --------------------------------------------------------------------------
# Fixed reference model (contract: "Reference trainer / engine").
# --------------------------------------------------------------------------

W: tuple[float, float] = (0.7, -0.4)
A: tuple[tuple[float, float], tuple[float, float]] = ((1.0, 0.3), (0.2, 0.9))
B_TRUE: tuple[float, float] = (1.5, -0.8)

DIMENSION = 2
ADAPTER_SHAPE: dict[str, list[int]] = {"a": [2, 2], "b": [1, 2]}
BASE_MODEL = "tiny-lora-v0"

DEFAULT_STEPS = 500
DEFAULT_LR = 0.1
TRAIN_SAMPLES = 16
HOLDOUT_SAMPLES = 8

DEFAULT_CLIENTS: tuple[str, ...] = ("c1", "c2", "c3")

#: The only keys a client payload may carry (contract: client_id/vector/digest).
PAYLOAD_KEYS = frozenset({"client_id", "vector", "digest"})

#: Keys that must never appear in a payload or in a coordinator request/artifact.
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
        "train",
        "holdout",
        "x",
        "y",
        "inputs",
        "targets",
    }
)

DATA_VERSION = "fl-beta-v1"


# --------------------------------------------------------------------------
# Local deterministic data (never leaves the client).
# --------------------------------------------------------------------------


def _unit(client_id: str, index: int, salt: str) -> float:
    """Deterministic pseudo-uniform in [0, 1) from a SHA-256 of the inputs."""
    seed = f"{client_id}\x1f{index}\x1f{salt}\x1f{DATA_VERSION}".encode()
    digest = hashlib.sha256(seed).digest()
    return int.from_bytes(digest[:8], "big") / 2.0 ** 64


def _sample(client_id: str, index: int) -> tuple[tuple[float, float], float]:
    """One deterministic (x, y) pair: x in [-1, 1)^2, tiny fixed noise on y."""
    x1 = 2.0 * _unit(client_id, index, "x1") - 1.0
    x2 = 2.0 * _unit(client_id, index, "x2") - 1.0
    noise = 1e-6 * ((_unit(client_id, index, "noise1") - 0.5) + (_unit(client_id, index, "noise2") - 0.5))
    x = (x1, x2)
    return x, target(x) + noise


def client_dataset(
    client_id: str,
    n_train: int = TRAIN_SAMPLES,
    n_holdout: int = HOLDOUT_SAMPLES,
) -> dict[str, object]:
    """Deterministic local data for one client.

    Returns ``{"client_id", "train": [(x, y), ...], "holdout": [(x, y), ...]}``.
    The held-out split is the tail of the same deterministic stream, so it is
    never used for training.
    """
    train = [_sample(client_id, i) for i in range(n_train)]
    holdout = [_sample(client_id, n_train + i) for i in range(n_holdout)]
    return {"client_id": client_id, "train": train, "holdout": holdout}


# --------------------------------------------------------------------------
# Model math.
# --------------------------------------------------------------------------


def apply_A(x: Sequence[float]) -> tuple[float, float]:
    """Return A·x for the fixed 2x2 basis A."""
    x0, x1 = float(x[0]), float(x[1])
    return (A[0][0] * x0 + A[0][1] * x1, A[1][0] * x0 + A[1][1] * x1)


def predict(B: Sequence[float], x: Sequence[float]) -> float:
    """W·x + B·A·x with the fixed base weights and basis."""
    ax = apply_A(x)
    return (W[0] * float(x[0]) + W[1] * float(x[1])) + (
        float(B[0]) * ax[0] + float(B[1]) * ax[1]
    )


def target(x: Sequence[float]) -> float:
    """W·x + B_true·A·x, the client's local regression target."""
    ax = apply_A(x)
    return (W[0] * float(x[0]) + W[1] * float(x[1])) + (
        B_TRUE[0] * ax[0] + B_TRUE[1] * ax[1]
    )


# --------------------------------------------------------------------------
# Local SGD training.
# --------------------------------------------------------------------------


def train_B(
    client_id: str,
    steps: int = DEFAULT_STEPS,
    lr: float = DEFAULT_LR,
    n_train: int = TRAIN_SAMPLES,
) -> list[float]:
    """Train the flat adapter B locally with deterministic per-sample SGD.

    Fixed sample order, fixed lr, fixed step count; no randomness beyond the
    deterministic local data.  Returns the flat 2-float B (the update vector).
    """
    data = client_dataset(client_id, n_train=n_train)
    B = [0.0, 0.0]
    steps = int(steps)
    if steps < 0:
        raise ValueError("steps must be non-negative")
    if lr <= 0.0:
        raise ValueError("lr must be positive")
    for _ in range(steps):
        for x, y in data["train"]:  # type: ignore[misc]
            ax = apply_A(x)
            err = predict(B, x) - y
            B[0] -= lr * 2.0 * err * ax[0]
            B[1] -= lr * 2.0 * err * ax[1]
    return B


def update_vector(
    client_id: str,
    steps: int = DEFAULT_STEPS,
    lr: float = DEFAULT_LR,
    n_train: int = TRAIN_SAMPLES,
) -> list[float]:
    """Flat trainable B (the update vector) for one client."""
    return train_B(client_id, steps=steps, lr=lr, n_train=n_train)


# --------------------------------------------------------------------------
# Digest: sha256 over little-endian float64 bytes of the update vector.
# --------------------------------------------------------------------------


def vector_bytes(vector: Iterable[float]) -> bytes:
    """Pack a finite 2-float vector as little-endian float64 bytes."""
    values = [float(v) for v in vector]
    if len(values) != DIMENSION:
        raise ValueError(f"expected {DIMENSION} floats, got {len(values)}")
    if not all(math.isfinite(v) for v in values):
        raise ValueError("vector must be finite")
    return b"".join(struct.pack("<d", v) for v in values)


def update_digest(vector: Iterable[float]) -> str:
    """``sha256:`` + hex SHA-256 over little-endian float64 bytes of vector."""
    return "sha256:" + hashlib.sha256(vector_bytes(vector)).hexdigest()


def client_payload(
    client_id: str,
    steps: int = DEFAULT_STEPS,
    lr: float = DEFAULT_LR,
    n_train: int = TRAIN_SAMPLES,
) -> dict[str, object]:
    """The blind payload a client sends: client_id/vector/digest only.

    Trains B locally, then returns exactly the three documented keys.  Local
    data is never included (see :func:`assert_payload_is_blind`).
    """
    vector = train_B(client_id, steps=steps, lr=lr, n_train=n_train)
    return {"client_id": client_id, "vector": vector, "digest": update_digest(vector)}


# --------------------------------------------------------------------------
# Blindness guards.
# --------------------------------------------------------------------------


def assert_no_data_keys(obj: object, context: str = "document") -> None:
    """Raise AssertionError if *obj* (dict/list tree) carries any data key."""
    if isinstance(obj, dict):
        for key, value in obj.items():
            if not isinstance(key, str):
                continue
            if key in DATA_KEYS or key.endswith("_data") or key.startswith("local_"):
                raise AssertionError(f"{context}: data-bearing key {key!r} found")
            assert_no_data_keys(value, f"{context}.{key}")
    elif isinstance(obj, (list, tuple)):
        for item in obj:
            assert_no_data_keys(item, context)


def assert_payload_is_blind(payload: object, context: str = "payload") -> dict[str, object]:
    """Assert *payload* is exactly {client_id, vector, digest} with a valid digest.

    Raises AssertionError on any extra key (e.g. local data), wrong vector
    length, non-finite value, or a digest that does not match the vector.
    """
    if not isinstance(payload, dict):
        raise AssertionError(f"{context}: payload must be a JSON object, got {type(payload).__name__}")
    keys = set(payload)
    missing = PAYLOAD_KEYS - keys
    extra = keys - PAYLOAD_KEYS
    if missing or extra:
        raise AssertionError(
            f"{context}: payload keys {sorted(keys)} != {sorted(PAYLOAD_KEYS)} "
            f"(missing={sorted(missing)}, extra={sorted(extra)})"
        )
    client_id = payload["client_id"]
    if not isinstance(client_id, str) or not client_id:
        raise AssertionError(f"{context}: client_id must be a non-empty string")
    vector = payload["vector"]
    if not isinstance(vector, list) or len(vector) != DIMENSION:
        raise AssertionError(f"{context}: vector must be a list of {DIMENSION} floats, got {vector!r}")
    for value in vector:
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise AssertionError(f"{context}: vector entries must be numbers, got {vector!r}")
        if not math.isfinite(float(value)):
            raise AssertionError(f"{context}: vector contains non-finite value {value!r}")
    digest = payload["digest"]
    if not isinstance(digest, str) or not digest.startswith("sha256:"):
        raise AssertionError(f"{context}: digest must be 'sha256:<hex>', got {digest!r}")
    expected = update_digest(vector)
    if digest != expected:
        raise AssertionError(f"{context}: digest mismatch (sent {digest}, computed {expected})")
    assert_no_data_keys(payload, context)
    return payload


# --------------------------------------------------------------------------
# Reference engine: apply a published B to the base model, compute held-out MSE.
# --------------------------------------------------------------------------


class ReferenceEngine:
    """Applies a published adapter B to the fixed base model and scores MSE."""

    def __init__(
        self,
        W: Sequence[float] = W,
        A: Sequence[Sequence[float]] = A,
        b_true: Sequence[float] = B_TRUE,
    ) -> None:
        self.W = (float(W[0]), float(W[1]))
        self.A = ((float(A[0][0]), float(A[0][1])), (float(A[1][0]), float(A[1][1])))
        self.b_true = (float(b_true[0]), float(b_true[1]))

    def _apply_A(self, x: Sequence[float]) -> tuple[float, float]:
        x0, x1 = float(x[0]), float(x[1])
        return (
            self.A[0][0] * x0 + self.A[0][1] * x1,
            self.A[1][0] * x0 + self.A[1][1] * x1,
        )

    def predict(self, B: Sequence[float], x: Sequence[float]) -> float:
        ax = self._apply_A(x)
        return (self.W[0] * float(x[0]) + self.W[1] * float(x[1])) + (
            float(B[0]) * ax[0] + float(B[1]) * ax[1]
        )

    def apply(self, B: Sequence[float]) -> Callable[[Sequence[float]], float]:
        """Return the base model with adapter B applied: ``x -> prediction``."""
        b = (float(B[0]), float(B[1]))

        def model(x: Sequence[float]) -> float:
            return self.predict(b, x)

        model.adapter_B = b  # type: ignore[attr-defined]
        return model

    def mse(self, B: Sequence[float], samples: Iterable[tuple[Sequence[float], float]]) -> float:
        data = list(samples)
        if not data:
            raise ValueError("mse requires at least one sample")
        return sum((self.predict(B, x) - y) ** 2 for x, y in data) / len(data)

    def held_out_mse(
        self,
        B: Sequence[float],
        clients: Sequence[str] = DEFAULT_CLIENTS,
        n_train: int = TRAIN_SAMPLES,
        n_holdout: int = HOLDOUT_SAMPLES,
    ) -> float:
        """Mean held-out MSE over the given clients' deterministic holdouts."""
        if not clients:
            raise ValueError("clients must be non-empty")
        total = 0.0
        for client_id in clients:
            holdout = client_dataset(client_id, n_train=n_train, n_holdout=n_holdout)["holdout"]
            total += self.mse(B, holdout)  # type: ignore[arg-type]
        return total / len(clients)

    def base_mse(
        self,
        clients: Sequence[str] = DEFAULT_CLIENTS,
        n_train: int = TRAIN_SAMPLES,
        n_holdout: int = HOLDOUT_SAMPLES,
    ) -> float:
        """Held-out MSE of the base model (B = 0), i.e. before any update."""
        return self.held_out_mse([0.0, 0.0], clients, n_train=n_train, n_holdout=n_holdout)


# Backwards/ergonomics alias.
engine = ReferenceEngine()


def held_out_mse(B: Sequence[float], clients: Sequence[str] = DEFAULT_CLIENTS) -> float:
    """Module-level convenience wrapper around :class:`ReferenceEngine`."""
    return ReferenceEngine().held_out_mse(B, clients)


def base_mse(clients: Sequence[str] = DEFAULT_CLIENTS) -> float:
    """Module-level convenience wrapper for the base (B=0) held-out MSE."""
    return ReferenceEngine().base_mse(clients)


# --------------------------------------------------------------------------
# Self-test / CLI.
# --------------------------------------------------------------------------


def _self_test() -> int:
    failures: list[str] = []

    def check(label: str, condition: bool, detail: str = "") -> None:
        if condition:
            print(f"[PASS] trainer: {label}" + (f" - {detail}" if detail else ""))
        else:
            failures.append(label)
            print(f"[FAIL] trainer: {label}" + (f" - {detail}" if detail else ""))

    # Digest is SHA-256 over little-endian float64 bytes.
    vector = [0.25, -1.5]
    expected = "sha256:" + hashlib.sha256(
        struct.pack("<d", 0.25) + struct.pack("<d", -1.5)
    ).hexdigest()
    check("digest matches little-endian float64 bytes", update_digest(vector) == expected, expected)
    check("digest is deterministic", update_digest(vector) == update_digest(list(vector)))

    # Payloads are blind and self-consistent.
    payload = client_payload("c1")
    try:
        assert_payload_is_blind(payload)
        check("payload has only client_id/vector/digest and a valid digest", True)
    except AssertionError as exc:
        check("payload has only client_id/vector/digest and a valid digest", False, str(exc))
    try:
        bad = dict(payload)
        bad["data"] = [[0.1, 0.2]]
        assert_payload_is_blind(bad)
        check("guard rejects payloads carrying data", False, "no AssertionError")
    except AssertionError:
        check("guard rejects payloads carrying data", True)

    # Training converges on the reference target.
    B = train_B("c1")
    check("update vector is flat B of length 2", len(B) == 2, str(B))
    check("local SGD reaches B_true", max(abs(B[i] - B_TRUE[i]) for i in range(2)) < 1e-6, str(B))

    # Held-out MSE improvement and the base comparison.
    engine = ReferenceEngine()
    base = engine.base_mse()
    with_true = engine.held_out_mse(B_TRUE)
    with_local = engine.held_out_mse(B)
    check("held-out MSE with B_true < base MSE", with_true < base, f"{with_true:.6e} < {base:.6e}")
    check("held-out MSE with local B < base MSE", with_local < base, f"{with_local:.6e} < {base:.6e}")
    check("held-out MSE with B_true is tiny", with_true < 1e-12, f"{with_true:.6e}")

    # Data locality: dataset is local, payload has no data keys.
    data = client_dataset("c1")
    check("local dataset has train/holdout only", set(data) == {"client_id", "train", "holdout"})
    check("local dataset is deterministic", client_dataset("c1") == data)

    if failures:
        print(f"\nSELFTEST FAIL ({len(failures)} check(s)): {failures}", file=sys.stderr)
        return 1
    print("\nSELFTEST PASS")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Phase 3 FL Beta reference trainer (stdlib only)."
    )
    parser.add_argument(
        "--client",
        action="append",
        default=None,
        help="client id to train (repeatable); default: c1",
    )
    parser.add_argument("--steps", type=int, default=DEFAULT_STEPS, help="SGD steps (default 500)")
    parser.add_argument("--lr", type=float, default=DEFAULT_LR, help="SGD lr (default 0.1)")
    parser.add_argument("--json", action="store_true", help="print JSON payloads")
    parser.add_argument("--self-test", action="store_true", help="run internal checks and exit")
    args = parser.parse_args(argv)

    if args.self_test:
        return _self_test()

    clients = args.client or ["c1"]
    payloads = [client_payload(cid, steps=args.steps, lr=args.lr) for cid in clients]
    for payload in payloads:
        assert_payload_is_blind(payload)

    if args.json:
        print(json.dumps(payloads, indent=2, sort_keys=True))
        return 0

    engine = ReferenceEngine()
    base = engine.base_mse()
    for payload in payloads:
        B = payload["vector"]
        mse = engine.held_out_mse(B, [str(payload["client_id"])])
        print(
            f"client={payload['client_id']} B=[{B[0]:.12f}, {B[1]:.12f}] "
            f"digest={payload['digest']} holdout_mse={mse:.6e} base_mse={base:.6e}"
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())