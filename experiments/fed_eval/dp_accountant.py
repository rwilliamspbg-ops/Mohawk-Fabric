#!/usr/bin/env python3
"""Sampling-aware RDP accountant for the harness's client-side DP-SGD mode.

This is a self-contained implementation of the Rényi DP account for the
sampled Gaussian mechanism (SGM), following the standard formulation used by
Opacus / TensorFlow Privacy (Mironov, Talwar & Zhang, 2019; Abadi et al., 2016):

    RDP(alpha) of the sampled Gaussian mechanism with sampling probability q
    and noise multiplier sigma is computed from the integer-order expression

        log A_alpha = log sum_{i=0}^{alpha} binom(alpha, i)
                      * q^i * (1-q)^(alpha-i)
                      * exp((i^2 - i) / (2 sigma^2))

        RDP(alpha) = log A_alpha / (alpha - 1)

and the per-step Gaussian mechanism is alpha / (2 sigma^2) when q == 1.  The
composition over ``steps`` mechanisms multiplies RDP by ``steps``.  The final
(epsilon, delta) conversion uses the tight Balle et al. (2020) conversion

    epsilon = min_alpha RDP(alpha) - (log(delta) + log(alpha)) / (alpha - 1)
              + log((alpha - 1) / alpha)

Integer orders 2..max_order are used by default.  This module has no third-party
dependencies (math only) and is deterministic: the same inputs always produce
the same epsilon and optimal order.  It does not model privacy amplification by
shuffling, dropout, or aggregation; those are out of scope and must not be
assumed.

The accountant is for the mechanism actually run in ``dp_sgd`` mode: per-example
clipped gradients summed, Gaussian noise with std ``sigma * C`` added to the
sum, and a Poisson-sampled batch with probability ``q``.  It is not applicable
to the legacy update-noise mode, which has no accountant and reports no epsilon.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Iterable, Sequence


def _log_add(logx: float, logy: float) -> float:
    """Stable log(exp(logx) + exp(logy)); -inf is an empty sum."""
    a, b = (logx, logy) if logx <= logy else (logy, logx)
    if a == -math.inf:
        return b
    return b + math.log1p(math.exp(a - b))


def _log_comb(n: int, k: int) -> float:
    """log(binomial(n, k)) for non-negative integers, via lgamma."""
    if k < 0 or k > n:
        return -math.inf
    return (
        math.lgamma(n + 1)
        - math.lgamma(k + 1)
        - math.lgamma(n - k + 1)
    )


def _log_a_int(q: float, sigma: float, alpha: int) -> float:
    """log A_alpha for integer alpha >= 1 (Mironov et al. 2019, Sec. 3.3)."""
    log_a = -math.inf
    log_q = math.log(q)
    log_1mq = math.log1p(-q)
    for i in range(alpha + 1):
        log_coef = _log_comb(alpha, i) + i * log_q + (alpha - i) * log_1mq
        s = log_coef + (i * i - i) / (2.0 * sigma * sigma)
        log_a = _log_add(log_a, s)
    return float(log_a)


def rdp_sampled_gaussian(q: float, sigma: float, alpha: float) -> float:
    """RDP at order ``alpha`` of one sampled Gaussian mechanism.

    Parameters
    ----------
    q:
        Poisson sampling probability per example (0 < q <= 1).
    sigma:
        Noise multiplier: noise std / clipping norm C.  Must be > 0.
    alpha:
        RDP order.  Integer values >= 2 are supported; fractional orders are
        rejected so this module needs no SciPy/special functions.

    Returns
    -------
    float
        RDP at ``alpha``, or ``inf`` when sigma == 0 (no privacy).
    """
    if not (0.0 < q <= 1.0):
        raise ValueError(f"sampling probability q must be in (0, 1], got {q}")
    if sigma <= 0.0:
        return math.inf
    if not math.isfinite(alpha) or alpha < 2:
        raise ValueError(f"RDP order alpha must be finite and >= 2, got {alpha}")
    if float(alpha).is_integer():
        alpha_i = int(alpha)
        if q == 1.0:
            # Exactly the Gaussian mechanism: the binomial terms with k < alpha
            # carry a (1-q) factor and vanish, leaving exp((alpha^2-alpha)/(2σ²)).
            return alpha_i / (2.0 * sigma * sigma)
        return _log_a_int(q, sigma, alpha_i) / (alpha_i - 1)
    raise ValueError(
        "fractional RDP orders are not supported by this dependency-free "
        "implementation; use integer orders (default 2..256)"
    )


def dp_sgd_epsilon(
    sigma: float,
    q: float,
    steps: int,
    delta: float,
    orders: Iterable[float] | None = None,
) -> tuple[float, int]:
    """Return (epsilon, optimal_order) for ``steps`` compositions of the SGM.

    This is the accountant for ``dp_sgd`` mode.  It uses the actual mechanism
    parameters: ``sigma`` is the noise multiplier on the clipped sum, ``q`` is
    the per-example Poisson sampling probability, and ``steps`` is the number of
    Gaussian mechanisms (local minibatch steps) over the whole training run.
    """
    if steps < 0:
        raise ValueError(f"steps must be non-negative, got {steps}")
    if not (0.0 < q <= 1.0):
        raise ValueError(f"sampling probability q must be in (0, 1], got {q}")
    if sigma <= 0.0:
        return math.inf, 0
    if not (0.0 < delta < 1.0):
        raise ValueError(f"delta must be in (0, 1), got {delta}")
    if steps == 0:
        return 0.0, 0
    if orders is None:
        orders = range(2, 257)
    orders = [float(a) for a in orders]
    if not orders:
        raise ValueError("orders must contain at least one value")
    best_eps = math.inf
    best_alpha = 0
    log_delta = math.log(delta)
    for alpha in orders:
        rdp = steps * rdp_sampled_gaussian(q, sigma, alpha)
        eps = (
            rdp
            - (log_delta + math.log(alpha)) / (alpha - 1.0)
            + math.log((alpha - 1.0) / alpha)
        )
        if eps < best_eps:
            best_eps = eps
            best_alpha = int(alpha)
    if best_eps == math.inf:
        return math.inf, 0
    return float(best_eps), best_alpha


def solve_sigma_for_epsilon(
    target_epsilon: float,
    q: float,
    steps: int,
    delta: float,
    orders: Iterable[float] | None = None,
    *,
    tol: float = 1e-10,
) -> float:
    """Find the noise multiplier ``sigma`` achieving ``target_epsilon``.

    The epsilon returned by :func:`dp_sgd_epsilon` is non-increasing in sigma.
    This is a deterministic bisection over a bracketed interval; it is used to
    turn a target epsilon into the sigma that ``dp_sgd`` should use.  The
    returned sigma is the upper end of the final bracket, so the achieved
    epsilon is <= target_epsilon (up to floating-point tolerance).
    """
    if target_epsilon <= 0.0 or not math.isfinite(target_epsilon):
        raise ValueError(f"target epsilon must be finite and > 0, got {target_epsilon}")
    if steps == 0:
        raise ValueError("steps must be > 0 when solving for sigma")
    if orders is None:
        orders = range(2, 257)

    def achieved(sig: float) -> float:
        return dp_sgd_epsilon(sig, q, steps, delta, orders)[0]

    lo = 1e-12
    hi = 1e-3
    # Expand until the target is achievable at hi (epsilon decreasing in sigma).
    for _ in range(200):
        if achieved(hi) <= target_epsilon:
            break
        hi *= 4.0
    else:
        raise RuntimeError(
            "could not bracket a sigma achieving the target epsilon; "
            "the target may be too small for the configured q/steps"
        )
    if achieved(lo) <= target_epsilon:
        # Even an infinitesimal noise multiplier satisfies the target.
        return lo
    for _ in range(200):
        mid = math.sqrt(lo * hi) if lo > 0 and hi > 0 else 0.5 * (lo + hi)
        if achieved(mid) <= target_epsilon:
            hi = mid
        else:
            lo = mid
        if hi / lo - 1.0 < tol or hi - lo <= tol * max(1.0, hi):
            break
    return float(hi)


@dataclass(frozen=True)
class AccountantResult:
    """Result of accounting one DP-SGD configuration."""

    sigma: float
    q: float
    steps: int
    delta: float
    epsilon: float
    optimal_order: int
    accountant: str = "rdp-sampled-gaussian-integer-orders"
    sampling: str = "poisson"
    clipping: str = "per-example-L2"

    def as_dict(self) -> dict:
        return {
            "accountant": self.accountant,
            "sampling": self.sampling,
            "clipping": self.clipping,
            "sigma": self.sigma,
            "q": self.q,
            "steps": self.steps,
            "delta": self.delta,
            "epsilon": self.epsilon,
            "optimal_order": self.optimal_order,
        }


def account(
    sigma: float,
    q: float,
    steps: int,
    delta: float,
    orders: Iterable[float] | None = None,
) -> AccountantResult:
    """Account one (sigma, q, steps, delta) DP-SGD configuration."""
    eps, order = dp_sgd_epsilon(sigma, q, steps, delta, orders)
    return AccountantResult(
        sigma=float(sigma),
        q=float(q),
        steps=int(steps),
        delta=float(delta),
        epsilon=float(eps),
        optimal_order=int(order),
    )


def account_clients(
    sigma: float,
    client_qs: Sequence[float],
    client_steps: Sequence[int],
    delta: float,
    orders: Iterable[float] | None = None,
) -> tuple[AccountantResult, list[AccountantResult], float]:
    """Account each client and return the worst-case (max) epsilon.

    In federated training each client composes its own local steps.  A client
    with a larger shard has more steps but a smaller q; its epsilon can be
    larger or smaller than another client's.  The global model's guarantee for
    any one client is the per-client epsilon, so the reported single epsilon is
    the maximum over clients.  Per-client rows are returned for auditability.

    Returns
    -------
    (worst, per_client, max_epsilon)
    """
    if len(client_qs) != len(client_steps):
        raise ValueError("client_qs and client_steps must have the same length")
    per_client = [
        account(sigma, q, steps, delta, orders)
        for q, steps in zip(client_qs, client_steps)
    ]
    worst = max(per_client, key=lambda r: r.epsilon)
    return worst, per_client, worst.epsilon