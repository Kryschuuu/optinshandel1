"""Pydantic contracts for market data, intents, risk and execution.

All monetary values are Decimal values in account currency. Dates and datetimes are
timezone-aware; naive datetimes are rejected instead of being silently interpreted.
"""
from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal
from enum import Enum
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator


class AppModel(BaseModel):
    model_config = ConfigDict(extra="forbid", validate_assignment=True)

    @field_validator("*", mode="before")
    @classmethod
    def reject_naive_datetimes(cls, value):
        # Applies to every contract, including audit events, fills and reports.
        if isinstance(value, datetime) and value.tzinfo is None:
            raise ValueError("datetimes must include a timezone")
        return value


class ExecutionMode(str, Enum):
    SHADOW_PAPER = "SHADOW_PAPER"
    PAPER = "PAPER"
    TINY_LIVE = "TINY_LIVE"
    LIVE = "LIVE"


class DataQuality(str, Enum):
    COMPLETE = "COMPLETE"
    STALE = "STALE"
    INCOMPLETE = "INCOMPLETE"
    MISSING = "MISSING"


class RegimeState(str, Enum):
    NEUTRAL = "NEUTRAL"
    ELEVATED = "ELEVATED"
    STRESS = "STRESS"
    CRASH = "CRASH"
    SPIKE = "SPIKE"
    UNKNOWN = "UNKNOWN"


class OptionRight(str, Enum):
    CALL = "CALL"
    PUT = "PUT"


class OrderAction(str, Enum):
    BUY = "BUY"
    SELL = "SELL"


class OrderType(str, Enum):
    LIMIT = "LIMIT"
    MARKET = "MARKET"


class TimeInForce(str, Enum):
    DAY = "DAY"
    GTC = "GTC"


class RiskDecisionStatus(str, Enum):
    ALLOW = "ALLOW"
    BLOCK = "BLOCK"


class ExecutionStatus(str, Enum):
    SHADOW = "SHADOW"
    PENDING = "PENDING"
    SUBMITTED = "SUBMITTED"
    PARTIALLY_FILLED = "PARTIALLY_FILLED"
    FILLED = "FILLED"
    REJECTED = "REJECTED"
    CANCELLED = "CANCELLED"
    EXPIRED = "EXPIRED"
    ERROR = "ERROR"


class AgentLoopType(str, Enum):
    NONE = "NONE"
    REVENGE_ROLL = "REVENGE_ROLL"
    MARTINGALE = "MARTINGALE"
    DOUBLING = "DOUBLING"
    OTHER = "OTHER"


class MarketRegime(AppModel):
    symbol: str = Field(min_length=1)
    as_of: datetime
    source: str = "mock"
    data_quality: DataQuality = DataQuality.COMPLETE
    regime: RegimeState = RegimeState.NEUTRAL
    volatility_state: str = "normal"
    vix_state: str = "normal"
    vix_level: Decimal | None = Field(default=None, ge=0)
    iv_20d_hv_ratio: Decimal | None = Field(default=None, ge=0)
    red_day: bool = False
    tail_risk_score: Decimal | None = Field(default=None, ge=0, le=1)
    gex_state: str = "unknown"
    dex_state: str = "unknown"
    vex_state: str = "unknown"
    metadata: dict[str, Any] = Field(default_factory=dict)

    @field_validator("as_of")
    @classmethod
    def timezone_required(cls, value: datetime) -> datetime:
        if value.tzinfo is None:
            raise ValueError("as_of must be timezone-aware")
        return value


class OptionQuote(AppModel):
    option_symbol: str = Field(min_length=1)
    underlying_symbol: str = Field(min_length=1)
    expiration: date
    strike: Decimal = Field(gt=0)
    right: OptionRight
    bid: Decimal = Field(ge=0)
    ask: Decimal = Field(ge=0)
    delta: Decimal | None = Field(default=None, ge=-1, le=1)
    iv: Decimal | None = Field(default=None, ge=0)
    volume: int = Field(default=0, ge=0)
    open_interest: int = Field(default=0, ge=0)
    underlying_price: Decimal | None = Field(default=None, ge=0)
    as_of: datetime
    source: str = "mock"
    metadata: dict[str, Any] = Field(default_factory=dict)

    @field_validator("as_of")
    @classmethod
    def timezone_required(cls, value: datetime) -> datetime:
        if value.tzinfo is None:
            raise ValueError("as_of must be timezone-aware")
        return value

    @property
    def mid(self) -> Decimal:
        return (self.bid + self.ask) / Decimal("2")

    @property
    def spread_pct(self) -> Decimal | None:
        if self.mid <= 0:
            return None
        return (self.ask - self.bid) / self.mid


