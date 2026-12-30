"""Resumable paper-trading session on the deterministic sandbox broker.

A paper session replays snapshots one by one through strategy, risk gate and
the :class:`~app.execution_engine.broker.SandboxBrokerAdapter`.  It mirrors the
backtester's single-campaign semantics: at most one position is open at a time,
and a position with a ``profit_target_pct`` is closed at the first snapshot
whose closing quotes reach the target (buy back at ask / sell at bid).

Honest limitations of the alpha paper mode:

* Fills happen instantly at the intent's limit price.  No fees, slippage,
  partial fills or queueing are modelled; realised P&L is therefore gross.
* The sandbox broker keeps orders in memory only.  The session itself is
  persisted (open position, closed trades, cash, equity) to a JSON state file
  so a session can be resumed after a restart without duplicating snapshots.
* Market data comes from the caller (mock adapter, demo snapshots or a
  ``--data`` file).  No vendor feed is wired in alpha.
* Margin is not accounted; ``AccountState.margin_used`` stays zero and the
  equity used for risk checks is mark-to-market (realised + unrealised).
"""
from __future__ import annotations

import json
from datetime import date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

from pydantic import Field

from app.audit_monitor.base import AuditLog
from app.audit_monitor.memory import MemoryAuditLog
from app.backtest.models import EquityPoint
from app.config import Settings
from app.execution_engine import ExecutionEngine, SandboxBrokerAdapter
from app.execution_engine.broker import BrokerAdapter
from app.risk_gate import RiskGate
from app.risk_gate.kill_switch import KillSwitch
from app.schemas import (
    AccountState,
    AppModel,
    ExecutionMode,
    ExecutionReport,
    ExecutionStatus,
    MarketSnapshot,
    OptionQuote,
    OrderAction,
    OrderLeg,
    StrategyContext,
    TimeInForce,
    TradeIntent,
)
from app.strategies.base import Strategy
from app.utils import canonical_json, sha256_text

STATE_VERSION = 1


class PaperSessionEvent(AppModel):
    """One processed snapshot: what the strategy/risk/broker did."""

    timestamp: datetime
    action: str
    strategy_reason: str | None = None
    risk_codes: list[str] = Field(default_factory=list)
    execution_status: str | None = None
    intent_id: str | None = None
    detail: str = ""


class PaperTrade(AppModel):
    """A closed paper round-trip (entry + profit-target exit)."""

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


class PaperPosition(AppModel):
    """An open paper position plus its entry accounting."""

    intent: TradeIntent
    entry_time: datetime
    entry_cash_flow: Decimal
    entry_report_id: str


class PaperOpenPositionView(AppModel):
    intent_id: str
    strategy: str
    legs: list[str]
    entry_time: datetime
    entry_cash_flow: Decimal
    unrealized_pnl: Decimal
    marks_complete: bool
    profit_target_pct: Decimal | None = None


class PaperSessionReport(AppModel):
    strategy: str
    mode: str = "PAPER"
    broker: str = "sandbox"
    account_id: str
    initial_equity: Decimal
    equity: Decimal
    cash: Decimal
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


def _cash_flow(legs: list[OrderLeg]) -> Decimal:
    """Positive = net credit received; negative = net debit paid."""
    return sum(
        (leg.notional if leg.action == OrderAction.SELL else -leg.notional for leg in legs),
        Decimal("0"),
    )


