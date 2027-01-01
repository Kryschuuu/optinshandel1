"""Resumable paper-trading session on a paper-only broker.

A paper session replays snapshots one by one through strategy, risk gate and a
``BrokerAdapter`` (sandbox by default, Alpaca Paper when explicitly configured).
It mirrors the backtester's single-campaign semantics: at most one position is
open at a time, and a position with a ``profit_target_pct`` is closed at the
first snapshot whose closing quotes reach the target.

Cost model (identical knobs to the backtester, defaults 0 = legacy behavior):

* ``fee_per_leg`` is charged per leg on both entry and exit.
* ``slippage_bps`` is applied adversely to every leg on entry and exit
  (BUY fills higher, SELL fills lower).  When the configured broker returns
  real fills, those fill prices are used instead and realized slippage is
  computed against the order's limit prices.
* Realized P&L, cash, unrealized mark-to-market, the equity curve and closed
  trades are all net of modeled/actual fees and slippage;
  ``metadata.fees_modeled`` / ``metadata.slippage_modeled`` are set truthfully.

Margin approximation (explicit Alpha limitation):

* ``AccountState.margin_used`` is set to the sum of ``intent.max_loss`` over
  open positions.  For a short put ``max_loss`` already assumes underlying = 0
  minus the entry credit, so this is conservative relative to a simple
  cash-secured requirement, but it is **not** a broker SPAN/portfolio margin
  calculation (no assignment, pin, concentration or intraday variation add-ons).
  The basis and limitation are reported in ``PaperSessionReport.metadata``.

GTC exits:

* When the configured broker supports in-place repricing (``supports_reprice``),
  a working GTC exit is reconciled/repriced on later snapshots via
  ``ExecutionEngine.reprice`` instead of repeatedly submitting a new close
  intent.  That path still goes through RiskGate (including the kill switch)
  and the audit log.  If the broker refuses replacement, the working order
  stays tracked.  A fresh **limit** exit intent (never a market order) is only
  built once the broker confirms the old order as cancelled/rejected/expired
  without a fill.

Persistence:

* The session (open position, closed trades, cash, equity, cost parameters) is
  written to a JSON state file so it can resume without duplicating snapshots.
  The external broker keeps orders only for its own lifetime; reconciliation
  happens through the broker protocol on every working GTC exit.
"""
from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any

from pydantic import Field

from app.audit_monitor.base import AuditLog
from app.audit_monitor.memory import MemoryAuditLog
from app.backtest.models import EquityPoint
from app.config import Settings
from app.execution_engine import ExecutionEngine, SandboxBrokerAdapter, create_broker_adapter
from app.execution_engine.broker import BrokerAdapter
from app.risk_gate import RiskGate
from app.risk_gate.kill_switch import KillSwitch
from app.schemas import (
    AccountState,
    AppModel,
    ExecutionMode,
    ExecutionReport,
    ExecutionStatus,
    Fill,
    MarketSnapshot,
    OptionQuote,
    OptionRight,
    OrderAction,
    OrderLeg,
    StrategyContext,
    TimeInForce,
    TradeIntent,
)
from app.strategies.base import Strategy
from app.utils import canonical_json, sha256_text

STATE_VERSION = 1


@dataclass(frozen=True)
class _CostedCashFlow:
    """Cash flow after fees/slippage plus the component breakdown."""

    cash_flow: Decimal
    complete: bool
    fees: Decimal
    slippage_cost: Decimal
    marks: dict[str, Decimal] = field(default_factory=dict)


class PaperSessionEvent(AppModel):
    """One processed snapshot: what the strategy/risk/broker did."""

    timestamp: datetime
    action: str
    strategy_reason: str | None = None
    risk_codes: list[str] = Field(default_factory=list)
    execution_status: str | None = None
    intent_id: str | None = None
    detail: str = ""
    symbol: str | None = None


class PaperTrade(AppModel):
    """A closed paper round-trip (entry + profit-target exit), net of costs."""

    trade_id: str
    strategy: str
    entry_intent_id: str
    exit_intent_id: str
    entry_time: datetime
    exit_time: datetime
    entry_cash_flow: Decimal
    exit_cash_flow: Decimal
    realized_pnl: Decimal
    entry_report_id: str
    exit_report_id: str
    entry_fees: Decimal = Decimal("0")
    exit_fees: Decimal = Decimal("0")
    slippage_cost: Decimal = Decimal("0")
    # Journal details; empty for trades recorded before 0.1.0-alpha.10.
    underlying: str | None = None
    legs: list[str] = Field(default_factory=list)
    quantity: Decimal | None = None
    max_loss: Decimal | None = None
    exit_reason: str | None = None


class PaperPosition(AppModel):
    """An open paper position plus its entry accounting and working exit."""

    intent: TradeIntent
    entry_time: datetime
    entry_cash_flow: Decimal
    entry_report_id: str
    entry_fees: Decimal = Decimal("0")
    entry_slippage: Decimal = Decimal("0")
    exit_report: ExecutionReport | None = None
    exit_broker_order_id: str | None = None
    exit_intent: TradeIntent | None = None


class PaperPendingEntry(AppModel):
    """An entry order the broker accepted but has not completely filled."""

    intent: TradeIntent
    report: ExecutionReport


class PaperOpenPositionView(AppModel):
    intent_id: str
    strategy: str
    legs: list[str]
    entry_time: datetime
    entry_cash_flow: Decimal
    unrealized_pnl: Decimal
    marks_complete: bool
    profit_target_pct: Decimal | None = None
    fees_to_exit: Decimal = Decimal("0")
    slippage_to_exit: Decimal = Decimal("0")
    exit_broker_order_id: str | None = None


class PaperSessionReport(AppModel):
    strategy: str
    mode: str = "PAPER"
    broker: str = "sandbox"
    account_id: str
    initial_equity: Decimal
    equity: Decimal
    cash: Decimal
    margin_used: Decimal = Decimal("0")
    realized_pnl: Decimal
    unrealized_pnl: Decimal
    peak_equity: Decimal
    max_drawdown_pct: Decimal
    snapshots_processed: int = Field(ge=0)
    trades: list[PaperTrade] = Field(default_factory=list)
    open_positions: list[PaperOpenPositionView] = Field(default_factory=list)
    events: list[PaperSessionEvent] = Field(default_factory=list)
    equity_curve: list[EquityPoint] = Field(default_factory=list)
    metadata: dict[str, Any] = Field(default_factory=dict)


