"""GTC exit uses the in-place reprice path when the broker supports it.

A scripted paper broker keeps the profit-target exit *working* (not filled), so
the session must reprice it through ExecutionEngine.reprice (RiskGate + audit)
on later snapshots instead of submitting a new close intent.
"""

from __future__ import annotations

from datetime import timedelta
from decimal import Decimal
from pathlib import Path

from app.audit_monitor import MemoryAuditLog
from app.backtest.loader import load_snapshots
from app.execution_engine import SandboxBrokerAdapter
from app.execution_engine.schemas import BrokerOrderResult
from app.paper_session import PaperSession
from app.schemas import ExecutionStatus, MarketSnapshot, OrderAction
from app.strategies import create_strategy

EXAMPLE = Path(__file__).resolve().parents[1] / "examples" / "my_snapshots.json"


class WorkingPaperBroker(SandboxBrokerAdapter):
    """Paper broker whose BUY-to-close exits rest as working GTC orders."""

    source = "fake_working_paper"
    supports_reprice = True

    def __init__(self) -> None:
        super().__init__()
        self.submits: list[str] = []
        self.reprices: list[tuple[str, Decimal]] = []

    def submit_order(self, intent, idempotency_key, timeout_seconds=5.0):
        if all(leg.action == OrderAction.BUY for leg in intent.legs):
            self.submits.append(intent.intent_id)
            return BrokerOrderResult(order_id="working-exit-1", status=ExecutionStatus.SUBMITTED)
        return super().submit_order(intent, idempotency_key, timeout_seconds)

    def get_order(self, order_id):
        return BrokerOrderResult(order_id=order_id, status=ExecutionStatus.SUBMITTED)

    def reprice_order(self, order_id, intent):
        self.reprices.append((order_id, intent.legs[0].limit_price))
        return BrokerOrderResult(order_id=order_id, status=ExecutionStatus.SUBMITTED)


def _shift(snapshot: MarketSnapshot, days: int, ask: str | None = None) -> MarketSnapshot:
    delta = timedelta(days=days)
    quotes = []
    for quote in snapshot.quotes:
        update = {"as_of": quote.as_of + delta}
        if ask is not None and quote.option_symbol == "ABC_20260821_P100":
            update.update({"ask": Decimal(ask), "bid": min(quote.bid, Decimal(ask))})
        quotes.append(quote.model_copy(update=update))
    regime = snapshot.regime.model_copy(update={"as_of": snapshot.regime.as_of + delta})
    return snapshot.model_copy(
        update={"as_of": snapshot.as_of + delta, "regime": regime, "quotes": quotes}
    )


def test_working_gtc_exit_is_repriced_not_resubmitted():
    broker = WorkingPaperBroker()
    audit = MemoryAuditLog()
    session = PaperSession(create_strategy("playbook3535"), broker=broker, audit_log=audit)
    snapshots = load_snapshots(EXAMPLE)
    for snapshot in snapshots:
        session.step(snapshot)

    # The profit-target exit was submitted as a working order at the last snapshot.
    assert session.open_position is not None
    assert session.open_position.exit_broker_order_id == "working-exit-1"
    assert len(broker.submits) == 1

    last = snapshots[-1]
    # Later snapshot: ask improved to 0.42 -> close cost changed -> reprice needed.
    session.step(_shift(last, 1, ask="0.42"))
    assert broker.reprices == [("working-exit-1", Decimal("0.42"))]
    assert len(broker.submits) == 1, "no second close intent may be submitted"
    audited = [event.event_type for event in audit.list_events()]
    assert "execution.reprice_authorized" in audited


def test_kill_switch_blocks_reprice_of_working_exit():
    from app.risk_gate.kill_switch import KillSwitch

    broker = WorkingPaperBroker()
    kill_switch = KillSwitch()
    session = PaperSession(
        create_strategy("playbook3535"), broker=broker, audit_log=MemoryAuditLog(),
        kill_switch=kill_switch,
    )
    snapshots = load_snapshots(EXAMPLE)
    for snapshot in snapshots:
        session.step(snapshot)
    kill_switch.activate("test", actor="test")
    session.step(_shift(snapshots[-1], 1, ask="0.42"))
    assert broker.reprices == [], "kill switch must block repricing through the risk gate"


