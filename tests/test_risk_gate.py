from __future__ import annotations

from datetime import timedelta
from decimal import Decimal

import pytest

from app.risk_gate import RiskConfig, RiskGate
from app.schemas import (
    AgentLoopState,
    AgentLoopType,
    DataQuality,
    EarningsEvent,
    OrderType,
    Position,
)


def codes(decision):
    return {reason.code for reason in decision.reasons}


def test_complete_context_is_allowed(intent, context):
    decision = RiskGate().evaluate(intent, context)
    assert decision.allowed, decision.reasons
    assert decision.decision.value == "ALLOW"


def test_missing_account_fails_closed(intent, context):
    context.account = None
    decision = RiskGate().evaluate(intent, context)
    assert not decision.allowed
    assert "MISSING_ACCOUNT" in codes(decision)


def test_missing_regime_fails_closed(intent, context):
    context.regime = None
    decision = RiskGate().evaluate(intent, context)
    assert not decision.allowed
    assert "MISSING_REGIME" in codes(decision)


def test_missing_quote_fails_closed(intent, context):
    context.quotes = []
    decision = RiskGate().evaluate(intent, context)
    assert not decision.allowed
    assert "MISSING_QUOTE" in codes(decision)


def test_incomplete_context_fails_closed(intent, context):
    context.data_quality = DataQuality.INCOMPLETE
    decision = RiskGate().evaluate(intent, context)
    assert not decision.allowed
    assert "INCOMPLETE_DATA" in codes(decision)


def test_missing_regime_metrics_and_symbol_mismatch_fail_closed(intent, context):
    context.regime.iv_20d_hv_ratio = None
    decision = RiskGate().evaluate(intent, context)
    assert "INCOMPLETE_DATA" in codes(decision)
    context.regime.iv_20d_hv_ratio = Decimal("1.20")
    context.regime.symbol = "XYZ"
    decision = RiskGate().evaluate(intent, context)
    assert "REGIME_SYMBOL_MISMATCH" in codes(decision)


def test_stale_regime_fails_closed(intent, context):
    context.regime.as_of = context.regime.as_of - timedelta(hours=2)
    decision = RiskGate().evaluate(intent, context)
    assert not decision.allowed
    assert "STALE_REGIME" in codes(decision)


def test_earnings_before_expiration_are_blocked(intent, context):
    context.earnings_events = [
        EarningsEvent(symbol="ABC", earnings_date=intent.legs[0].expiration - timedelta(days=3))
    ]
    decision = RiskGate().evaluate(intent, context)
    assert not decision.allowed
    assert "EARNINGS_BLOCK" in codes(decision)


def test_earnings_outside_window_do_not_block(intent, context):
    context.earnings_events = [
        EarningsEvent(symbol="ABC", earnings_date=intent.legs[0].expiration - timedelta(days=30))
    ]
    assert RiskGate().evaluate(intent, context).allowed


def test_drawdown_kill_switch(intent, context):
    context.account.equity = Decimal("80000")
    context.account.peak_equity = Decimal("100000")
    decision = RiskGate().evaluate(intent, context)
    assert not decision.allowed
    assert decision.kill_switch_active
    assert "MAX_DRAWDOWN" in codes(decision)


def test_daily_loss_limit_and_lockout(intent, context):
    context.account.daily_pnl = Decimal("-4000")
    decision = RiskGate().evaluate(intent, context)
    assert not decision.allowed
    assert "DAILY_LOSS_LIMIT" in codes(decision)
    context.account.daily_pnl = Decimal("0")
    context.account.daily_loss_lockout = True
    decision = RiskGate().evaluate(intent, context)
    assert decision.kill_switch_active
    assert "DAILY_LOSS_LOCKOUT" in codes(decision)


@pytest.mark.parametrize(
    "loop_type", [AgentLoopType.REVENGE_ROLL, AgentLoopType.MARTINGALE, AgentLoopType.DOUBLING]
)
def test_prohibited_agent_loops_are_refused(intent, context, loop_type):
    context.agent_loop = AgentLoopState(active=True, loop_type=loop_type, iteration=1)
    decision = RiskGate().evaluate(intent, context)
    assert not decision.allowed
    assert "AGENT_LOOP_BLOCKED" in codes(decision)


