"""Native secure aggregation: a single-process protocol skeleton.

This module implements the *protocol logic* of a pairwise-masked secure
aggregation protocol (SecAgg-style) with modular arithmetic and X25519-derived
pairwise masks. It is a **skeleton**, not a production secure-aggregation
service:

* It runs in one process. The "network" is an in-process call graph, so it
  cannot demonstrate protection against a real network adversary, a real
  malicious server, or real dropped TCP connections.
* The coordinator orchestrates key exchange and sees every public key and every
  masked vector. In a real deployment the coordinator must not learn individual
  contributions; here the privacy properties are argued by construction but
  **not** empirically demonstrated, because every party is in one trust domain.
* Malicious clients are not defended against. A client can submit arbitrary
  integers, drop arbitrarily, or collude. There is no input validation, no
  robustness (no Krum/trimmed mean), and no accountability.
* Dropout is handled by **abort-and-retry**, not by secret-share
  reconstruction. A round whose masked submissions are incomplete is discarded
  and retried with a fresh live set; the global model is never updated from an
  incomplete round.

Protocol (per round, per attempt)
--------------------------------
1. *Register*: each live client generates an ephemeral X25519 keypair and
   publishes its public key. Clients that fail to register are excluded before
   any mask exists, so the aggregate is the plaintext mean over the registered
   set.
2. *Derive masks*: for every unordered pair (i, j) of the registered set, both
   clients derive the same seed from an X25519 Diffie-Hellman shared secret +
   HKDF, expanded deterministically to a uint32 mask vector. Client i adds
   ``+m_ij`` and client j subtracts ``-m_ij`` (mod 2^32). The masks of a
   complete registered set telescope to exactly zero mod 2^32.
3. *Submit*: each client sends ``quantize(update_i) + mask_i (mod 2^32)``.
4. *Aggregate*: the coordinator sums the uint32 vectors mod 2^32 and decodes
   two's-complement integers. If every registered client submitted, the sum
   equals the sum of the quantized plain updates exactly (mod 2^32), so the
   decoded mean equals the plaintext mean of the quantized values up to the
   fixed-point quantization/clipping error.
5. *Dropout after masks*: if any registered client fails to submit, the round
   is aborted (no global update) and retried with fresh keys and a fresh live
   set, up to ``max_attempts``. If all attempts fail, a
   :class:`SecAggRoundError` is raised; the caller must keep the previous global
   model.

Threat model (see P11_SECURE_AGGREGATION.md for the full text)
--------------------------------------------------------------
* Clients: honest-but-curious follow the protocol but may try to learn other
  clients' updates from the traffic they see. In this harness all clients are in
  one process, so this is not empirically tested.
* Server/coordinator: honest-but-curious. It sees masked uint32 vectors, public
  keys, and the final sum. It must not be able to recover individual updates
  from the masked vectors alone; that property is argued from the pairwise mask
  structure but not proven or tested against a real adversary here.
* Not protected: malicious/Byzantine clients (arbitrary values, Sybil identities,
  collusions), a malicious coordinator that can refuse messages or infer from
  side channels, and any endpoint compromise (a client that is fully compromised
  leaks its own update).
* Dropout: any registered client that does not submit invalidates the round.
  There is no reconstruction, so an adversary can force retries (liveness
  attack) by dropping; availability is limited by ``max_attempts``.

Not a DP mechanism: no noise is added and no privacy budget is tracked.
"""

from __future__ import annotations

import hashlib
import time
from dataclasses import dataclass, field
from typing import Callable, Iterable, Sequence

import torch

try:  # pragma: no cover - the import itself is the dependency check
    from cryptography.hazmat.primitives import hashes
    from cryptography.hazmat.primitives.asymmetric.x25519 import (
        X25519PrivateKey,
        X25519PublicKey,
    )
    from cryptography.hazmat.primitives.kdf.hkdf import HKDF
except ImportError as exc:  # pragma: no cover
    raise ImportError(
        "native_secagg requires the 'cryptography' package "
        "(pip install cryptography)."
    ) from exc


MODULUS = 1 << 32
MASK32 = MODULUS - 1
DEFAULT_Q_MAX = 1 << 24  # per-client clamp; keep n * Q_MAX < 2**31
_U32 = torch.uint32
_I64 = torch.int64


