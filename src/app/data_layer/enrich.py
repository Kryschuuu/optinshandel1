"""Derive the inputs the strategies need from fields the free feeds do deliver.

Sugra and Yahoo send implied volatility but no delta and no regime data. Everything
computed here is deterministic, labelled as derived, and used by the **paper bot only**:

* delta: Black-Scholes from the vendor IV (no dividends).
* ``iv_20d_hv_ratio``: at-the-money IV divided by the annualised 20-day realised volatility.
* ``tail_risk_score``: **not computed**. It is an operator setting.

A value that cannot be derived stays missing, so the risk gate keeps blocking.
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from datetime import UTC, date, datetime, time
from decimal import Decimal

from app.data_layer.base import SourceUnavailableError
from app.schemas import DataQuality, MarketSnapshot, OptionQuote, OptionRight

HV_RETURNS = 20
_EXPIRY_TIME = time(21, 0, tzinfo=UTC)
# IV outside this band is a placeholder (closed market), not a usable estimate.
_IV_MIN, _IV_MAX = 0.01, 5.0


def black_scholes_delta(
    *, spot: float, strike: float, years: float, iv: float, rate: float, right: OptionRight
) -> float:
    d1 = (math.log(spot / strike) + (rate + iv * iv / 2) * years) / (iv * math.sqrt(years))
    call = 0.5 * (1 + math.erf(d1 / math.sqrt(2)))
    return call if right == OptionRight.CALL else call - 1


def realized_volatility(closes: Sequence[float]) -> float | None:
    """Annualised sample standard deviation of the last 20 daily log returns."""
    window = [float(value) for value in closes][-(HV_RETURNS + 1) :]
    if len(window) < HV_RETURNS + 1 or any(not math.isfinite(v) or v <= 0 for v in window):
        return None
    returns = [math.log(b / a) for a, b in zip(window, window[1:], strict=False)]
    mean = sum(returns) / len(returns)
    return math.sqrt(sum((r - mean) ** 2 for r in returns) / (len(returns) - 1) * 252)


def _years(expiration: date, as_of: datetime) -> float:
    return (datetime.combine(expiration, _EXPIRY_TIME) - as_of).total_seconds() / (365 * 86400)


def _usable_iv(quote: OptionQuote) -> float | None:
    if quote.iv is None or not _IV_MIN <= float(quote.iv) <= _IV_MAX:
        return None
    return float(quote.iv)


def atm_iv(snapshot: MarketSnapshot, target_dte: int) -> float | None:
    """Mean IV of call and put at the strike nearest spot, expiry nearest ``target_dte``."""
    today = snapshot.as_of.date()
    usable = [q for q in snapshot.quotes if _usable_iv(q) is not None and q.underlying_price]
    if not usable:
        return None
    expiry = min(
        {q.expiration for q in usable}, key=lambda d: (abs((d - today).days - target_dte), d)
    )
    chain = [q for q in usable if q.expiration == expiry]
    strike = min(
        {q.strike for q in chain}, key=lambda k: (abs(k - chain[0].underlying_price), k)
    )
    values = [_usable_iv(q) for q in chain if q.strike == strike]
    return sum(values) / len(values)  # type: ignore[arg-type]


def _with_delta(quote: OptionQuote, as_of: datetime, rate: float) -> OptionQuote:
    iv = _usable_iv(quote)
    years = _years(quote.expiration, as_of)
    if quote.delta is not None or iv is None or years <= 0 or not quote.underlying_price:
        return quote
    delta = black_scholes_delta(
        spot=float(quote.underlying_price),
        strike=float(quote.strike),
        years=years,
        iv=iv,
        rate=rate,
        right=quote.right,
    )
    return quote.model_copy(
        update={
            "delta": Decimal(f"{delta:.4f}"),
            "metadata": {**quote.metadata, "delta_source": "black_scholes_from_vendor_iv"},
        }
    )


def enrich_snapshot(
    snapshot: MarketSnapshot,
    *,
    closes: Sequence[float] | None,
    tail_risk_score: Decimal,
    target_dte: int,
    risk_free_rate: Decimal,
    iv_hv_override: Decimal | None = None,
) -> MarketSnapshot:
    """Return a copy with deltas and a complete regime, or raise with the missing input."""
    ratio = iv_hv_override
    source = "operator_setting"
    if ratio is None:
        hv = realized_volatility(closes or [])
        if hv is None or hv <= 0:
            raise SourceUnavailableError(
                "Keine 20-Tage-Kurshistorie für die realisierte Volatilität",
                reason="missing_price_history",
            )
        iv = atm_iv(snapshot, target_dte)
        if iv is None:
            raise SourceUnavailableError(
                "Keine brauchbare implizite Volatilität (Markt geschlossen?)",
                reason="missing_atm_iv",
            )
        ratio = Decimal(f"{iv / hv:.4f}")
        source = "derived:atm_iv/hv20"
    quotes = [_with_delta(q, snapshot.as_of, float(risk_free_rate)) for q in snapshot.quotes]
    regime = snapshot.regime.model_copy(
        update={
            "as_of": snapshot.as_of,
            "iv_20d_hv_ratio": ratio,
            "tail_risk_score": tail_risk_score,
            "data_quality": DataQuality.COMPLETE,
            "metadata": {
                **snapshot.regime.metadata,
                "missing_fields": [],
                "iv_hv_source": source,
                "tail_risk_source": "operator_setting",
            },
        }
    )
    # Contracts without a usable bid/ask were already dropped by the adapter, and the
    # risk gate re-checks every traded leg, so the remaining bundle is complete.
    return snapshot.model_copy(
        update={"quotes": quotes, "regime": regime, "data_quality": DataQuality.COMPLETE}
    )
