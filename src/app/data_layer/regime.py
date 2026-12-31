"""Deterministic market/volatility regime classification."""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal

from app.schemas import MarketRegime, RegimeState


class RegimeClassifier:
    def __init__(
        self,
        *,
        vix_elevated: Decimal = Decimal("20"),
        vix_stress: Decimal = Decimal("30"),
        tail_elevated: Decimal = Decimal("0.40"),
        tail_stress: Decimal = Decimal("0.70"),
    ) -> None:
        self.vix_elevated = vix_elevated
        self.vix_stress = vix_stress
        self.tail_elevated = tail_elevated
        self.tail_stress = tail_stress

    def classify(
        self,
        *,
        symbol: str,
        as_of: datetime,
        vix_level: Decimal,
        iv_20d_hv_ratio: Decimal,
        tail_risk_score: Decimal,
        red_day: bool = False,
        source: str = "deterministic",
    ) -> MarketRegime:
        if tail_risk_score >= Decimal("0.90") or vix_level >= Decimal("40"):
            state = RegimeState.CRASH
        elif tail_risk_score >= self.tail_stress or vix_level >= self.vix_stress:
            state = RegimeState.STRESS
        elif red_day and vix_level >= self.vix_elevated:
            state = RegimeState.SPIKE
        elif tail_risk_score >= self.tail_elevated or vix_level >= self.vix_elevated:
            state = RegimeState.ELEVATED
        else:
            state = RegimeState.NEUTRAL
        volatility = {
            RegimeState.NEUTRAL: "normal",
            RegimeState.ELEVATED: "elevated",
            RegimeState.STRESS: "stress",
            RegimeState.CRASH: "crash",
            RegimeState.SPIKE: "spike",
            RegimeState.UNKNOWN: "unknown",
        }[state]
        return MarketRegime(
            symbol=symbol,
            as_of=as_of,
            source=source,
            regime=state,
            volatility_state=volatility,
            vix_state=volatility,
            vix_level=vix_level,
            iv_20d_hv_ratio=iv_20d_hv_ratio,
            tail_risk_score=tail_risk_score,
            red_day=red_day,
        )
