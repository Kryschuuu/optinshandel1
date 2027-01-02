"""Backtest statistics: confidence, multiple-testing correction, overfitting risk.

A single backtest number is a point estimate from one path through one data
set — it says nothing about how much of it is luck. This module adds the
statistics that make a report decision-grade:

* :func:`annualized_sharpe` — risk-adjusted return from an equity curve.
* :func:`bootstrap_mean_ci` — percentile confidence interval by resampling.
* :func:`summarize_distribution` — median/percentiles/share-positive over
  independent runs (e.g. several synthetic market worlds or seeds).
* :func:`deflated_sharpe_ratio` — Bailey & López de Prado (2014): the
  probability that the best of ``N`` tried strategies has a true Sharpe
  above zero, after correcting for how many variants were tested.
* :func:`probability_of_backtest_overfitting` — CSCV/PBO from the same
  authors: how often the in-sample winner lands below the out-of-sample
  median when the period is split into blocks.

All functions are dependency-free (``math``/``statistics`` only) and
deterministic: the bootstrap takes an explicit seed.
"""

from __future__ import annotations

import math
import random
import statistics
from collections.abc import Sequence
from itertools import combinations
from typing import Any

# Euler–Mascheroni constant, used by the deflated Sharpe formula.
_EULER_GAMMA = 0.5772156649015329


def _norm_cdf(value: float) -> float:
    return 0.5 * (1.0 + math.erf(value / math.sqrt(2.0)))


def _norm_ppf(probability: float) -> float:
    """Inverse standard normal CDF (Acklam's approximation, |error| < 1.2e-9)."""
    if not 0.0 < probability < 1.0:
        raise ValueError("probability must be in (0, 1)")
    a = (
        -3.969683028665376e01, 2.209460984245205e02, -2.759285104469687e02,
        1.383577518672690e02, -3.066479806614716e01, 2.506628277459239e00,
    )
    b = (
        -5.447609879822406e01, 1.615858368580409e02, -1.556989798598866e02,
        6.680131188771972e01, -1.328068155288572e01,
    )
    c = (
        -7.784894002430293e-03, -3.223964580411365e-01, -2.400758277161838e00,
        -2.549732539343734e00, 4.374664141464968e00, 2.938163982698783e00,
    )
    d = (
        7.784695709041462e-03, 3.224671290700398e-01, 2.445134137142996e00,
        3.754408661907416e00,
    )
    low, high = 0.02425, 1.0 - 0.02425
    if probability < low:
        q = math.sqrt(-2.0 * math.log(probability))
        return (((((c[0] * q + c[1]) * q + c[2]) * q + c[3]) * q + c[4]) * q + c[5]) / (
            (((d[0] * q + d[1]) * q + d[2]) * q + d[3]) * q + 1.0
        )
    if probability > high:
        q = math.sqrt(-2.0 * math.log(1.0 - probability))
        return -(((((c[0] * q + c[1]) * q + c[2]) * q + c[3]) * q + c[4]) * q + c[5]) / (
            (((d[0] * q + d[1]) * q + d[2]) * q + d[3]) * q + 1.0
        )
    q = probability - 0.5
    r = q * q
    return (((((a[0] * r + a[1]) * r + a[2]) * r + a[3]) * r + a[4]) * r + a[5]) * q / (
        ((((b[0] * r + b[1]) * r + b[2]) * r + b[3]) * r + b[4]) * r + 1.0
    )


def periodic_returns(equity: Sequence[float]) -> list[float]:
    """Simple period-over-period returns (length ``len(equity) - 1``)."""
    returns: list[float] = []
    for previous, current in zip(equity, equity[1:], strict=False):
        if previous == 0:
            continue
        returns.append(current / previous - 1.0)
    return returns