class SecAggError(RuntimeError):
    """Base class for native secure-aggregation failures."""


class SecAggRoundError(SecAggError):
    """A round could not be completed within the attempt budget."""


@dataclass
class NativeResult:
    """Outcome of one native secure-aggregation round."""

    aggregate: dict[str, torch.Tensor]
    live_ids: list[int]
    attempts: int
    dropped_before_masks: list[int]
    dropped_after_masks: list[int]
    aborted_attempts: int
    bytes_payload: int
    bytes_handshake: int
    quantization_max_abs_error: float
    elapsed_seconds: float
    mask_sum_is_zero_modulus: bool
    verified_against_plaintext: bool
    metadata: dict[str, object] = field(default_factory=dict)


def _u32(values: torch.Tensor) -> torch.Tensor:
    """Cast an int64 tensor to the uint32 two's-complement representation."""
    return (values.to(_I64) & MASK32).to(_U32)


def _signed_u32(total: torch.Tensor) -> torch.Tensor:
    """Interpret a uint32 tensor as signed int32 two's-complement."""
    raw = total.to(_I64)
    return raw - (MODULUS * (raw >= (1 << 31)).to(_I64))


def _expand_seed(seed: bytes, shape: torch.Size, chunk: int = 1 << 16) -> torch.Tensor:
    """Deterministically expand a seed to a uint32 tensor of ``shape``.

    Uses BLAKE2b in fixed-size chunks so expansion is reproducible across
    processes and independent of any global RNG.
    """
    n = 1
    for dim in shape:
        n *= int(dim)
    if n == 0:
        return torch.zeros(shape, dtype=_U32)
    out = torch.empty(n, dtype=_U32)
    flat = out.view(-1)
    # SHAKE256 is an XOF: any output length, deterministic, no digest_size cap.
    for offset in range(0, n, chunk):
        length = min(chunk, n - offset)
        digest = hashlib.shake_256(
            seed + offset.to_bytes(8, "little")
        ).digest(length * 4)
        flat[offset : offset + length] = torch.frombuffer(
            bytearray(digest), dtype=_U32
        )
    return out.reshape(shape)


def _pair_seed(
    my_sk: bytes,
    peer_pk: bytes,
    *,
    round_id: int,
    attempt: int,
    cid: int,
    peer_cid: int,
) -> bytes:
    """X25519 + HKDF-derived per-pair seed (both directions agree)."""
    shared = X25519PrivateKey.from_private_bytes(my_sk).exchange(
        X25519PublicKey.from_public_bytes(peer_pk)
    )
    info = (
        b"mohawk-secagg-v1"
        + b"|"
        + str(round_id).encode()
        + b"|"
        + str(attempt).encode()
        + b"|"
        + str(min(cid, peer_cid)).encode()
        + b"|"
        + str(max(cid, peer_cid)).encode()
    )
    return HKDF(
        algorithm=hashes.SHA256(), length=64, salt=None, info=info
    ).derive(shared)