class PartialFillBroker(WorkingPaperBroker):
    """Working GTC exit that fills only part of the contracts."""

    exit_status = ExecutionStatus.PARTIALLY_FILLED
    exit_fills: list = []

    def get_order(self, order_id):
        if self.exit_fills:
            return BrokerOrderResult(
                order_id=order_id, status=self.exit_status, fills=list(self.exit_fills)
            )
        return BrokerOrderResult(order_id=order_id, status=ExecutionStatus.SUBMITTED)


def _half_fill():
    from datetime import UTC, datetime

    from app.schemas import Fill

    return Fill(
        fill_id="partial-1",
        option_symbol="ABC_20260821_P100",
        action=OrderAction.BUY,
        quantity=Decimal("0.5"),
        price=Decimal("0.44"),
        timestamp=datetime(2026, 8, 21, 12, 0, tzinfo=UTC),
    )


def test_partial_fill_keeps_position_and_never_submits_a_second_exit():
    broker = PartialFillBroker()
    broker.exit_fills = [_half_fill()]
    session = PaperSession(create_strategy("playbook3535"), broker=broker, audit_log=MemoryAuditLog())
    snapshots = load_snapshots(EXAMPLE)
    for snapshot in snapshots:
        session.step(snapshot)
    assert session.open_position is not None
    assert session.open_position.exit_broker_order_id == "working-exit-1"
    assert len(broker.submits) == 1

    event = session.step(_shift(snapshots[-1], 1))
    assert event.execution_status == ExecutionStatus.PARTIALLY_FILLED.value
    assert session.open_position is not None, "a partial fill must not close the position"
    assert len(session.trades) == 0
    assert len(broker.submits) == 1, "no duplicate exit intent may be submitted while working"

    # Complete fill later: the position closes exactly once.

    full = _half_fill().model_copy(update={"fill_id": "full-1", "quantity": Decimal("1")})
    broker.exit_status = ExecutionStatus.FILLED
    broker.exit_fills = [full]
    event = session.step(_shift(snapshots[-1], 2))
    assert event.action == "exit"
    assert len(session.trades) == 1
    assert session.trades[0].realized_pnl == Decimal("136.00")


def test_filled_status_with_incomplete_fills_is_not_booked_at_model_prices():
    from datetime import UTC, datetime

    from app.schemas import Fill

    class IncompleteFillBroker(SandboxBrokerAdapter):
        source = "fake_incomplete_paper"

        def submit_order(self, intent, idempotency_key, timeout_seconds=5.0):
            if all(leg.action == OrderAction.BUY for leg in intent.legs):
                return BrokerOrderResult(
                    order_id="exit-incomplete-1",
                    status=ExecutionStatus.FILLED,
                    fills=[
                        Fill(
                            fill_id="half-1",
                            option_symbol=intent.legs[0].option_symbol,
                            action=OrderAction.BUY,
                            quantity=Decimal("0.5"),
                            price=intent.legs[0].limit_price,
                            timestamp=datetime(2026, 8, 21, 12, 0, tzinfo=UTC),
                        )
                    ],
                )
            return super().submit_order(intent, idempotency_key, timeout_seconds)

    session = PaperSession(
        create_strategy("playbook3535"), broker=IncompleteFillBroker(), audit_log=MemoryAuditLog()
    )
    snapshots = load_snapshots(EXAMPLE)
    last = snapshots[-1]
    for snapshot in snapshots:
        session.step(snapshot)
    assert session.open_position is not None

    event = session.step(_shift(last, 1, ask="0.44"))
    assert event.execution_status == ExecutionStatus.PARTIALLY_FILLED.value
    assert session.open_position is not None, "incomplete fills must not close the position"
    assert len(session.trades) == 0