def sharpe_ratio(returns: Sequence[float], periods_per_year: int) -> float:
    """Annualised Sharpe ratio of per-period returns (0 % risk-free).

    Returns 0.0 when there is no dispersion — a flat curve has no
    risk-adjusted edge to report, and ``inf`` would poison downstream maths.
    """
    if len(returns) < 2:
        return 0.0
    mean = statistics.fmean(returns)
    stdev = statistics.stdev(returns)
    if stdev == 0:
        return 0.0
    return mean / stdev * math.sqrt(periods_per_year)


def annualized_sharpe(equity: Sequence[float], periods_per_year: int) -> float:
    return sharpe_ratio(periodic_returns(equity), periods_per_year)


def skewness(returns: Sequence[float]) -> float:
    if len(returns) < 3:
        return 0.0
    mean = statistics.fmean(returns)
    stdev = statistics.stdev(returns)
    if stdev == 0:
        return 0.0
    count = len(returns)
    return sum(((value - mean) / stdev) ** 3 for value in returns) * count / (
        (count - 1) * (count - 2)
    )


def kurtosis(returns: Sequence[float]) -> float:
    """Non-excess kurtosis (3.0 for a normal distribution).

    Uses the bias-corrected G2 estimator plus 3, matching the convention of
    the deflated-Sharpe formula.
    """
    count = len(returns)
    if count < 4:
        return 3.0
    mean = statistics.fmean(returns)
    stdev = statistics.stdev(returns)
    if stdev == 0:
        return 3.0
    sum4 = sum(((value - mean) / stdev) ** 4 for value in returns)
    excess = (
        count * (count + 1) / ((count - 1) * (count - 2) * (count - 3)) * sum4
        - 3.0 * (count - 1) ** 2 / ((count - 2) * (count - 3))
    )
    return excess + 3.0


def percentile(values: Sequence[float], quantile: float) -> float:
    """Linear-interpolated percentile (quantile in [0, 1])."""
    if not values:
        raise ValueError("percentile of an empty sequence")
    if not 0.0 <= quantile <= 1.0:
        raise ValueError("quantile must be in [0, 1]")
    ordered = sorted(values)
    if len(ordered) == 1:
        return float(ordered[0])
    position = quantile * (len(ordered) - 1)
    lower = math.floor(position)
    upper = math.ceil(position)
    if lower == upper:
        return float(ordered[lower])
    weight = position - lower
    return float(ordered[lower]) * (1.0 - weight) + float(ordered[upper]) * weight


def bootstrap_mean_ci(
    values: Sequence[float],
    *,
    confidence: float = 0.95,
    samples: int = 2000,
    seed: int = 12345,
) -> tuple[float, float]:
    """Percentile bootstrap CI of the mean (deterministic for a fixed seed)."""
    if not values:
        raise ValueError("bootstrap of an empty sequence")
    if not 0.0 < confidence < 1.0:
        raise ValueError("confidence must be in (0, 1)")
    if samples < 1:
        raise ValueError("samples must be at least 1")
    rng = random.Random(seed)
    data = list(values)
    means = [statistics.fmean(rng.choices(data, k=len(data))) for _ in range(samples)]
    tail = (1.0 - confidence) / 2.0
    return percentile(means, tail), percentile(means, 1.0 - tail)


def summarize_distribution(values: Sequence[float]) -> dict[str, Any]:
    """Median, percentiles and share-positive over independent runs."""
    if not values:
        return {"runs": 0}
    data = [float(value) for value in values]
    return {
        "runs": len(data),
        "mean": statistics.fmean(data),
        "median": percentile(data, 0.5),
        "p05": percentile(data, 0.05),
        "p95": percentile(data, 0.95),
        "worst": min(data),
        "best": max(data),
        "share_positive": sum(1 for value in data if value > 0) / len(data),
        "share_positive_count": sum(1 for value in data if value > 0),
    }


def expected_max_sharpe(sharpe_variance: float, trials: int) -> float:
    """Expected maximum Sharpe of ``trials`` independent zero-skill strategies."""
    if trials < 2 or sharpe_variance <= 0:
        return 0.0
    return math.sqrt(sharpe_variance) * (
        (1.0 - _EULER_GAMMA) * _norm_ppf(1.0 - 1.0 / trials)
        + _EULER_GAMMA * _norm_ppf(1.0 - 1.0 / (trials * math.e))
    )