@dataclass
class NativeClient:
    """One simulated client: ephemeral X25519 key, mask derivation, submission."""

    cid: int
    q_scale: float = 65536.0
    q_max: int = DEFAULT_Q_MAX

    def __post_init__(self) -> None:
        self._sk = X25519PrivateKey.generate()
        self._sk_bytes = self._sk.private_bytes_raw()
        self._pk = self._sk.public_key().public_bytes_raw()

    @property
    def public_key(self) -> bytes:
        return self._pk

    def quantize(self, state: dict[str, torch.Tensor]) -> dict[str, torch.Tensor]:
        """Fixed-point quantize; floating tensors use ``q_scale``, others scale 1."""
        out: dict[str, torch.Tensor] = {}
        for key, value in state.items():
            if value.is_floating_point():
                scaled = value.detach().to(torch.float64) * self.q_scale
                scaled = torch.clamp(scaled, -float(self.q_max), float(self.q_max))
                q = torch.round(scaled).to(_I64)
            else:
                q = value.detach().to(_I64).clamp(-self.q_max, self.q_max)
            out[key] = _u32(q)
        return out

    def masked_update(
        self,
        state: dict[str, torch.Tensor],
        peers: Sequence[tuple[int, bytes]],
        *,
        round_id: int,
        attempt: int,
    ) -> dict[str, torch.Tensor]:
        """Return ``quantize(state) + mask_i (mod 2^32)`` for every tensor."""
        quantized = self.quantize(state)
        masked: dict[str, torch.Tensor] = {}
        for key, q in quantized.items():
            value = state[key]
            if not value.is_floating_point():
                # Non-float buffers carry no mask (protocol constants).
                masked[key] = q
                continue
            acc = torch.zeros_like(q).to(_I64)
            for peer_cid, peer_pk in peers:
                sign = 1 if self.cid < peer_cid else -1
                seed = _pair_seed(
                    self._sk_bytes,
                    peer_pk,
                    round_id=round_id,
                    attempt=attempt,
                    cid=self.cid,
                    peer_cid=peer_cid,
                )
                m = _expand_seed(seed, value.shape).to(_I64)
                if sign < 0:
                    m = (-m) & MASK32
                acc = (acc + m) & MASK32
            masked[key] = _u32(acc + q.to(_I64))
        return masked


def _u32_sum(parts: Sequence[dict[str, torch.Tensor]]) -> dict[str, torch.Tensor]:
    """Sum uint32 tensors mod 2^32 (int64 accumulation, explicit wrap)."""
    if not parts:
        raise SecAggError("cannot sum zero submissions")
    total: dict[str, torch.Tensor] = {}
    for key in parts[0]:
        acc = torch.zeros_like(parts[0][key].to(_I64))
        for part in parts:
            acc = (acc + part[key].to(_I64)) & MASK32
        total[key] = acc.to(_U32)
    return total


DropoutFn = Callable[[int, int, list[int]], set[int]]