def _state_decimal(data: dict[str, Any], key: str, default: str | None = None) -> Decimal:
    """Parse a state-file decimal; non-numeric and non-finite values are corrupt."""
    raw = data.get(key, default)
    try:
        value = Decimal(str(raw))
    except (InvalidOperation, TypeError, ValueError) as exc:
        raise ValueError(f"Paper state field {key!r} is not a valid decimal: {raw!r}") from exc
    if not value.is_finite():
        raise ValueError(f"Paper state field {key!r} must be a finite decimal: {raw!r}")
    return value


def _apply_slippage(price: Decimal, action: OrderAction, slippage_bps: Decimal) -> Decimal:
    """Adverse slippage, identical to BacktestEngine._apply_slippage."""
    fraction = slippage_bps / Decimal("10000")
    if action == OrderAction.BUY:
        return price * (Decimal("1") + fraction)
    return max(Decimal("0"), price * (Decimal("1") - fraction))


def _cash_flow(legs: list[OrderLeg], prices: dict[str, Decimal] | None = None) -> Decimal:
    """Positive = net credit received; negative = net debit paid."""
    return sum(
        (
            (prices[leg.option_symbol] if prices else leg.limit_price)
            * leg.quantity
            * Decimal(leg.multiplier)
            * (Decimal("1") if leg.action == OrderAction.SELL else Decimal("-1"))
            for leg in legs
        ),
        Decimal("0"),
    )


def _fill_cash_flow(fills: list[Fill], legs: list[OrderLeg]) -> Decimal | None:
    """Cash flow from real broker fills; ``None`` if any leg has no fill."""
    by_symbol: dict[str, list[Fill]] = {}
    for fill in fills:
        by_symbol.setdefault(fill.option_symbol, []).append(fill)
    total = Decimal("0")
    for leg in legs:
        leg_fills = by_symbol.get(leg.option_symbol, [])
        if not leg_fills:
            return None
        quantity = sum((fill.quantity for fill in leg_fills), Decimal("0"))
        if quantity != leg.quantity:
            return None
        for fill in leg_fills:
            total += (
                fill.price
                * fill.quantity
                * Decimal(leg.multiplier)
                * (Decimal("1") if leg.action == OrderAction.SELL else Decimal("-1"))
            )
    return total


def _entry_valuation(
    intent: TradeIntent,
    fee_per_leg: Decimal,
    slippage_bps: Decimal,
    fills: list[Fill] | None = None,
) -> _CostedCashFlow:
    gross_limit = _cash_flow(intent.legs)
    actual = _fill_cash_flow(fills or [], intent.legs)
    if actual is not None:
        gross = actual
        slippage_cost = gross_limit - actual
    else:
        gross = _cash_flow(
            intent.legs,
            {
                leg.option_symbol: _apply_slippage(leg.limit_price, leg.action, slippage_bps)
                for leg in intent.legs
            },
        )
        slippage_cost = gross_limit - gross
    fees = fee_per_leg * Decimal(len(intent.legs))
    return _CostedCashFlow(gross - fees, True, fees, slippage_cost)


def _exit_legs(position: PaperPosition) -> list[OrderLeg]:
    """Mirror legs that close every leg of the open position."""
    return [
        leg.model_copy(
            update={"action": OrderAction.BUY if leg.action == OrderAction.SELL else OrderAction.SELL}
        )
        for leg in position.intent.legs
    ]


def _exit_fill_cash_flow(
    position: PaperPosition, fills: list[Fill], exit_intent: TradeIntent | None = None
) -> Decimal | None:
    """Cash flow from real fills; ``None`` unless every exit leg is fully filled."""
    legs = exit_intent.legs if exit_intent is not None else _exit_legs(position)
    return _fill_cash_flow(fills, legs)


def _close_valuation(
    position: PaperPosition,
    quotes: dict[str, OptionQuote],
    fee_per_leg: Decimal,
    slippage_bps: Decimal,
    fills: list[Fill] | None = None,
    exit_intent: TradeIntent | None = None,
) -> _CostedCashFlow:
    """Mark-to-market (or actual-fill) closing cash flow, net of costs."""
    exit_legs: list[OrderLeg] = []
    raw_prices: dict[str, Decimal] = {}
    marks: dict[str, Decimal] = {}
    complete = True
    for leg in position.intent.legs:
        quote = quotes.get(leg.option_symbol)
        if quote is None:
            complete = False
            price = leg.limit_price
        else:
            # Closing a sold leg means buying at ask; closing a bought leg means selling at bid.
            price = quote.ask if leg.action == OrderAction.SELL else quote.bid
        raw_prices[leg.option_symbol] = price
        marks[leg.option_symbol] = price
        exit_legs.append(
            leg.model_copy(
                update={"action": OrderAction.BUY if leg.action == OrderAction.SELL else OrderAction.SELL}
            )
        )
    gross_limit = _cash_flow(exit_legs, raw_prices)
    actual = _exit_fill_cash_flow(position, fills or [], exit_intent)
    if actual is not None:
        gross = actual
        slippage_cost = gross_limit - actual
    else:
        gross = _cash_flow(
            exit_legs,
            {
                leg.option_symbol: _apply_slippage(
                    raw_prices[leg.option_symbol], leg.action, slippage_bps
                )
                for leg in exit_legs
            },
        )
        slippage_cost = gross_limit - gross
    fees = fee_per_leg * Decimal(len(position.intent.legs))
    return _CostedCashFlow(gross - fees, complete, fees, slippage_cost, marks)


def _reason(report: ExecutionReport) -> str:
    """Append the broker/risk reason (secret-free code) to an event detail."""
    return f" Reason: {report.error}." if report.error else ""


