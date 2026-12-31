#!/usr/bin/env python3
"""Extensible robust-aggregation interface for the fed_eval toy harness.

Supported aggregators (see ``AGGREGATORS``):

* ``fedavg``       -- equal-weight mean of every active client (vulnerable baseline).
* ``fednova``      -- data-size-weighted mean (the 63-run matrix's FedNova row).
* ``multi-krum``   -- synchronous weight-space Multi-Krum selection, then a mean
  of the selected updates.  Existing behavior: ``k = n - f``, score = sum of the
  ``f + 1`` smallest distances to other clients, select the ``k`` lowest scores.
* ``coordinate-median`` -- per-coordinate median of every active client.
* ``trimmed-mean`` -- per-coordinate mean after dropping the ``f`` smallest and
  ``f`` largest values.

The interface is deliberately small so a new rule can be added without touching
the training loop: subclass :class:`Aggregator`, implement ``aggregate``, and
register the class in ``AGGREGATORS`` (or call ``register_aggregator``).  The
CLI and matrix runner read the registry, so an unregistered/unknown name fails
with a clear error instead of silently falling back to FedAvg.

Robustness scope: these are synchronous, single-round, weight-space rules on
in-process client states.  They are not a BFT proof, do not handle byzantine
model updates that are within the honest distance radius, and do not provide
Sybil resistance, privacy, or a production aggregation guarantee.  See
``P13_BYZANTINE_SYBIL.md`` and ``CLAIM_BOUNDARY.md``.
"""

from __future__ import annotations

import math
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Mapping, Sequence

import torch


# ---------------------------------------------------------------------------
# Result / interface
# ---------------------------------------------------------------------------


@dataclass
class AggregationResult:
    """Output of one aggregation rule.

    ``selected`` are indices into the input ``states`` list that were used to
    compute ``avg`` (for Multi-Krum these are the retained clients; for the
    mean/median/trimmed rules every active client is used, so it is the full
    range).  Multi-Krum uses the legacy score order for the average and
    recorded selection; the set is the retained clients.
    """

    avg: dict[str, torch.Tensor]
    selected: list[int]
    method: str
    f: int
    n: int
    dropped: list[int] = field(default_factory=list)
    #: Multi-Krum only: the retained indices in the legacy score order.  The
    #: average uses the sorted ``selected`` (bitwise-compatible with the old
    #: summation), while ``multi_krum_selected`` records this legacy order.
    selected_score_order: list[int] | None = None

    @property
    def used(self) -> list[int]:
        return self.selected


def _flat(state: Mapping[str, torch.Tensor]) -> torch.Tensor:
    return torch.cat([v.detach().reshape(-1) for v in state.values()])


def state_distance(a: Mapping[str, torch.Tensor], b: Mapping[str, torch.Tensor]) -> float:
    """L2 distance between two state dicts (same as the harness helper)."""
    return torch.norm(_flat(a) - _flat(b)).item()


def _average(
    states: Sequence[Mapping[str, torch.Tensor]],
    weights: Sequence[float] | None = None,
) -> dict[str, torch.Tensor]:
    """Weighted mean in float32, cast back to the first state's dtype.

    Matches the harness ``average_states`` semantics: equal weights by default,
    float32 accumulation, cast back to the first state dtype.
    """
    if not states:
        raise ValueError("aggregate() requires at least one client state")
    n = len(states)
    if weights is None:
        weights = [1.0 / n] * n
    if len(weights) != n:
        raise ValueError(f"weights length {len(weights)} != number of clients {n}")
    if any((not math.isfinite(float(w))) for w in weights):
        raise ValueError("weights must be finite")
    out: dict[str, torch.Tensor] = {}
    for key in states[0]:
        acc = torch.zeros_like(states[0][key], dtype=torch.float32)
        for w, s in zip(weights, states):
            acc += float(w) * s[key].to(torch.float32)
        out[key] = acc.to(states[0][key].dtype)
    return out


def _validate_states(states: Sequence[Mapping[str, torch.Tensor]]) -> None:
    if not states:
        raise ValueError("aggregate() requires at least one client state")
    keys = set(states[0])
    for i, s in enumerate(states[1:], start=1):
        if set(s) != keys:
            raise ValueError(f"client 0 and client {i} have different parameter keys")
        for k in keys:
            if s[k].shape != states[0][k].shape:
                raise ValueError(
                    f"client 0 and client {i} differ in shape for {k!r}: "
                    f"{tuple(states[0][k].shape)} vs {tuple(s[k].shape)}"
                )