def test_unclassified_active_loop_fails_closed(intent, context):
    context.agent_loop = AgentLoopState(active=True, loop_type=AgentLoopType.NONE)
    assert "AGENT_LOOP_UNCLASSIFIED" in codes(RiskGate().evaluate(intent, context))


def test_metadata_loop_is_refused_even_without_context_loop(intent, context):
    intent.metadata["loop_type"] = "MARTINGALE"
    assert "AGENT_LOOP_BLOCKED" in codes(RiskGate().evaluate(intent, context))


def test_spread_and_liquidity_filters(intent, context):
    context.quotes[0].ask = Decimal("3.00")
    decision = RiskGate().evaluate(intent, context)
    assert "SPREAD_LIMIT" in codes(decision)
    context.quotes[0].ask = Decimal("2.00")
    context.quotes[0].volume = 0
    decision = RiskGate().evaluate(intent, context)
    assert "LIQUIDITY_LIMIT" in codes(decision)


def test_invalid_quote_fails_closed(intent, context):
    context.quotes[0].ask = Decimal("1.00")
    context.quotes[0].bid = Decimal("2.00")
    assert "INVALID_QUOTE" in codes(RiskGate().evaluate(intent, context))


def test_trade_risk_cap(intent, context):
    intent.max_loss = Decimal("6000")
    intent.capital_at_risk = Decimal("1000")
    decision = RiskGate().evaluate(intent, context)
    assert "TRADE_RISK_LIMIT" in codes(decision)


def test_working_capital_cap(intent, context):
    context.positions = [Position(symbol="OLD", quantity=1, capital_at_risk=Decimal("49500"))]
    decision = RiskGate().evaluate(intent, context)
    assert "WORKING_CAPITAL_LIMIT" in codes(decision)


def test_cash_buffer_is_enforced(intent, context):
    context.account.cash = Decimal("10500")
    decision = RiskGate().evaluate(intent, context)
    assert "CASH_BUFFER_LIMIT" in codes(decision)


def test_account_mismatch_market_order_and_expiry_are_blocked(intent, context):
    intent = intent.model_copy(
        update={
            "account_id": "other",
            "order_type": OrderType.MARKET,
            "expires_at": context.as_of,
        }
    )
    decision = RiskGate().evaluate(intent, context)
    assert {"ACCOUNT_MISMATCH", "MARKET_ORDER_NOT_ALLOWED", "INTENT_EXPIRED"} <= codes(decision)


def test_gate_does_not_mutate_context(intent, context):
    before = context.model_dump(mode="json")
    RiskGate().evaluate(intent, context)
    assert context.model_dump(mode="json") == before


def test_custom_strict_config_is_respected(intent, context):
    gate = RiskGate(RiskConfig(max_spread_pct=Decimal("0.01")))
    assert "SPREAD_LIMIT" in codes(gate.evaluate(intent, context))


def test_stale_quote_fails_closed(intent, context):
    context.quotes[0].as_of -= timedelta(seconds=1200)
    decision = RiskGate().evaluate(intent, context)
    assert not decision.allowed
    assert "STALE_QUOTE" in codes(decision)


def test_data_older_than_decision_time_fails_closed(intent, context):
    """Internally consistent history must not pass as fresh when decided later."""
    old = intent.created_at - timedelta(days=365)
    context.as_of = old
    context.account.as_of = old
    context.regime.as_of = old
    context.quotes[0].as_of = old
    intent.created_at = old
    intent.expires_at = old + timedelta(days=1)

    decision = RiskGate().evaluate(intent, context)
    assert decision.allowed, decision.reasons

    intent.evaluated_at = old + timedelta(days=365)
    decision = RiskGate().evaluate(intent, context)
    assert not decision.allowed
    assert {"STALE_REGIME", "STALE_ACCOUNT", "STALE_QUOTE"} <= codes(decision)
    assert "INTENT_EXPIRED" in codes(decision)


def test_expiry_is_checked_against_evaluated_at(intent, context):
    intent.expires_at = intent.created_at + timedelta(seconds=30)
    intent.evaluated_at = intent.created_at + timedelta(seconds=60)
    decision = RiskGate().evaluate(intent, context)
    assert not decision.allowed
    assert "INTENT_EXPIRED" in codes(decision)
