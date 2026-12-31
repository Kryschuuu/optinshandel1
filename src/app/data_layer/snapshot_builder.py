"""Shared construction of a ``MarketSnapshot`` for the fallback sources (Sugra, Yahoo).

Mirrors the regime shape of the Massive adapter so the strategies and the risk gate see
identical semantics regardless of the source: VIX-only classification, IV/HV and tail-risk
left ``None``, data quality ``INCOMPLETE``. Nothing is invented; a missing value stays missing.
"""

from __future__ import annotations

from collections import Counter
from datetime import datetime
from decimal import Decimal

from app.data_layer.base import SourceUnavailableError
from app.schemas import (
    DataQuality,
    EarningsEvent,
    MarketRegime,
    MarketSnapshot,
    OptionQuote,
    RegimeState,
)


def classify_vix(vix_level: Decimal) -> RegimeState:
    if vix_level >= Decimal("40"):
        return RegimeState.CRASH
    if vix_level >= Decimal("30"):
        return RegimeState.STRESS
    if vix_level >= Decimal("20"):
        return RegimeState.ELEVATED
    return RegimeState.NEUTRAL


def build_snapshot(
    *,
    source: str,
    symbol: str,
    underlying_ts: datetime,
    quotes: list[OptionQuote],
    issues: Counter[str],
    vix_level: Decimal | None,
    vix_ts: datetime | None,
    vix_reason: str | None,
    vix_source: str | None,
    earnings_events: list[EarningsEvent],
) -> MarketSnapshot:
    if not quotes:
        top = ", ".join(f"{key}={count}" for key, count in issues.most_common(3)) or "none"
        raise SourceUnavailableError(
            f"{source} returned no usable option quotes for {symbol} (skipped: {top})",
            reason="no_usable_option_quotes",
        )
    bundle_time = max([underlying_ts, *(quote.as_of for quote in quotes)])
    if vix_ts is not None:
        bundle_time = max(bundle_time, vix_ts)
    volatility = (
        classify_vix(vix_level)
        if (vix_ts is not None and vix_level is not None)
        else RegimeState.UNKNOWN
    )
    regime = MarketRegime(
        symbol=symbol,
        as_of=vix_ts or underlying_ts,
        source=source,
        data_quality=DataQuality.INCOMPLETE,
        regime=volatility,
        vix_level=vix_level,
        iv_20d_hv_ratio=None,
        tail_risk_score=None,
        red_day=False,
        gex_state="unknown",
        dex_state="unknown",
        vex_state="unknown",
        metadata={
            "vix_source": vix_source if vix_level is not None else None,
            "vix_unavailable_reason": vix_reason if vix_level is None else None,
            "missing_fields": ["iv_20d_hv_ratio", "tail_risk_score"],
            "reason": f"{source} does not provide IV/HV ratio or tail-risk score",
        },
    )
    return MarketSnapshot(
        symbol=symbol,
        as_of=bundle_time,
        regime=regime,
        quotes=quotes,
        earnings_events=list(earnings_events),
        source=source,
        data_quality=DataQuality.INCOMPLETE if issues else DataQuality.COMPLETE,
    )