def _median_stack(stack: torch.Tensor) -> torch.Tensor:
    """Element-wise median along dim 0; even counts average the two middle values."""
    n = stack.shape[0]
    sorted_stack, _ = torch.sort(stack, dim=0)
    if n % 2 == 1:
        return sorted_stack[n // 2]
    lo = sorted_stack[n // 2 - 1]
    hi = sorted_stack[n // 2]
    return (lo + hi) / 2


# ---------------------------------------------------------------------------
# Aggregators
# ---------------------------------------------------------------------------


class Aggregator(ABC):
    """Interface for one robust-aggregation rule.

    Subclasses implement :meth:`aggregate`.  ``f`` is the number of Byzantine
    clients assumed by the caller (it does not identify *which* clients are
    Byzantine; the caller passes the active list in a known order and records
    roles separately).  Implementations must not mutate ``states``.
    """

    name: str = "base"
    description: str = ""
    #: Whether the rule has a theoretical f < n/2 (or n >= 2f+1) requirement.
    requires_f_majority: bool = False

    @abstractmethod
    def aggregate(
        self,
        states: Sequence[Mapping[str, torch.Tensor]],
        f: int,
        weights: Sequence[float] | None = None,
    ) -> AggregationResult:
        """Return the aggregated state and the indices used."""

    def __repr__(self) -> str:  # pragma: no cover - debugging helper
        return f"{type(self).__name__}(name={self.name!r})"


class FedAvgAggregator(Aggregator):
    """Equal-weight (or supplied-weight) mean of every active client."""

    name = "fedavg"
    description = "Vulnerable equal-weight mean; no-BFT baseline."

    def aggregate(
        self,
        states: Sequence[Mapping[str, torch.Tensor]],
        f: int,
        weights: Sequence[float] | None = None,
    ) -> AggregationResult:
        _validate_states(states)
        n = len(states)
        if f < 0:
            raise ValueError(f"f must be non-negative, got {f}")
        avg = _average(states, weights)
        return AggregationResult(avg=avg, selected=list(range(n)), method=self.name, f=f, n=n)


class FedNovaAggregator(Aggregator):
    """Data-size-weighted mean (the 63-run FedNova aggregation)."""

    name = "fednova"
    description = "Data-size-weighted mean; requires weights from the caller."

    def aggregate(
        self,
        states: Sequence[Mapping[str, torch.Tensor]],
        f: int,
        weights: Sequence[float] | None = None,
    ) -> AggregationResult:
        _validate_states(states)
        n = len(states)
        if f < 0:
            raise ValueError(f"f must be non-negative, got {f}")
        if weights is None:
            raise ValueError("fednova requires per-client data-size weights")
        avg = _average(states, weights)
        return AggregationResult(avg=avg, selected=list(range(n)), method=self.name, f=f, n=n)


class MultiKrumAggregator(Aggregator):
    """Multi-Krum: select ``n - f`` updates close to the others, then average them."""

    name = "multi-krum"
    description = "Synchronous weight-space Multi-Krum (k = n - f); existing behavior."

    def aggregate(
        self,
        states: Sequence[Mapping[str, torch.Tensor]],
        f: int,
        weights: Sequence[float] | None = None,
    ) -> AggregationResult:
        _validate_states(states)
        n = len(states)
        if f < 0:
            raise ValueError(f"f must be non-negative, got {f}")
        if f >= n:
            raise ValueError(f"Multi-Krum requires f < n, got f={f}, n={n}")
        f_eff = min(f, n - 1)
        k = n - f_eff
        if k < 1:
            k = 1
        scores: list[float] = []
        for i in range(n):
            dists = sorted(
                state_distance(states[i], states[j]) for j in range(n) if j != i
            )
            # Existing Krum score: sum of the n - k + 1 = f_eff + 1 nearest.
            scores.append(sum(dists[: max(1, n - k + 1)]))
        order = sorted(range(n), key=lambda i: scores[i])
        selected_score = order[:k]
        selected = sorted(selected_score)
        avg = _average([states[i] for i in selected], None)
        return AggregationResult(
            avg=avg,
            selected=selected,
            method=self.name,
            f=f,
            n=n,
            dropped=[i for i in range(n) if i not in set(selected)],
            selected_score_order=list(selected_score),
        )


class CoordinateMedianAggregator(Aggregator):
    """Per-coordinate median of every active client."""

    name = "coordinate-median"
    description = "Per-coordinate median; requires f < n/2 for the usual guarantee."
    requires_f_majority = True

    def aggregate(
        self,
        states: Sequence[Mapping[str, torch.Tensor]],
        f: int,
        weights: Sequence[float] | None = None,
    ) -> AggregationResult:
        _validate_states(states)
        n = len(states)
        if f < 0:
            raise ValueError(f"f must be non-negative, got {f}")
        if self.requires_f_majority and 2 * f >= n:
            raise ValueError(
                "coordinate median requires f < n/2 for the usual robustness "
                f"guarantee; got f={f}, n={n}"
            )
        if weights is not None:
            # The median rule ignores weights; reject rather than silently ignore.
            raise ValueError("coordinate-median does not accept weights")
        out: dict[str, torch.Tensor] = {}
        for key in states[0]:
            stack = torch.stack([s[key] for s in states], dim=0)
            out[key] = _median_stack(stack).to(states[0][key].dtype)
        return AggregationResult(
            avg=out, selected=list(range(n)), method=self.name, f=f, n=n
        )


class TrimmedMeanAggregator(Aggregator):
    """Per-coordinate mean after dropping f smallest and f largest values."""

    name = "trimmed-mean"
    description = "Per-coordinate trimmed mean; requires n >= 2f + 1."
    requires_f_majority = True

    def aggregate(
        self,
        states: Sequence[Mapping[str, torch.Tensor]],
        f: int,
        weights: Sequence[float] | None = None,
    ) -> AggregationResult:
        _validate_states(states)
        n = len(states)
        if f < 0:
            raise ValueError(f"f must be non-negative, got {f}")
        if self.requires_f_majority and n < 2 * f + 1:
            raise ValueError(
                "trimmed mean requires n >= 2f + 1; "
                f"got f={f}, n={n} (need at least {2 * f + 1})"
            )
        if weights is not None:
            raise ValueError("trimmed-mean does not accept weights")
        out: dict[str, torch.Tensor] = {}
        for key in states[0]:
            stack = torch.stack([s[key] for s in states], dim=0)  # (n, *shape)
            sorted_stack, _ = torch.sort(stack, dim=0)
            trimmed = sorted_stack[f : n - f] if n - f > f else sorted_stack[f:]
            out[key] = trimmed.mean(dim=0).to(states[0][key].dtype)
        return AggregationResult(
            avg=out, selected=list(range(n)), method=self.name, f=f, n=n
        )


# ---------------------------------------------------------------------------
# Registry / extension point
# ---------------------------------------------------------------------------


AGGREGATORS: dict[str, type[Aggregator]] = {
    cls.name: cls
    for cls in (
        FedAvgAggregator,
        FedNovaAggregator,
        MultiKrumAggregator,
        CoordinateMedianAggregator,
        TrimmedMeanAggregator,
    )
}


def register_aggregator(cls: type[Aggregator]) -> type[Aggregator]:
    """Register an :class:`Aggregator` subclass by its ``name``.

    Extendable interface example::

        class SignedMeanAggregator(Aggregator):
            name = "signed-mean"
            def aggregate(self, states, f, weights=None):
                ...  # return AggregationResult(...)
        register_aggregator(SignedMeanAggregator)
    """
    if not (isinstance(cls, type) and issubclass(cls, Aggregator)):
        raise TypeError(f"{cls!r} is not an Aggregator subclass")
    if not getattr(cls, "name", None):
        raise ValueError(f"{cls.__name__} must set a non-empty class attribute 'name'")
    AGGREGATORS[cls.name] = cls
    return cls


def get_aggregator(name: str) -> Aggregator:
    """Return a new aggregator instance for ``name``.

    Raises ``ValueError`` listing the supported names for an unknown rule.  The
    matrix runner uses this so an unsupported combination fails explicitly
    instead of silently using FedAvg.
    """
    key = str(name).strip().lower()
    if key not in AGGREGATORS:
        supported = ", ".join(sorted(AGGREGATORS))
        raise ValueError(
            f"unsupported aggregator {name!r}; supported aggregators: {supported}"
        )
    return AGGREGATORS[key]()


def supported_aggregators() -> list[str]:
    return sorted(AGGREGATORS)


def multi_krum_select(
    models: Sequence[Mapping[str, torch.Tensor]], f: int = 1
) -> list[int]:
    """Existing Krum selection helper (kept as a module-level function).

    ``k = max(1, n - f)``; the score is the sum of the ``f + 1`` smallest
    distances to the other clients; the ``k`` lowest-scoring indices are
    returned in score order.  :class:`MultiKrumAggregator` sorts the selected
    indices before averaging to preserve the harness summation order.
    """
    n = len(models)
    k = max(1, n - f)
    scores: list[float] = []
    for i in range(n):
        dists = sorted(
            state_distance(models[i], models[j]) for j in range(n) if j != i
        )
        scores.append(sum(dists[: max(1, n - k + 1)]))
    order = sorted(range(n), key=lambda i: scores[i])
    return order[:k]


__all__ = [
    "Aggregator",
    "AggregationResult",
    "FedAvgAggregator",
    "FedNovaAggregator",
    "MultiKrumAggregator",
    "CoordinateMedianAggregator",
    "TrimmedMeanAggregator",
    "AGGREGATORS",
    "register_aggregator",
    "get_aggregator",
    "supported_aggregators",
    "multi_krum_select",
    "state_distance",
]