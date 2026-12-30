"""PaperSession fee/slippage/margin model, checked against hand calculations.

Hand calculation basis (examples/my_snapshots.json, playbook3535):
  entry: SELL 1 put, limit (bid) 1.80 -> gross credit 1.80 x 100 = 180.00
  exit : BUY 1 put at ask 0.44       -> gross debit   0.44 x 100 =  44.00
  without costs: realized = 180.00 - 44.00 = 136.00
"""

from __future__ import annotations

from decimal import Decimal
from pathlib import Path

import pytest

from app.backtest.demo import make_demo_snapshots
from app.backtest.loader import load_snapshots
from app.paper_session import PaperSession
from app.risk_gate.kill_switch import KillSwitch
from app.strategies import create_strategy

EXAMPLE = Path(__file__).resolve().parents[1] / "examples" / "my_snapshots.json"


def _run(**costs):
    session = PaperSession(create_strategy("playbook3535"), **costs)
    report = session.run(load_snapshots(EXAMPLE))
    return session, report


def test_zero_costs_keep_legacy_behaviour_and_truthful_flags():
    _, report = _run()
    trade = report.trades[0]
    assert trade.realized_pnl == Decimal("136.00")
    assert report.metadata["fees_modeled"] is False
    assert report.metadata["slippage_modeled"] is False
    assert report.metadata["total_fees_modeled"] == "0"
    assert report.metadata["total_slippage_modeled"] == "0.00"


def test_fee_per_leg_hand_calculation():
    # 1 leg on entry + 1 leg on exit = 2 fees of 1.00.
    _, report = _run(fee_per_leg=Decimal("1"))
    trade = report.trades[0]
    assert trade.entry_fees == Decimal("1")
    assert trade.exit_fees == Decimal("1")
    assert trade.entry_cash_flow == Decimal("179.00")  # 180.00 - 1.00
    assert trade.exit_cash_flow == Decimal("-45.00")  # -44.00 - 1.00
    assert trade.realized_pnl == Decimal("134.00")  # 136.00 - 2.00
    assert report.realized_pnl == Decimal("134.00")
    assert report.metadata["fees_modeled"] is True
    assert report.metadata["slippage_modeled"] is False
    assert report.metadata["total_fees_modeled"] == "2"


def test_slippage_bps_hand_calculation():
    # 100 bps adverse: entry SELL 1.80 -> 1.782 (x100 = 178.20);
    # exit BUY 0.44 -> 0.4444 (x100 = 44.44). Realized = 178.20 - 44.44 = 133.76.
    # Slippage cost = (180.00 - 178.20) + (44.44 - 44.00) = 1.80 + 0.44 = 2.24.
    _, report = _run(slippage_bps=Decimal("100"))
    trade = report.trades[0]
    assert trade.entry_cash_flow == Decimal("178.2000")
    assert trade.exit_cash_flow == Decimal("-44.4400")
    assert trade.realized_pnl == Decimal("133.7600")
    assert trade.slippage_cost == Decimal("2.2400")
    assert report.realized_pnl == Decimal("133.7600")
    assert report.metadata["slippage_modeled"] is True
    assert report.metadata["fees_modeled"] is False
    assert report.metadata["total_slippage_modeled"] == "2.2400"


def test_fees_and_slippage_combined_hand_calculation():
    # One fee per leg on each side: entry = 178.20 - 1.00 = 177.20;
    # exit = -44.44 - 1.00 = -45.44; realized = 177.20 - 45.44 = 131.76.
    _, report = _run(fee_per_leg=Decimal("1"), slippage_bps=Decimal("100"))
    trade = report.trades[0]
    assert trade.entry_cash_flow == Decimal("177.2000")
    assert trade.exit_cash_flow == Decimal("-45.4400")
    assert trade.realized_pnl == Decimal("131.7600")
    assert report.equity == Decimal("1000000") + report.realized_pnl + report.unrealized_pnl


def test_negative_costs_are_rejected():
    with pytest.raises(ValueError, match="cannot be negative"):
        PaperSession(create_strategy("playbook3535"), fee_per_leg=Decimal("-1"))
    with pytest.raises(ValueError, match="cannot be negative"):
        PaperSession(create_strategy("playbook3535"), slippage_bps=Decimal("-5"))


def test_margin_used_is_sum_of_open_position_max_loss_with_alpha_limitation():
    session = PaperSession(create_strategy("playbook3535"))
    report = session.run(make_demo_snapshots())
    assert session.open_position is not None
    max_loss = session.open_position.intent.max_loss
    assert report.margin_used == max_loss
    assert report.metadata["margin_basis"] == "ALPHA_MAX_LOSS_APPROXIMATION"
    assert "not" in report.metadata["margin_alpha_limitation"].lower()


def test_margin_used_is_zero_without_open_position():
    session = PaperSession(create_strategy("playbook3535"))
    report = session.run([])
    assert session.open_position is None
    assert report.open_positions == []
    assert report.margin_used == Decimal("0")


def test_kill_switch_blocks_exit_as_well_as_entry():
    kill_switch = KillSwitch()
    session = PaperSession(create_strategy("playbook3535"), kill_switch=kill_switch)
    snapshots = load_snapshots(EXAMPLE)

    entered = session.step(snapshots[0])
    assert entered.execution_status == "FILLED"
    assert session.open_position is not None

    kill_switch.activate("incident during open position", actor="test")
    for snapshot in snapshots[1:]:
        session.step(snapshot)
    # The profit target would have closed the trade at 0.44, but the kill switch
    # blocks every order (including exits) through the risk gate.
    assert session.trades == []
    assert session.open_position is not None
    assert any(
        event.action == "exit" and event.execution_status == "REJECTED"
        for event in session.events
    ) or any("KILL_SWITCH_ACTIVE" in event.risk_codes for event in session.events)