class EarningsEvent(AppModel):
    symbol: str = Field(min_length=1)
    earnings_date: date
    confirmed: bool = True
    source: str = "mock"
    metadata: dict[str, Any] = Field(default_factory=dict)


class Position(AppModel):
    symbol: str = Field(min_length=1)
    quantity: Decimal
    capital_at_risk: Decimal = Field(default=Decimal("0"), ge=0)
    market_value: Decimal = Field(default=Decimal("0"), ge=0)
    max_loss: Decimal = Field(default=Decimal("0"), ge=0)


class AccountState(AppModel):
    account_id: str = Field(min_length=1)
    equity: Decimal = Field(gt=0)
    cash: Decimal = Field(ge=0)
    margin_used: Decimal = Field(default=Decimal("0"), ge=0)
    working_capital: Decimal = Field(gt=0)
    daily_pnl: Decimal = Decimal("0")
    day_start_equity: Decimal = Field(gt=0)
    peak_equity: Decimal = Field(gt=0)
    daily_loss_lockout: bool = False
    as_of: datetime
    data_quality: DataQuality = DataQuality.COMPLETE

    @field_validator("as_of")
    @classmethod
    def timezone_required(cls, value: datetime) -> datetime:
        if value.tzinfo is None:
            raise ValueError("as_of must be timezone-aware")
        return value


class AgentLoopState(AppModel):
    active: bool = False
    loop_type: AgentLoopType = AgentLoopType.NONE
    iteration: int = Field(default=0, ge=0)
    max_iterations: int = Field(default=10, ge=1)
    metadata: dict[str, Any] = Field(default_factory=dict)


class OrderLeg(AppModel):
    @field_validator("quantity")
    @classmethod
    def whole_contracts_only(cls, value: Decimal) -> Decimal:
        if value != value.to_integral_value():
            raise ValueError("alpha order legs require whole contracts")
        return value

    option_symbol: str = Field(min_length=1)
    underlying_symbol: str = Field(min_length=1)
    expiration: date
    strike: Decimal = Field(gt=0)
    right: OptionRight
    action: OrderAction
    quantity: Decimal = Field(gt=0)
    limit_price: Decimal = Field(ge=0)
    multiplier: int = Field(default=100, gt=0)
    metadata: dict[str, Any] = Field(default_factory=dict)

    @property
    def notional(self) -> Decimal:
        return self.limit_price * self.quantity * Decimal(self.multiplier)


class TradeIntent(AppModel):
    intent_id: str = Field(min_length=1)
    strategy: str = Field(min_length=1)
    account_id: str = Field(min_length=1)
    legs: list[OrderLeg] = Field(min_length=1)
    order_type: OrderType = OrderType.LIMIT
    time_in_force: TimeInForce = TimeInForce.DAY
    max_loss: Decimal = Field(gt=0)
    capital_at_risk: Decimal | None = Field(default=None, gt=0)
    # Positive values are net credits received; negative values are net debits paid.
    expected_premium: Decimal = Decimal("0")
    created_at: datetime
    expires_at: datetime
    # Optional: set by the executing session/engine to the time the decision was
    # actually evaluated. When present it overrides created_at/snapshot time in the
    # risk gate's freshness and expiry checks (replayed data must fail closed).
    evaluated_at: datetime | None = None
    idempotency_key: str = Field(min_length=1)
    agent_id: str = "deterministic"
    profit_target_pct: Decimal | None = Field(default=None, gt=0, le=1)
    metadata: dict[str, Any] = Field(default_factory=dict)

    @field_validator("created_at", "expires_at")
    @classmethod
    def timezone_required(cls, value: datetime) -> datetime:
        if value.tzinfo is None:
            raise ValueError("intent datetimes must be timezone-aware")
        return value

    @model_validator(mode="after")
    def validate_intent(self) -> TradeIntent:
        if self.expires_at <= self.created_at:
            raise ValueError("expires_at must be after created_at")
        if self.capital_at_risk is None:
            # Conservative default: the whole stated loss is committed until an
            # adapter supplies a broker-specific margin/cash requirement.
            self.capital_at_risk = self.max_loss
        return self


class RiskReason(AppModel):
    code: str
    message: str
    severity: str = "BLOCK"


