"""Validated, deterministic risk limits.

The defaults are intentionally conservative and are not a claim of profitability.
"""
from __future__ import annotations

from decimal import Decimal

from pydantic import BaseModel, ConfigDict, Field


class RiskConfig(BaseModel):
    model_config = ConfigDict(extra="forbid", validate_assignment=True)

    max_risk_per_trade_pct: Decimal = Field(default=Decimal("0.05"), gt=0, le=Decimal("0.10"))
    max_trade_risk_amount: Decimal | None = Field(default=None, gt=0)
    max_working_capital_pct: Decimal = Field(default=Decimal("0.50"), gt=0, le=Decimal("1"))
    min_cash_buffer_pct: Decimal = Field(default=Decimal("0.10"), ge=0, le=Decimal("1"))
    max_daily_loss_pct: Decimal = Field(default=Decimal("0.03"), gt=0, le=Decimal("1"))
    max_drawdown_pct: Decimal = Field(default=Decimal("0.10"), gt=0, le=Decimal("1"))
    max_spread_pct: Decimal = Field(default=Decimal("0.10"), gt=0, le=Decimal("1"))
    min_volume: int = Field(default=10, ge=0)
    min_open_interest: int = Field(default=20, ge=0)
    earnings_block_window_days: int = Field(default=7, ge=0)
    earnings_blackout_days: int = Field(default=1, ge=0)
    max_regime_age_seconds: int = Field(default=900, ge=0)
    kelly_fraction: Decimal = Field(default=Decimal("0.25"), gt=0, le=Decimal("1"))
    max_kelly_fraction: Decimal = Field(default=Decimal("1"), gt=0, le=Decimal("1"))
