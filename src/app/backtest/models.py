from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from typing import Any

from pydantic import Field

from app.schemas import AppModel, ExecutionReport, RiskDecision
from app.strategies.base import StrategyDecision


class EquityPoint(AppModel):
    timestamp: datetime
    equity: Decimal
    drawdown_pct: Decimal = Field(ge=0)


class BacktestTrade(AppModel):
    trade_id: str
    intent_id: str
    strategy: str
    entry_time: datetime
    exit_time: datetime
    entry_cash_flow: Decimal
    exit_cash_flow: Decimal
    gross_pnl: Decimal
    fees: Decimal = Decimal("0")
    slippage: Decimal = Decimal("0")
    net_pnl: Decimal
    max_loss: Decimal
    missing_exit_quotes: bool = False
    #: Why the campaign was closed. ``NEXT_QUOTE`` is the legacy default
    #: (close at the first snapshot with quotes); ``hold_until_exit`` mode
    #: also reports ``PROFIT_TARGET``, ``STOP_LOSS``, ``EXPIRY`` and
    #: ``MAX_HOLDING_BARS``.
    exit_reason: str = "NEXT_QUOTE"


class BacktestResult(AppModel):
    strategy: str
    initial_equity: Decimal
    final_equity: Decimal
    net_pnl: Decimal
    net_expectancy: Decimal
    expectancy_pct: Decimal
    win_rate: Decimal
    max_drawdown_pct: Decimal
    recovery_time_bars: int = Field(ge=0)
    tail_loss: Decimal = Field(ge=0)
    slippage: Decimal = Field(ge=0)
    fees: Decimal = Field(ge=0)
    total_trades: int = Field(ge=0)
    winning_trades: int = Field(ge=0)
    losing_trades: int = Field(ge=0)
    equity_curve: list[EquityPoint] = Field(default_factory=list)
    trades: list[BacktestTrade] = Field(default_factory=list)
    metadata: dict[str, Any] = Field(default_factory=dict)


class ShadowRecord(AppModel):
    timestamp: datetime
    strategy_decision: StrategyDecision
    risk_decision: RiskDecision | None = None
    execution_report: ExecutionReport | None = None


class ShadowReport(AppModel):
    strategy: str
    snapshots: int = Field(ge=0)
    records: list[ShadowRecord] = Field(default_factory=list)
    metadata: dict[str, Any] = Field(default_factory=dict)