class RiskDecision(AppModel):
    intent_id: str
    decision: RiskDecisionStatus
    reasons: list[RiskReason] = Field(default_factory=list)
    metrics: dict[str, Any] = Field(default_factory=dict)
    evaluated_at: datetime
    gate_version: str = "1.0.0"
    kill_switch_active: bool = False

    @property
    def allowed(self) -> bool:
        return self.decision == RiskDecisionStatus.ALLOW


class Fill(AppModel):
    fill_id: str
    option_symbol: str
    action: OrderAction
    quantity: Decimal = Field(gt=0)
    price: Decimal = Field(ge=0)
    timestamp: datetime
    broker_order_id: str | None = None
    fees: Decimal = Field(default=Decimal("0"), ge=0)
    expected_price: Decimal | None = Field(default=None, ge=0)


class ExecutionReport(AppModel):
    report_id: str
    intent_id: str
    idempotency_key: str
    mode: ExecutionMode
    status: ExecutionStatus
    broker_order_id: str | None = None
    created_at: datetime
    updated_at: datetime
    fills: list[Fill] = Field(default_factory=list)
    expected_slippage: Decimal = Decimal("0")
    actual_slippage: Decimal = Decimal("0")
    error: str | None = None
    reconciled: bool = False
    metadata: dict[str, Any] = Field(default_factory=dict)


class AuditEvent(AppModel):
    event_id: str
    event_type: str
    timestamp: datetime
    actor: str = "system"
    intent_id: str | None = None
    payload: dict[str, Any] = Field(default_factory=dict)
    previous_hash: str = "0" * 64
    event_hash: str | None = None
    schema_version: str = "1.0"


class MarketSnapshot(AppModel):
    """A point-in-time bundle; future nested quotes are never served by the cache."""

    symbol: str = Field(min_length=1)
    as_of: datetime
    regime: MarketRegime
    quotes: list[OptionQuote] = Field(default_factory=list)
    earnings_events: list[EarningsEvent] = Field(default_factory=list)
    source: str = "mock"
    data_quality: DataQuality = DataQuality.COMPLETE

    @field_validator("as_of")
    @classmethod
    def timezone_required(cls, value: datetime) -> datetime:
        if value.tzinfo is None:
            raise ValueError("as_of must be timezone-aware")
        return value

    @model_validator(mode="after")
    def symbols_match(self) -> MarketSnapshot:
        if self.symbol.upper() != self.regime.symbol.upper():
            raise ValueError("snapshot and regime symbols must match")
        return self


class RiskContext(AppModel):
    account: AccountState | None = None
    regime: MarketRegime | None = None
    quotes: list[OptionQuote] = Field(default_factory=list)
    earnings_events: list[EarningsEvent] = Field(default_factory=list)
    positions: list[Position] = Field(default_factory=list)
    agent_loop: AgentLoopState = Field(default_factory=AgentLoopState)
    as_of: datetime | None = None
    data_quality: DataQuality = DataQuality.COMPLETE

    @field_validator("as_of")
    @classmethod
    def timezone_required(cls, value: datetime | None) -> datetime | None:
        if value is not None and value.tzinfo is None:
            raise ValueError("as_of must be timezone-aware")
        return value


class StrategyContext(RiskContext):
    risk_budget: Decimal = Field(default=Decimal("1000"), gt=0)
    base_quantity: Decimal = Field(default=Decimal("1"), gt=0)
    campaign_step: int = Field(default=0, ge=0)
    metadata: dict[str, Any] = Field(default_factory=dict)


class RegimeClassificationRequest(AppModel):
    symbol: str = Field(min_length=1)
    as_of: datetime | None = None
    vix_level: Decimal = Field(ge=0)
    iv_20d_hv_ratio: Decimal = Field(ge=0)
    tail_risk_score: Decimal = Field(ge=0, le=1)
    red_day: bool = False


class RiskEvaluationRequest(AppModel):
    intent: TradeIntent
    context: RiskContext


class ExecutionRequest(AppModel):
    intent: TradeIntent
    context: RiskContext


class KillSwitchCommand(AppModel):
    reason: str = Field(min_length=1)
    actor: str = "operator"
    confirmation: str | None = None


class LiveValidation(AppModel):
    """Explicit non-agent validation receipt required for tiny/live modes."""

    passed: bool
    reference: str = Field(min_length=1)
    validator: str = "deterministic"
    validated_at: datetime
    notes: dict[str, Any] = Field(default_factory=dict)

    @field_validator("validated_at")
    @classmethod
    def timezone_required(cls, value: datetime) -> datetime:
        if value.tzinfo is None:
            raise ValueError("validated_at must be timezone-aware")
        return value