def native_secagg_aggregate(
    states: Sequence[dict[str, torch.Tensor]],
    *,
    round_id: int,
    q_scale: float = 65536.0,
    q_max: int = DEFAULT_Q_MAX,
    drop_before_masks: Iterable[int] = (),
    dropout_fn: DropoutFn | None = None,
    max_attempts: int = 3,
    verify: bool = True,
) -> NativeResult:
    """Run one native secure-aggregation round.

    Parameters
    ----------
    states:
        Per-client parameter states, in client order.
    round_id:
        Round identifier mixed into every mask seed; must be unique per round so
        masks are not reused across rounds.
    drop_before_masks:
        Client ids that fail to register; excluded before any mask exists, so
        the result is the plaintext mean over the registered set.
    dropout_fn:
        ``(round_id, attempt, live_ids) -> set[int]`` of clients that fail to
        submit *after* contributing masks. A non-empty result aborts the attempt
        (the incomplete round is discarded) and triggers a retry.
    max_attempts:
        Abort-and-retry budget. If every attempt aborts, raises
        :class:`SecAggRoundError`.
    verify:
        Harness self-check: recompute the plaintext quantized mean with the same
        primitives and assert exact agreement. In a deployment this would be
        disabled (the coordinator must not see plaintexts); it is a correctness
        check for this skeleton, not a security feature.

    Returns
    -------
    NativeResult
        The decoded mean over the final live set plus accounting metadata.

    Raises
    ------
    SecAggRoundError
        If no attempt completes within ``max_attempts``.
    """
    states = list(states)
    if not states:
        raise SecAggError("native_secagg_aggregate received no clients")
    n = len(states)
    dropped_before = sorted(int(c) for c in drop_before_masks)
    if n * q_max >= (1 << 31):
        raise SecAggError(
            f"unsafe aggregation bounds: n_clients={n} * q_max={q_max} >= 2**31; "
            "reduce q_max or the client count so the modular sum decodes to the "
            "true signed sum"
        )
    for c in dropped_before:
        if c < 0 or c >= n:
            raise SecAggError(f"drop_before_masks contains invalid client id {c}")

    started = time.perf_counter()
    last_live: list[int] = []
    aborted_drops: list[list[int]] = []
    for attempt in range(1, max_attempts + 1):
        live = [c for c in range(n) if c not in set(dropped_before)]
        if dropout_fn is not None:
            drop_after = dropout_fn(round_id, attempt, list(live))
            if drop_after:
                last_live = list(live)
                aborted_drops.append(sorted(drop_after))
                continue
        else:
            drop_after = set()
        if not live:
            last_live = []
            continue

        clients = [NativeClient(cid=c, q_scale=q_scale, q_max=q_max) for c in live]
        public_keys = [client.public_key for client in clients]
        peer_lists: list[list[tuple[int, bytes]]] = [
            [(live[j], public_keys[j]) for j in range(len(live)) if j != i]
            for i in range(len(live))
        ]

        masked = [
            clients[i].masked_update(
                states[live[i]], peer_lists[i], round_id=round_id, attempt=attempt
            )
            for i in range(len(live))
        ]
        total = _u32_sum(masked)

        # Exactness self-check: the masked sum must equal the quantized plain
        # sum mod 2^32 (i.e. the pairwise masks telescope to zero).
        quantized_live = [
            NativeClient(cid=c, q_scale=q_scale, q_max=q_max).quantize(states[c])
            for c in live
        ]
        plain_total = _u32_sum(quantized_live)
        masks_canceled = all(
            # PyTorch does not implement torch.equal for uint32; cast to int64
            # (values are bounded by n*q_max < 2**31) to keep the exactness check.
            torch.equal(total[key].to(torch.int64), plain_total[key].to(torch.int64))
            for key in total
        )

        aggregate: dict[str, torch.Tensor] = {}
        quant_error = 0.0
        for key, value in total.items():
            signed = _signed_u32(value)
            src = states[live[0]][key]
            if src.is_floating_point():
                scale = q_scale
                decoded = signed.to(torch.float64) / scale / len(live)
                aggregate[key] = decoded.to(src.dtype)
                raw_mean = torch.stack(
                    [states[c][key].detach().to(torch.float64) for c in live]
                ).mean(dim=0)
                if decoded.numel():
                    quant_error = max(
                        quant_error,
                        float((decoded - raw_mean).abs().max()),
                    )
            else:
                aggregate[key] = torch.round(signed.to(torch.float64) / len(live)).to(src.dtype)

        bytes_payload = sum(
            states[live[i]][k].numel() * 4
            for i in range(len(live))
            for k in states[live[i]]
        )
        bytes_handshake = len(live) * 32 + len(live) * (len(live) - 1) * 32

        verified = bool(masks_canceled)
        if verify:
            # End-to-end check against the unquantized plaintext mean. The
            # aggregate must match up to the fixed-point rounding bound
            # (0.5 / q_scale per element), not just against the quantized sum.
            raw_mean: dict[str, torch.Tensor] = {}
            for key in total:
                src = states[live[0]][key]
                if src.is_floating_point():
                    raw_mean[key] = torch.stack(
                        [states[c][key].detach().to(torch.float64) for c in live]
                    ).mean(dim=0).to(src.dtype)
            bound = 0.5 / q_scale
            verified = masks_canceled and all(
                torch.allclose(
                    aggregate[key].to(torch.float64),
                    raw_mean[key].to(torch.float64),
                    rtol=0.0,
                    atol=bound,
                )
                for key in raw_mean
            )

        return NativeResult(
            aggregate=aggregate,
            live_ids=list(live),
            attempts=attempt,
            dropped_before_masks=dropped_before,
            dropped_after_masks=sorted(
                {c for drops in aborted_drops for c in drops}
            ),
            aborted_attempts=len(aborted_drops),
            bytes_payload=int(bytes_payload),
            bytes_handshake=int(bytes_handshake),
            quantization_max_abs_error=quant_error,
            elapsed_seconds=time.perf_counter() - started,
            mask_sum_is_zero_modulus=masks_canceled,
            verified_against_plaintext=verified,
            metadata={
                "round_id": round_id,
                "attempt": attempt,
                "q_scale": q_scale,
                "q_max": q_max,
                "n_clients": n,
                "n_live": len(live),
                "protocol": "native_secagg-skeleton",
            },
        )

    raise SecAggRoundError(
        f"native_secagg round {round_id} aborted after {max_attempts} attempt(s); "
        f"last live set: {last_live or 'none'}"
    )