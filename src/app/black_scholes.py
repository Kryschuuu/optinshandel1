"""Single, dependency-free Black-Scholes implementation.

One European no-dividend pricing kernel is shared by the backtest benchmark,
the Alpaca history importer (IV inversion) and the live-data enrichment, so a
future change (e.g. dividends or American approximation) cannot drift into
only one of the three copies that existed before 0.1.0-alpha.16.
"""
from __future__ import annotations

import math

from app.schemas import OptionRight


def norm_cdf(value: float) -> float:
    """Standard normal CDF via ``math.erf`` (deterministic, no dependencies)."""
    return 0.5 * (1.0 + math.erf(value / math.sqrt(2.0)))


def price_and_delta(
    spot: float,
    strike: float,
    years: float,
    iv: float,
    rate: float,
    right: OptionRight,
) -> tuple[float, float]:
    """Return ``(price, delta)`` for a European option without dividends.

    Degenerate inputs (``years <= 0`` or ``iv <= 0``) return the intrinsic
    value and its intrinsic delta instead of raising, which is what every
    caller historically assumed for expired/frozen quotes.
    """
    if years <= 0 or iv <= 0:
        intrinsic = (
            max(spot - strike, 0.0)
            if right == OptionRight.CALL
            else max(strike - spot, 0.0)
        )
        if right == OptionRight.CALL:
            delta = 1.0 if spot > strike else 0.0
        else:
            delta = -1.0 if spot < strike else 0.0
        return intrinsic, delta
    sqrt_t = math.sqrt(years)
    d1 = (math.log(spot / strike) + (rate + 0.5 * iv * iv) * years) / (iv * sqrt_t)
    d2 = d1 - iv * sqrt_t
    discount = math.exp(-rate * years)
    if right == OptionRight.CALL:
        return (
            spot * norm_cdf(d1) - strike * discount * norm_cdf(d2),
            norm_cdf(d1),
        )
    return (
        strike * discount * norm_cdf(-d2) - spot * norm_cdf(-d1),
        norm_cdf(d1) - 1.0,
    )


__all__ = ["norm_cdf", "price_and_delta"]