class PaperSession:
    """Stateful paper session: step snapshots, persist, resume."""

    def __init__(
        self,
        strategy: Strategy,
        *,
        initial_equity: Decimal = Decimal("1000000"),
        risk_budget: Decimal = Decimal("20000"),
        base_quantity: Decimal = Decimal("1"),
        account_id: str = "paper-sandbox",
        settings: Settings | None = None,
        broker: BrokerAdapter | None = None,
        audit_log: AuditLog | None = None,
        risk_gate: RiskGate | None = None,
        execution_engine: ExecutionEngine | None = None,
        kill_switch: KillSwitch | None = None,
        fee_per_leg: Decimal = Decimal("0"),
        slippage_bps: Decimal = Decimal("0"),
    ) -> None:
        if fee_per_leg < 0 or slippage_bps < 0:
            raise ValueError("Paper session costs cannot be negative")
        self.strategy = strategy
        self.initial_equity = initial_equity
        self.risk_budget = risk_budget
        self.base_quantity = base_quantity
        self.account_id = account_id
        self.fee_per_leg = fee_per_leg
        self.slippage_bps = slippage_bps
        if broker is None and settings is not None:
            # Only an explicitly configured external paper broker is instantiated.
            broker = create_broker_adapter(settings.broker_adapter, settings)
        self.broker: BrokerAdapter = broker or SandboxBrokerAdapter()
        self.broker_kind = getattr(self.broker, "source", None) or (
            "sandbox_in_memory" if isinstance(self.broker, SandboxBrokerAdapter) else "custom_paper"
        )
        if execution_engine is not None:
            self.execution_engine = execution_engine
        else:
            # Paper execution requires the server-side mode to be PAPER; the
            # session therefore forces it on its own settings copy.  Callers
            # that inject an engine keep full control (and its gates) themselves.
            paper_settings = (settings or Settings()).model_copy(
                update={"execution_mode": ExecutionMode.PAPER}
            )
            gate = risk_gate or RiskGate(
                paper_settings.risk_config(), kill_switch=kill_switch
            )
            self.execution_engine = ExecutionEngine(
                paper_settings,
                risk_gate=gate,
                broker=self.broker,
                audit_log=audit_log or MemoryAuditLog(),
            )
        self.risk_gate: RiskGate = self.execution_engine.risk_gate
        self._cash = initial_equity
        self._realized_pnl = Decimal("0")
        self._total_fees = Decimal("0")
        self._total_slippage = Decimal("0")
        self._peak_equity = initial_equity
        self._day_start_equity = initial_equity
        self._current_day: date | None = None
        self._last_unrealized = Decimal("0")
        self._last_marks_complete = True
        self._last_marks: dict[str, Decimal] = {}
        self._last_fees_to_exit = Decimal("0")
        self._last_slippage_to_exit = Decimal("0")
        self._processed_keys: set[str] = set()
        self._position: PaperPosition | None = None
        self._pending_entry: PaperPendingEntry | None = None
        self._trades: list[PaperTrade] = []
        self._events: list[PaperSessionEvent] = []
        self._equity_curve: list[EquityPoint] = []

    # ------------------------------------------------------------------ state
    def _real_fills(self, fills: list[Fill] | None) -> list[Fill]:
        """Use fills only from an external paper broker.

        The in-memory sandbox fills every order exactly at its limit, so its
        "fills" carry no market information; modeled slippage is applied to them
        instead.  External paper fills already embed real slippage and are used
        as-is (slippage_cost = limit - fill).
        """
        if self.broker_kind == "sandbox_in_memory":
            return []
        return list(fills or [])

    @property
    def snapshots_processed(self) -> int:
        return len(self._processed_keys)

    @property
    def events(self) -> list[PaperSessionEvent]:
        return list(self._events)

    @property
    def trades(self) -> list[PaperTrade]:
        return list(self._trades)

    @property
    def open_position(self) -> PaperPosition | None:
        return self._position

    @property
    def pending_entry(self) -> PaperPendingEntry | None:
        return self._pending_entry

    @property
    def active_symbol(self) -> str | None:
        """Underlying of the open position or working entry order, if any."""
        held = self._position or self._pending_entry
        return held.intent.legs[0].underlying_symbol if held else None

    @property
    def equity(self) -> Decimal:
        return self.initial_equity + self._realized_pnl + self._last_unrealized

    @property
    def cash(self) -> Decimal:
        return self._cash

    @property
    def realized_pnl(self) -> Decimal:
        return self._realized_pnl

    @property
    def unrealized_pnl(self) -> Decimal:
        return self._last_unrealized

    @property
    def margin_used(self) -> Decimal:
        """Alpha margin approximation: sum of ``max_loss`` of open positions.

        See the module docstring for the explicit limitation: this is a
        conservative proxy, not broker SPAN/portfolio margin.
        """
        return self._position.intent.max_loss if self._position else Decimal("0")

    def _account(self, snapshot: MarketSnapshot, equity: Decimal) -> AccountState:
        # AccountState requires positive equity; a wiped-out session is already
        # blocked by drawdown/daily-loss rules before it could get here.
        safe_equity = max(equity, Decimal("1"))
        return AccountState(
            account_id=self.account_id,
            equity=safe_equity,
            cash=max(self._cash, Decimal("0")),
            margin_used=self.margin_used,
            working_capital=self.initial_equity,
            daily_pnl=safe_equity - self._day_start_equity,
            day_start_equity=self._day_start_equity,
            peak_equity=max(self._peak_equity, safe_equity),
            as_of=snapshot.as_of,
            data_quality=snapshot.data_quality,
        )

    # ------------------------------------------------------------------- step
    def step(self, snapshot: MarketSnapshot) -> PaperSessionEvent:
        key = snapshot.as_of.isoformat()
        if key in self._processed_keys:
            event = PaperSessionEvent(
                timestamp=snapshot.as_of,
                action="skip",
                strategy_reason="ALREADY_PROCESSED",
                detail="Snapshot was already processed by this session (resume guard).",
            )
            self._events.append(event)
            return event

        if self._current_day is None:
            self._current_day = snapshot.as_of.date()
        elif snapshot.as_of.date() != self._current_day:
            self._current_day = snapshot.as_of.date()
            self._day_start_equity = self.equity

        quotes = {quote.option_symbol: quote for quote in snapshot.quotes}
        event = PaperSessionEvent(timestamp=snapshot.as_of, action="hold")

        # 1) Mark-to-market, working GTC exit reconciliation/reprice, then exit check.
        expired = self._expired_event(snapshot)
        if expired is not None:
            event = expired
        elif self._position is not None:
            close = _close_valuation(
                self._position, quotes, self.fee_per_leg, self.slippage_bps
            )
            self._last_unrealized = self._position.entry_cash_flow + close.cash_flow
            self._last_marks_complete = close.complete
            self._last_marks = close.marks
            self._last_fees_to_exit = close.fees
            self._last_slippage_to_exit = close.slippage_cost
            exit_event = self._maybe_exit(snapshot, quotes, close)
            if exit_event is not None:
                event = exit_event
        else:
            self._last_unrealized = Decimal("0")
            self._last_marks_complete = True
            self._last_marks = {}
            self._last_fees_to_exit = Decimal("0")
            self._last_slippage_to_exit = Decimal("0")

        # 2) Flat? Follow up a working entry, else ask the strategy (single campaign).
        if self._pending_entry is not None:
            event = self._reconcile_entry(snapshot)
        elif self._position is None:
            entry_event = self._maybe_enter(snapshot, event.action != "hold")
            if entry_event is not None:
                if event.action == "hold":
                    event = entry_event
                else:
                    event.detail = f"{event.detail} {entry_event.detail}".strip()
                    event.execution_status = entry_event.execution_status or event.execution_status

        # 3) Book-keeping: peak, equity curve, processed marker.
        equity_now = self.equity
        self._peak_equity = max(self._peak_equity, equity_now)
        drawdown = (
            max(Decimal("0"), (self._peak_equity - equity_now) / self._peak_equity)
            if self._peak_equity > 0
            else Decimal("0")
        )
        event.symbol = snapshot.symbol
        self._events.append(event)
        if event.execution_status == ExecutionStatus.ERROR.value:
            # Broker/transport failure: nothing was booked. Leave the snapshot
            # retryable so a later resume re-attempts it (stable idempotency key).
            return event
        self._processed_keys.add(key)
        self._equity_curve.append(
            EquityPoint(timestamp=snapshot.as_of, equity=equity_now, drawdown_pct=drawdown)
        )
        return event

    def _expired_event(self, snapshot: MarketSnapshot) -> PaperSessionEvent | None:
        """Settle a position whose options have expired (quotes no longer exist)."""
        position = self._position
        if position is None:
            return None
        legs = position.intent.legs
        if max(leg.expiration for leg in legs) >= snapshot.as_of.date():
            return None
        event = PaperSessionEvent(
            timestamp=snapshot.as_of,
            action="hold",
            strategy_reason="POSITION_EXPIRED",
            intent_id=position.intent.intent_id,
        )
        spot = next(
            (
                q.underlying_price
                for q in snapshot.quotes
                if q.underlying_symbol == legs[0].underlying_symbol and q.underlying_price
            ),
            None,
        )
        if self.broker_kind != "sandbox_in_memory" or spot is None:
            event.detail = (
                "Options expired. Check assignment/exercise at the broker, then restart "
                "with --fresh."
            )
            return event
        value = Decimal("0")
        for leg in legs:
            strike_gap = (
                leg.strike - spot if leg.right == OptionRight.PUT else spot - leg.strike
            )
            intrinsic = max(strike_gap, Decimal("0")) * leg.quantity * leg.multiplier
            value += intrinsic if leg.action == OrderAction.BUY else -intrinsic
        report = ExecutionReport(
            report_id=f"paper-expiry-{position.intent.intent_id}",
            intent_id=position.intent.intent_id,
            idempotency_key=f"paper-expiry-{position.intent.intent_id}",
            mode=ExecutionMode.PAPER,
            status=ExecutionStatus.FILLED,
            created_at=snapshot.as_of,
            updated_at=snapshot.as_of,
        )
        valuation = _CostedCashFlow(value, True, Decimal("0"), Decimal("0"))
        self._book_exit(position, snapshot.as_of, valuation, report, position.intent)
        event.action = "exit"
        event.detail = (
            f"Expired: settled at intrinsic value {value} using the underlying price {spot} "
            "of this snapshot (paper approximation)."
        )
        return event

    def _context(self, snapshot: MarketSnapshot) -> StrategyContext:
        return StrategyContext(
            account=self._account(snapshot, self.equity),
            regime=snapshot.regime,
            quotes=snapshot.quotes,
            earnings_events=snapshot.earnings_events,
            as_of=snapshot.as_of,
            data_quality=snapshot.data_quality,
            risk_budget=self.risk_budget,
            base_quantity=self.base_quantity,
            # Same definition as the backtest: completed campaigns so far.
            campaign_step=len(self._trades),
        )

    def _maybe_exit(
        self,
        snapshot: MarketSnapshot,
        quotes: dict[str, OptionQuote],
        close: _CostedCashFlow,
    ) -> PaperSessionEvent | None:
        position = self._position
        assert position is not None  # caller guarantees a position
        intent = position.intent
        event = PaperSessionEvent(
            timestamp=snapshot.as_of,
            action="hold",
            strategy_reason="POSITION_OPEN",
            intent_id=intent.intent_id,
        )
        context = self._context(snapshot)

        if position.exit_broker_order_id and position.exit_intent is not None:
            self._register_intent(position.exit_broker_order_id, position.exit_intent)

        # Working GTC exit at a broker with in-place repricing.
        if position.exit_report is not None and position.exit_broker_order_id:
            reconciled = self.execution_engine.reconcile(position.exit_report.model_copy(deep=True))
            position.exit_report = reconciled.model_copy(deep=True)
            # A replaced order continues under a new broker id.
            position.exit_broker_order_id = reconciled.broker_order_id
            if reconciled.status in {ExecutionStatus.FILLED, ExecutionStatus.PARTIALLY_FILLED}:
                fills = self._real_fills(reconciled.fills)
                # Only the sandbox may be booked without fills (modeled prices).
                complete = self.broker_kind == "sandbox_in_memory" or (
                    _exit_fill_cash_flow(position, fills, position.exit_intent) is not None
                )
                if reconciled.status == ExecutionStatus.FILLED and complete:
                    exit_valuation = _close_valuation(
                        position,
                        quotes,
                        self.fee_per_leg,
                        self.slippage_bps,
                        fills=fills,
                        exit_intent=position.exit_intent,
                    )
                    self._book_exit(position, snapshot.as_of, exit_valuation, reconciled, position.exit_intent or intent)
                    event.action = "exit"
                    event.intent_id = (position.exit_intent or intent).intent_id
                    event.execution_status = reconciled.status.value
                    event.detail = "Working GTC exit filled at broker (reconciled)."
                    return event
                # Partial fill (or a FILLED status with incomplete fills): keep the
                # position and the working order, never book modeled prices.
                event.execution_status = ExecutionStatus.PARTIALLY_FILLED.value
                event.detail = (
                    "Working GTC exit partially filled; position stays open until the "
                    "broker reports a complete fill."
                )
                return event
            elif reconciled.status in {
                ExecutionStatus.CANCELLED,
                ExecutionStatus.REJECTED,
                ExecutionStatus.EXPIRED,
            }:
                if self._real_fills(reconciled.fills):
                    # Part of the position is already closed: a new full-size close
                    # order would open the opposite position.
                    event.execution_status = reconciled.status.value
                    event.detail = (
                        "Exit order closed after a partial fill. Reconcile the position at "
                        "the broker manually, then restart with --fresh."
                    )
                    return event
                # Broker closed/cancelled the working exit; fall back to a new limit intent.
                position.exit_report = None
                position.exit_broker_order_id = None
                position.exit_intent = None
            elif not getattr(self.broker, "supports_reprice", False):
                event.execution_status = reconciled.status.value
                event.detail = "Exit order still working at the broker; no new order is sent."
                return event

        target_pct = intent.profit_target_pct
        if target_pct is None or position.entry_cash_flow <= 0:
            event.detail = "Open position held (no profit target configured)."
            return event
        if not close.complete:
            event.detail = "Open position held (closing quotes incomplete)."
            return event
        target_cost = position.entry_cash_flow * (Decimal("1") - target_pct)
        close_cost = -close.cash_flow
        working_exit = (
            position.exit_report is not None
            and position.exit_broker_order_id is not None
            and getattr(self.broker, "supports_reprice", False)
        )
        exit_intent = self._build_exit_intent(position, quotes, snapshot.as_of)
        if working_exit and position.exit_intent is not None:
            same_limits = [
                leg.limit_price for leg in exit_intent.legs
            ] == [leg.limit_price for leg in position.exit_intent.legs]
            if same_limits:
                event.detail = (
                    f"Working GTC exit unchanged at close cost {close_cost} "
                    f"(target {target_cost}); no reprice needed."
                )
                return event
        if close_cost > target_cost and not working_exit:
            event.detail = (
                f"Open position held; close cost {close_cost} above target {target_cost}."
            )
            return event

        if working_exit:
            # Reprice the working GTC exit through risk gate + audit instead of
            # submitting a brand-new close intent.
            report = self.execution_engine.reprice(
                position.exit_broker_order_id or "",
                exit_intent,
                context,
                mode=ExecutionMode.PAPER,
            )
            action_label = "GTC exit repriced"
        else:
            report = self.execution_engine.execute(exit_intent, context, mode=ExecutionMode.PAPER)
            action_label = "exit submitted"

        event.action = "exit"
        event.intent_id = exit_intent.intent_id
        event.execution_status = report.status.value
        event.risk_codes = _risk_codes(report)
        event.detail = (
            f"Profit target reached: close cost {close_cost} <= target {target_cost}; "
            f"{action_label} (status {report.status.value})."
            + _reason(report)
        )
        fills = self._real_fills(report.fills)
        incomplete = (
            report.status == ExecutionStatus.FILLED
            and self.broker_kind != "sandbox_in_memory"
            and _exit_fill_cash_flow(position, fills, exit_intent) is None
        )
        live_order = report.broker_order_id and (
            incomplete
            or report.status
            in {ExecutionStatus.SUBMITTED, ExecutionStatus.PARTIALLY_FILLED}
        )
        if live_order:
            # Keep tracking the order so later snapshots never send a second one.
            position.exit_report = report.model_copy(deep=True)
            position.exit_broker_order_id = report.broker_order_id
            position.exit_intent = exit_intent
        if incomplete:
            # Fail closed: a "filled" broker status without complete fills must not
            # be booked at modeled prices. The position stays open.
            event.execution_status = ExecutionStatus.PARTIALLY_FILLED.value
            event.detail += " Broker reported FILLED with incomplete fills; position stays open."
        elif report.status == ExecutionStatus.FILLED:
            exit_valuation = _close_valuation(
                position,
                quotes,
                self.fee_per_leg,
                self.slippage_bps,
                fills=fills,
                exit_intent=exit_intent,
            )
            self._book_exit(position, snapshot.as_of, exit_valuation, report, exit_intent)
        elif working_exit and not live_order:
            # Replacement refused or blocked. The old order may still be live, so it
            # stays tracked; only a broker-confirmed cancel/reject releases it.
            event.detail += " Repricing refused; the working exit order stays tracked."
        return event

    def _book_exit(
        self,
        position: PaperPosition,
        as_of: datetime,
        valuation: _CostedCashFlow,
        report: ExecutionReport,
        exit_intent: TradeIntent,
    ) -> None:
        exit_cf = valuation.cash_flow
        realized = position.entry_cash_flow + exit_cf
        self._realized_pnl += realized
        self._cash += exit_cf
        self._total_fees += position.entry_fees + valuation.fees
        self._total_slippage += position.entry_slippage + valuation.slippage_cost
        self._trades.append(
            PaperTrade(
                trade_id=f"paper-{position.intent.intent_id}-{exit_intent.intent_id}",
                strategy=position.intent.strategy,
                entry_intent_id=position.intent.intent_id,
                exit_intent_id=exit_intent.intent_id,
                entry_time=position.entry_time,
                exit_time=as_of,
                entry_cash_flow=position.entry_cash_flow,
                exit_cash_flow=exit_cf,
                realized_pnl=realized,
                entry_report_id=position.entry_report_id,
                exit_report_id=report.report_id,
                entry_fees=position.entry_fees,
                exit_fees=valuation.fees,
                slippage_cost=position.entry_slippage + valuation.slippage_cost,
                underlying=position.intent.legs[0].underlying_symbol,
                legs=[
                    f"{leg.action.value} {leg.right.value} {leg.strike} {leg.expiration}"
                    for leg in position.intent.legs
                ],
                quantity=position.intent.legs[0].quantity,
                max_loss=position.intent.max_loss,
                exit_reason=(
                    "Verfall" if report.report_id.startswith("paper-expiry-") else "Gewinnziel"
                ),
            )
        )
        self._position = None
        self._last_unrealized = Decimal("0")
        self._last_marks_complete = True
        self._last_marks = {}
        self._last_fees_to_exit = Decimal("0")
        self._last_slippage_to_exit = Decimal("0")

    def _maybe_enter(self, snapshot: MarketSnapshot, exited_today: bool) -> PaperSessionEvent | None:
        context = self._context(snapshot)
        decision = self.strategy.build_decision(context)
        event = PaperSessionEvent(
            timestamp=snapshot.as_of,
            action="skip",
            strategy_reason=decision.reason,
            detail="Strategy placed no intent.",
        )
        if decision.intent is None:
            return event
        report = self.execution_engine.execute(
            decision.intent, context, mode=ExecutionMode.PAPER
        )
        event.action = "entry"
        event.intent_id = decision.intent.intent_id
        event.execution_status = report.status.value
        event.risk_codes = _risk_codes(report)
        event.detail = (
            f"Entry submitted (status {report.status.value})"
            + (" after same-snapshot exit." if exited_today else ".")
            + _reason(report)
        )
        fills = self._real_fills(report.fills)
        filled = report.status == ExecutionStatus.FILLED and (
            self.broker_kind == "sandbox_in_memory"
            or _fill_cash_flow(fills, decision.intent.legs) is not None
        )
        if filled:
            self._open_position(snapshot, decision.intent, report, fills)
        elif report.broker_order_id and report.status in {
            ExecutionStatus.SUBMITTED,
            ExecutionStatus.PARTIALLY_FILLED,
            ExecutionStatus.FILLED,
        }:
            # The order is live at the broker: remember it, or the next snapshot
            # would submit a second one.
            self._pending_entry = PaperPendingEntry(
                intent=decision.intent, report=report.model_copy(deep=True)
            )
            event.detail += " Entry order is working at the broker."
        return event

    def _register_intent(self, order_id: str, intent: TradeIntent) -> None:
        register = getattr(self.broker, "register_intent", None)
        if register is not None:
            register(order_id, intent)

    def _reconcile_entry(self, snapshot: MarketSnapshot) -> PaperSessionEvent:
        pending = self._pending_entry
        assert pending is not None  # caller guarantees a pending entry
        self._register_intent(pending.report.broker_order_id or "", pending.intent)
        report = self.execution_engine.reconcile(pending.report.model_copy(deep=True))
        event = PaperSessionEvent(
            timestamp=snapshot.as_of,
            action="hold",
            strategy_reason="ENTRY_PENDING",
            intent_id=pending.intent.intent_id,
            execution_status=report.status.value,
            detail="Entry order still working at the broker; no new order is sent.",
        )
        fills = self._real_fills(report.fills)
        complete = _fill_cash_flow(fills, pending.intent.legs) is not None
        if report.status == ExecutionStatus.FILLED and complete:
            self._open_position(snapshot, pending.intent, report, fills)
            self._pending_entry = None
            event.action = "entry"
            event.detail = "Working entry filled at broker (reconciled)."
        elif report.status in {
            ExecutionStatus.CANCELLED,
            ExecutionStatus.REJECTED,
            ExecutionStatus.EXPIRED,
        }:
            if fills:
                event.detail = (
                    "Entry order closed after a partial fill. Reconcile the position at the "
                    "broker manually, then restart with --fresh."
                )
            else:
                self._pending_entry = None
                event.detail = "Entry order closed without a fill."
        else:
            pending.report = report
        return event

    def _open_position(
        self,
        snapshot: MarketSnapshot,
        intent: TradeIntent,
        report: ExecutionReport,
        fills: list[Fill],
    ) -> None:
        entry = _entry_valuation(
            intent, self.fee_per_leg, self.slippage_bps, fills=fills
        )
        self._cash += entry.cash_flow
        self._position = PaperPosition(
            intent=intent,
            entry_time=snapshot.as_of,
            entry_cash_flow=entry.cash_flow,
            entry_report_id=report.report_id,
            entry_fees=entry.fees,
            entry_slippage=entry.slippage_cost,
        )
        close = _close_valuation(
            self._position,
            {q.option_symbol: q for q in snapshot.quotes},
            self.fee_per_leg,
            self.slippage_bps,
        )
        self._last_unrealized = self._position.entry_cash_flow + close.cash_flow
        self._last_marks_complete = close.complete
        self._last_marks = close.marks
        self._last_fees_to_exit = close.fees
        self._last_slippage_to_exit = close.slippage_cost

    def _build_exit_intent(
        self,
        position: PaperPosition,
        quotes: dict[str, OptionQuote],
        as_of: datetime,
    ) -> TradeIntent:
        legs: list[OrderLeg] = []
        close_prices: dict[str, Decimal] = {}
        for leg in position.intent.legs:
            quote = quotes[leg.option_symbol]
            closing_sell = leg.action == OrderAction.SELL
            price = quote.ask if closing_sell else quote.bid
            close_prices[leg.option_symbol] = price
            legs.append(
                leg.model_copy(
                    update={
                        "action": OrderAction.BUY if closing_sell else OrderAction.SELL,
                        "limit_price": price,
                    }
                )
            )
        exit_cf = _cash_flow(legs)
        # Capital committed to close = the net debit, at least a tick.  Counting the
        # bought-back leg without the sold one would let the per-trade risk limit
        # block the exit of a spread.
        committed = max(-exit_cf, Decimal("0.01"))
        digest = sha256_text(
            canonical_json(
                {
                    "exit_for": position.intent.intent_id,
                    "as_of": as_of.isoformat(),
                    "legs": [
                        {
                            "symbol": leg.option_symbol,
                            "action": leg.action.value,
                            "limit": str(leg.limit_price),
                        }
                        for leg in legs
                    ],
                }
            )
        )[:20]
        return TradeIntent(
            intent_id=f"paper-exit-{digest}",
            strategy=position.intent.strategy + "-paper-exit",
            account_id=position.intent.account_id,
            legs=legs,
            time_in_force=TimeInForce.GTC,
            max_loss=committed,
            capital_at_risk=committed,
            expected_premium=exit_cf,
            created_at=as_of,
            expires_at=as_of + timedelta(days=1),
            idempotency_key=f"paper-exit-{digest}-idempotency",
            metadata={
                "exit_for": position.intent.intent_id,
                "paper_profit_target_exit": True,
                "close_prices": {key: str(value) for key, value in close_prices.items()},
            },
        )

    def run(self, snapshots: list[MarketSnapshot]) -> PaperSessionReport:
        for snapshot in sorted(snapshots, key=lambda item: item.as_of):
            self.step(snapshot)
        return self.report()

    # ----------------------------------------------------------------- report
    def report(self) -> PaperSessionReport:
        open_views: list[PaperOpenPositionView] = []
        if self._position is not None:
            open_views.append(
                PaperOpenPositionView(
                    intent_id=self._position.intent.intent_id,
                    strategy=self._position.intent.strategy,
                    legs=[leg.option_symbol for leg in self._position.intent.legs],
                    entry_time=self._position.entry_time,
                    entry_cash_flow=self._position.entry_cash_flow,
                    unrealized_pnl=self._last_unrealized,
                    marks_complete=self._last_marks_complete,
                    profit_target_pct=self._position.intent.profit_target_pct,
                    fees_to_exit=self._last_fees_to_exit,
                    slippage_to_exit=self._last_slippage_to_exit,
                    exit_broker_order_id=self._position.exit_broker_order_id,
                )
            )
        max_drawdown = max(
            (point.drawdown_pct for point in self._equity_curve), default=Decimal("0")
        )
        return PaperSessionReport(
            strategy=self.strategy.name,
            broker=self.broker_kind,
            account_id=self.account_id,
            initial_equity=self.initial_equity,
            equity=self.equity,
            cash=self._cash,
            margin_used=self.margin_used,
            realized_pnl=self._realized_pnl,
            unrealized_pnl=self._last_unrealized,
            peak_equity=self._peak_equity,
            max_drawdown_pct=max_drawdown,
            snapshots_processed=self.snapshots_processed,
            trades=list(self._trades),
            open_positions=open_views,
            events=list(self._events),
            equity_curve=list(self._equity_curve),
            metadata={
                "broker_kind": self.broker_kind,
                "fills_at_limit_only": self.broker_kind == "sandbox_in_memory",
                "fee_per_leg": str(self.fee_per_leg),
                "slippage_bps": str(self.slippage_bps),
                "fees_modeled": self.fee_per_leg > 0,
                "slippage_modeled": self.slippage_bps > 0,
                "total_fees_modeled": str(self._total_fees),
                "total_slippage_modeled": str(self._total_slippage),
                "margin_basis": "ALPHA_MAX_LOSS_APPROXIMATION",
                "margin_alpha_limitation": (
                    "margin_used sums intent.max_loss of open positions; this is a "
                    "conservative Alpha proxy, NOT broker SPAN/portfolio margin "
                    "(no assignment, pin, concentration or intraday variation add-ons)."
                ),
                "gtc_exit_reprice_supported": bool(
                    getattr(self.broker, "supports_reprice", False)
                ),
                "gtc_exit_fallback": (
                    "Fresh limit exit intent only after the broker confirms the old order "
                    "is closed without a fill; never a market order."
                ),
                "kill_switch_active": self.risk_gate.kill_switch.active,
                "pending_entry_order_id": (
                    self._pending_entry.report.broker_order_id if self._pending_entry else None
                ),
                "single_campaign": True,
            },
        )

    # ------------------------------------------------------------- persistence
    def state_dict(self) -> dict[str, Any]:
        return {
            "version": STATE_VERSION,
            "strategy": self.strategy.name,
            "account_id": self.account_id,
            "broker_kind": self.broker_kind,
            "fee_per_leg": str(self.fee_per_leg),
            "slippage_bps": str(self.slippage_bps),
            "initial_equity": str(self.initial_equity),
            "risk_budget": str(self.risk_budget),
            "base_quantity": str(self.base_quantity),
            "cash": str(self._cash),
            "realized_pnl": str(self._realized_pnl),
            "total_fees": str(self._total_fees),
            "total_slippage": str(self._total_slippage),
            "peak_equity": str(self._peak_equity),
            "day_start_equity": str(self._day_start_equity),
            "current_day": self._current_day.isoformat() if self._current_day else None,
            "last_unrealized": str(self._last_unrealized),
            "last_marks_complete": self._last_marks_complete,
            "last_marks": {key: str(value) for key, value in self._last_marks.items()},
            "last_fees_to_exit": str(self._last_fees_to_exit),
            "last_slippage_to_exit": str(self._last_slippage_to_exit),
            "processed": sorted(self._processed_keys),
            "open_position": self._position.model_dump(mode="json") if self._position else None,
            "pending_entry": (
                self._pending_entry.model_dump(mode="json") if self._pending_entry else None
            ),
            "closed_trades": [trade.model_dump(mode="json") for trade in self._trades],
            "events": [event.model_dump(mode="json") for event in self._events],
            "equity_curve": [point.model_dump(mode="json") for point in self._equity_curve],
            "kill_switch": self.risk_gate.kill_switch.snapshot(),
        }

    def restore_state(self, data: dict[str, Any]) -> None:
        if not isinstance(data, dict) or data.get("version") != STATE_VERSION:
            raise ValueError(
                f"Unsupported paper state version: "
                f"{data.get('version') if isinstance(data, dict) else type(data).__name__}"
            )
        if data.get("strategy") != self.strategy.name:
            raise ValueError(
                f"Paper state belongs to strategy {data.get('strategy')!r}, "
                f"not {self.strategy.name!r}; refusing to resume."
            )
        try:
            state_fees = Decimal(str(data.get("fee_per_leg", "0")))
            state_slippage = Decimal(str(data.get("slippage_bps", "0")))
        except (InvalidOperation, TypeError, ValueError) as exc:
            raise ValueError(f"Paper state cost parameters are invalid: {exc}") from exc
        if data.get("broker_kind", "sandbox_in_memory") != self.broker_kind:
            raise ValueError(
                f"Paper state was recorded with broker {data.get('broker_kind')!r}, "
                f"not {self.broker_kind!r}; use --fresh or the same --broker."
            )
        if state_fees != self.fee_per_leg or state_slippage != self.slippage_bps:
            raise ValueError(
                "Paper state cost model differs from this session "
                f"(state fee_per_leg={state_fees}, slippage_bps={state_slippage}); "
                "refusing to resume with mixed accounting."
            )
        self._validate_resume_configuration(data)
        try:
            self._cash = _state_decimal(data, "cash")
            self._realized_pnl = _state_decimal(data, "realized_pnl")
            self._total_fees = _state_decimal(data, "total_fees", "0")
            self._total_slippage = _state_decimal(data, "total_slippage", "0")
            self._peak_equity = _state_decimal(data, "peak_equity")
            self._day_start_equity = _state_decimal(data, "day_start_equity")
            self._last_unrealized = _state_decimal(data, "last_unrealized", "0")
            self._last_marks_complete = bool(data.get("last_marks_complete", True))
            self._last_marks = {
                str(key): _state_decimal({key: value}, key)
                for key, value in (data.get("last_marks") or {}).items()
            }
            self._last_fees_to_exit = _state_decimal(data, "last_fees_to_exit", "0")
            self._last_slippage_to_exit = _state_decimal(data, "last_slippage_to_exit", "0")
            self._current_day = (
                date.fromisoformat(data["current_day"]) if data.get("current_day") else None
            )
            self._processed_keys = set(data.get("processed", []))
            raw_position = data.get("open_position")
            self._position = PaperPosition.model_validate(raw_position) if raw_position else None
            raw_pending = data.get("pending_entry")
            self._pending_entry = (
                PaperPendingEntry.model_validate(raw_pending) if raw_pending else None
            )
            self._trades = [PaperTrade.model_validate(item) for item in data.get("closed_trades", [])]
            self._events = [PaperSessionEvent.model_validate(item) for item in data.get("events", [])]
            self._equity_curve = [
                EquityPoint.model_validate(item) for item in data.get("equity_curve", [])
            ]
        except (KeyError, TypeError, ValueError) as exc:
            raise ValueError(f"Paper state file is corrupt or incomplete: {exc}") from exc
        self._restore_kill_switch(data)

    def _validate_resume_configuration(self, data: dict[str, Any]) -> None:
        """Refuse to resume a state that belongs to a different mandate or account."""
        stored_account = data.get("account_id")
        if stored_account != self.account_id:
            raise ValueError(
                f"Paper state belongs to account {stored_account!r}, not {self.account_id!r}; "
                "refusing to resume."
            )
        for field_name, current in (
            ("initial_equity", self.initial_equity),
            ("risk_budget", self.risk_budget),
            ("base_quantity", self.base_quantity),
        ):
            stored = _state_decimal(data, field_name)
            if stored != current:
                raise ValueError(
                    f"Paper state {field_name}={stored} does not match this session's "
                    f"{current}; refusing to resume with mixed mandates."
                )

    def _restore_kill_switch(self, data: dict[str, Any]) -> None:
        stored = data.get("kill_switch")
        if not isinstance(stored, dict):
            metadata = data.get("metadata")
            if isinstance(metadata, dict) and metadata.get("kill_switch_active"):
                stored = {"active": True, "reason": None, "actor": None, "activated_at": None}
        if not isinstance(stored, dict) or not stored.get("active"):
            return
        activated_at = stored.get("activated_at")
        try:
            parsed_at = datetime.fromisoformat(activated_at) if activated_at else None
        except (TypeError, ValueError) as exc:
            raise ValueError(f"Paper state kill switch timestamp is invalid: {activated_at!r}") from exc
        self.risk_gate.kill_switch.restore(
            str(stored.get("reason") or "restored from paper state"),
            actor=str(stored.get("actor") or "state_restore"),
            activated_at=parsed_at,
        )

    def save_state(self, path: str | Path) -> Path:
        state_path = Path(path)
        state_path.parent.mkdir(parents=True, exist_ok=True)
        tmp_path = state_path.with_suffix(state_path.suffix + ".tmp")
        tmp_path.write_text(
            json.dumps(self.state_dict(), indent=2, sort_keys=True) + "\n", encoding="utf-8"
        )
        tmp_path.replace(state_path)
        return state_path

    def load_state_file(self, path: str | Path) -> None:
        state_path = Path(path)
        if not state_path.is_file():
            raise FileNotFoundError(f"Paper state file not found: {state_path}")
        try:
            data = json.loads(state_path.read_text(encoding="utf-8"))
        except json.JSONDecodeError as exc:
            raise ValueError(f"Paper state file is not valid JSON: {state_path} ({exc})") from exc
        self.restore_state(data)


def _risk_codes(report: ExecutionReport) -> list[str]:
    decision = report.metadata.get("risk_decision") or {}
    return [str(reason.get("code")) for reason in decision.get("reasons", []) if reason.get("code")]