def _close_cash_flow(position: PaperPosition, quotes: dict[str, OptionQuote]) -> tuple[Decimal, bool]:
    """Cash flow of closing ``position`` at ``quotes``; second value = marks complete."""
    total = Decimal("0")
    complete = True
    for leg in position.intent.legs:
        quote = quotes.get(leg.option_symbol)
        if quote is None:
            complete = False
            price = leg.limit_price
        else:
            # Closing a sold leg means buying at ask; closing a bought leg means selling at bid.
            price = quote.ask if leg.action == OrderAction.SELL else quote.bid
        notional = price * leg.quantity * Decimal(leg.multiplier)
        total += -notional if leg.action == OrderAction.SELL else notional
    return total, complete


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
    ) -> None:
        self.strategy = strategy
        self.initial_equity = initial_equity
        self.risk_budget = risk_budget
        self.base_quantity = base_quantity
        self.account_id = account_id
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
                broker=broker or SandboxBrokerAdapter(),
                audit_log=audit_log or MemoryAuditLog(),
            )
        self.risk_gate: RiskGate = self.execution_engine.risk_gate
        self._cash = initial_equity
        self._realized_pnl = Decimal("0")
        self._peak_equity = initial_equity
        self._day_start_equity = initial_equity
        self._current_day: date | None = None
        self._last_unrealized = Decimal("0")
        self._last_marks_complete = True
        self._processed_keys: set[str] = set()
        self._position: PaperPosition | None = None
        self._trades: list[PaperTrade] = []
        self._events: list[PaperSessionEvent] = []
        self._equity_curve: list[EquityPoint] = []

    # ------------------------------------------------------------------ state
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

    def _account(self, snapshot: MarketSnapshot, equity: Decimal) -> AccountState:
        # AccountState requires positive equity; a wiped-out session is already
        # blocked by drawdown/daily-loss rules before it could get here.
        safe_equity = max(equity, Decimal("1"))
        return AccountState(
            account_id=self.account_id,
            equity=safe_equity,
            cash=max(self._cash, Decimal("0")),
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

        # 1) Mark-to-market, then profit-target exit check.
        if self._position is not None:
            close_cf, complete = _close_cash_flow(self._position, quotes)
            self._last_unrealized = self._position.entry_cash_flow + close_cf
            self._last_marks_complete = complete
            exit_event = self._maybe_exit(snapshot, quotes, close_cf, complete)
            if exit_event is not None:
                event = exit_event
        else:
            self._last_unrealized = Decimal("0")
            self._last_marks_complete = True

        # 2) Flat? Ask the strategy for a new entry (single campaign).
        if self._position is None:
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
        self._equity_curve.append(
            EquityPoint(timestamp=snapshot.as_of, equity=equity_now, drawdown_pct=drawdown)
        )
        self._processed_keys.add(key)
        self._events.append(event)
        return event

    def _maybe_exit(
        self,
        snapshot: MarketSnapshot,
        quotes: dict[str, OptionQuote],
        close_cf: Decimal,
        complete: bool,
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
        target_pct = intent.profit_target_pct
        if target_pct is None or position.entry_cash_flow <= 0:
            event.detail = "Open position held (no profit target configured)."
            return event
        target_cost = position.entry_cash_flow * (Decimal("1") - target_pct)
        close_cost = -close_cf
        if not complete:
            event.detail = "Open position held (closing quotes incomplete)."
            return event
        if close_cost > target_cost:
            event.detail = (
                f"Open position held; close cost {close_cost} above target {target_cost}."
            )
            return event

        exit_intent = self._build_exit_intent(position, quotes, snapshot.as_of)
        context = StrategyContext(
            account=self._account(snapshot, self.equity),
            regime=snapshot.regime,
            quotes=snapshot.quotes,
            earnings_events=snapshot.earnings_events,
            as_of=snapshot.as_of,
            data_quality=snapshot.data_quality,
            risk_budget=self.risk_budget,
            base_quantity=self.base_quantity,
        )
        report = self.execution_engine.execute(exit_intent, context, mode=ExecutionMode.PAPER)
        event.action = "exit"
        event.intent_id = exit_intent.intent_id
        event.execution_status = report.status.value
        event.risk_codes = _risk_codes(report)
        event.detail = (
            f"Profit target reached: close cost {close_cost} <= target {target_cost}; "
            f"exit submitted (status {report.status.value})."
        )
        if report.status == ExecutionStatus.FILLED:
            exit_cf = _cash_flow(exit_intent.legs)
            realized = position.entry_cash_flow + exit_cf
            self._realized_pnl += realized
            self._cash += exit_cf
            self._trades.append(
                PaperTrade(
                    trade_id=f"paper-{position.intent.intent_id}-{exit_intent.intent_id}",
                    strategy=intent.strategy,
                    entry_intent_id=intent.intent_id,
                    exit_intent_id=exit_intent.intent_id,
                    entry_time=position.entry_time,
                    exit_time=snapshot.as_of,
                    entry_cash_flow=position.entry_cash_flow,
                    exit_cash_flow=exit_cf,
                    realized_pnl=realized,
                    entry_report_id=position.entry_report_id,
                    exit_report_id=report.report_id,
                )
            )
            self._position = None
            self._last_unrealized = Decimal("0")
        return event

    def _maybe_enter(self, snapshot: MarketSnapshot, exited_today: bool) -> PaperSessionEvent | None:
        context = StrategyContext(
            account=self._account(snapshot, self.equity),
            regime=snapshot.regime,
            quotes=snapshot.quotes,
            earnings_events=snapshot.earnings_events,
            as_of=snapshot.as_of,
            data_quality=snapshot.data_quality,
            risk_budget=self.risk_budget,
            base_quantity=self.base_quantity,
        )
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
        )
        if report.status == ExecutionStatus.FILLED:
            entry_cf = _cash_flow(decision.intent.legs)
            self._cash += entry_cf
            self._position = PaperPosition(
                intent=decision.intent,
                entry_time=snapshot.as_of,
                entry_cash_flow=entry_cf,
                entry_report_id=report.report_id,
            )
            close_cf, complete = _close_cash_flow(
                self._position, {q.option_symbol: q for q in snapshot.quotes}
            )
            self._last_unrealized = entry_cf + close_cf
            self._last_marks_complete = complete
        return event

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
        # Capital committed to close = gross debit legs (buys), at least a tick.
        gross_debit = sum(
            (leg.notional for leg in legs if leg.action == OrderAction.BUY), Decimal("0")
        )
        committed = max(gross_debit, abs(exit_cf), Decimal("0.01"))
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
                )
            )
        max_drawdown = max(
            (point.drawdown_pct for point in self._equity_curve), default=Decimal("0")
        )
        return PaperSessionReport(
            strategy=self.strategy.name,
            account_id=self.account_id,
            initial_equity=self.initial_equity,
            equity=self.equity,
            cash=self._cash,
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
                "broker_kind": "sandbox_in_memory",
                "fills_at_limit_only": True,
                "fees_modeled": False,
                "slippage_modeled": False,
                "kill_switch_active": self.risk_gate.kill_switch.active,
                "single_campaign": True,
            },
        )

    # ------------------------------------------------------------- persistence
    def state_dict(self) -> dict[str, Any]:
        return {
            "version": STATE_VERSION,
            "strategy": self.strategy.name,
            "account_id": self.account_id,
            "initial_equity": str(self.initial_equity),
            "risk_budget": str(self.risk_budget),
            "base_quantity": str(self.base_quantity),
            "cash": str(self._cash),
            "realized_pnl": str(self._realized_pnl),
            "peak_equity": str(self._peak_equity),
            "day_start_equity": str(self._day_start_equity),
            "current_day": self._current_day.isoformat() if self._current_day else None,
            "last_unrealized": str(self._last_unrealized),
            "last_marks_complete": self._last_marks_complete,
            "processed": sorted(self._processed_keys),
            "open_position": self._position.model_dump(mode="json") if self._position else None,
            "closed_trades": [trade.model_dump(mode="json") for trade in self._trades],
            "events": [event.model_dump(mode="json") for event in self._events],
            "equity_curve": [point.model_dump(mode="json") for point in self._equity_curve],
        }

    def restore_state(self, data: dict[str, Any]) -> None:
        if not isinstance(data, dict) or data.get("version") != STATE_VERSION:
            raise ValueError(f"Unsupported paper state version: {data.get('version') if isinstance(data, dict) else type(data).__name__}")
        if data.get("strategy") != self.strategy.name:
            raise ValueError(
                f"Paper state belongs to strategy {data.get('strategy')!r}, "
                f"not {self.strategy.name!r}; refusing to resume."
            )
        try:
            self._cash = Decimal(str(data["cash"]))
            self._realized_pnl = Decimal(str(data["realized_pnl"]))
            self._peak_equity = Decimal(str(data["peak_equity"]))
            self._day_start_equity = Decimal(str(data["day_start_equity"]))
            self._last_unrealized = Decimal(str(data.get("last_unrealized", "0")))
            self._last_marks_complete = bool(data.get("last_marks_complete", True))
            self._current_day = date.fromisoformat(data["current_day"]) if data.get("current_day") else None
            self._processed_keys = set(data.get("processed", []))
            raw_position = data.get("open_position")
            self._position = PaperPosition.model_validate(raw_position) if raw_position else None
            self._trades = [PaperTrade.model_validate(item) for item in data.get("closed_trades", [])]
            self._events = [PaperSessionEvent.model_validate(item) for item in data.get("events", [])]
            self._equity_curve = [EquityPoint.model_validate(item) for item in data.get("equity_curve", [])]
        except (KeyError, TypeError, ValueError) as exc:
            raise ValueError(f"Paper state file is corrupt or incomplete: {exc}") from exc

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