def deflated_sharpe_ratio(
    observed_sharpe: float,
    trial_sharpes: Sequence[float],
    returns: Sequence[float],
) -> dict[str, float]:
    """Probability the observed Sharpe is genuinely above zero.

    ``trial_sharpes`` are the per-period Sharpe ratios of *all* variants that
    were tried (the multiple-testing denominator); ``returns`` is the return
    series behind ``observed_sharpe`` (only its skew and kurtosis are used).
    """
    trials = max(len(trial_sharpes), 2)
    variance = statistics.variance(trial_sharpes) if len(trial_sharpes) > 1 else 0.0
    benchmark = expected_max_sharpe(variance, trials)
    skew = skewness(returns)
    kurt = kurtosis(returns)
    denominator = 1.0 - skew * observed_sharpe + (kurt - 1.0) / 4.0 * observed_sharpe**2
    if denominator <= 0 or len(returns) < 3:
        return {
            "deflated_sharpe": 0.0,
            "observed_sharpe": observed_sharpe,
            "expected_max_sharpe": benchmark,
            "trials": float(trials),
        }
    statistic = (observed_sharpe - benchmark) * math.sqrt(len(returns) - 1) / math.sqrt(denominator)
    return {
        "deflated_sharpe": _norm_cdf(statistic),
        "observed_sharpe": observed_sharpe,
        "expected_max_sharpe": benchmark,
        "trials": float(trials),
    }


def probability_of_backtest_overfitting(
    return_matrix: Sequence[Sequence[float]], *, n_splits: int = 8
) -> dict[str, Any]:
    """CSCV estimate of the probability of backtest overfitting (PBO).

    ``return_matrix`` is indexed ``[period][strategy]``; all strategies must
    share the same periods. With ``S`` contiguous blocks there are
    ``C(S, S/2)`` in-sample/out-of-sample splits. For each split the
    in-sample winner is compared with its out-of-sample rank; PBO is the
    share of splits where that winner lands in the worse half.
    """
    if not return_matrix:
        raise ValueError("return_matrix must not be empty")
    strategies = len(return_matrix[0])
    if strategies < 2:
        raise ValueError("PBO needs at least two strategies")
    if any(len(row) != strategies for row in return_matrix):
        raise ValueError("every row must have one entry per strategy")
    periods = len(return_matrix)
    if n_splits % 2 != 0 or n_splits < 2:
        raise ValueError("n_splits must be even and at least 2")
    if periods < n_splits * 2:
        raise ValueError("not enough periods for the requested number of splits")

    blocks: list[list[list[float]]] = []
    size = periods // n_splits
    for index in range(n_splits):
        start = index * size
        stop = periods if index == n_splits - 1 else (index + 1) * size
        blocks.append([list(row) for row in return_matrix[start:stop]])

    below_median = 0
    splits = 0
    for chosen in combinations(range(n_splits), n_splits // 2):
        in_sample = [row for block_index in chosen for row in blocks[block_index]]
        out_sample = [
            row
            for block_index in range(n_splits)
            if block_index not in chosen
            for row in blocks[block_index]
        ]
        in_scores = [statistics.fmean(row[i] for row in in_sample) for i in range(strategies)]
        out_scores = [statistics.fmean(row[i] for row in out_sample) for i in range(strategies)]
        best = max(range(strategies), key=lambda i: in_scores[i])
        # Rank 1 = worst, ``strategies`` = best in the out-of-sample block.
        rank = sum(1 for score in out_scores if score < out_scores[best]) + 1
        if rank <= strategies / 2:
            below_median += 1
        splits += 1
    return {
        "pbo": below_median / splits if splits else 0.0,
        "splits": splits,
        "strategies": strategies,
        "periods": periods,
    }
