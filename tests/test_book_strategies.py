"""Tests for the book-faithful strategies (docs/BOOK_STRATEGY_RULEBOOK.md)."""
from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal

from app.schemas import (
    AccountState,
    MarketRegime,
    OptionQuote,
    OptionRight,
    StrategyContext,
)
from app.strategies import create_strategy
from app.strategies.book_rules import (
    amp_position_delta,
    iv_rv_filter_passes,
    kaching_max_loss_per_contract,
    profit_target_price,
    roll_triggered,
)

NOW = datetime(2026, 1, 15, 12, 0, tzinfo=UTC)


def _quote(symbol, strike, right, delta, dte, bid="1.80", ask="1.98"):
    return OptionQuote(
        option_symbol=symbol,
        underlying_symbol="ABC",
        expiration=NOW.date() + timedelta(days=dte),
        strike=Decimal(str(strike)),
        right=right,
        bid=Decimal(bid),
        ask=Decimal(ask),
        delta=Decimal(str(delta)),
        iv=Decimal("0.30"),
        volume=100,
        open_interest=200,
        underlying_price=Decimal("100"),
        as_of=NOW,
    )


def _context(quotes, *, iv_ratio="1.20", red_day=False, equity="1000000"):
    account = AccountState(
        account_id="sandbox",
        equity=Decimal(equity),
        cash=Decimal(equity),
        working_capital=Decimal(equity),
        day_start_equity=Decimal(equity),
        peak_equity=Decimal(equity),
        as_of=NOW,
    )
    regime = MarketRegime(
        symbol="ABC",
        as_of=NOW,
        iv_20d_hv_ratio=Decimal(iv_ratio),
        tail_risk_score=Decimal("0.20"),
        red_day=red_day,
    )
    return StrategyContext(
        account=account,
        regime=regime,
        quotes=quotes,
        as_of=NOW,
        risk_budget=Decimal("20000"),
        base_quantity=Decimal("1"),
    )


def test_book_rule_helpers_match_book_examples():
    # Strasse Ch. 19: 35% target on $6.47 last trade -> $4.21 (book rounds).
    assert profit_target_price(Decimal("6.47"), Decimal("0.35")) == Decimal("4.2055")
    # Lawrence Ch. 7: ($74 - $70 - $1.28) * 100 = $272.
    assert (
        kaching_max_loss_per_contract(Decimal("74"), Decimal("70"), Decimal("1.28"))
        == Decimal("272")
    )
    # Domm Ch. 7.1: +30 -2x18 +2x3 = 0.
    assert (
        amp_position_delta(Decimal("0.30"), Decimal("0.18"), Decimal("0.03"))
        == Decimal("0")
    )
    assert iv_rv_filter_passes(Decimal("1.0")) is True
    assert iv_rv_filter_passes(Decimal("0.99")) is False
    assert iv_rv_filter_passes(None) is False
    assert roll_triggered(dte=2, in_the_money=True, profit_target_hit=False) is True
    assert roll_triggered(dte=2, in_the_money=True, profit_target_hit=True) is False


def test_weekly14_builds_hold_to_expiry_put():
    quotes = [_quote("ABC_P100", 100, OptionRight.PUT, "-0.35", 14)]
    decision = create_strategy("weekly14").build_decision(_context(quotes))
    assert decision.intent is not None, decision.reason
    assert decision.intent.profit_target_pct is None
    assert decision.intent.legs[0].right == OptionRight.PUT


def test_weekly14_blocked_when_iv_below_rv():
    quotes = [_quote("ABC_P100", 100, OptionRight.PUT, "-0.35", 14)]
    decision = create_strategy("weekly14").build_decision(_context(quotes, iv_ratio="0.80"))
    assert decision.intent is None
    assert decision.reason == "IV_BELOW_20D_HV"


def test_setforget100_takes_20_percent():
    quotes = [_quote("ABC_P100", 100, OptionRight.PUT, "-0.30", 100)]
    decision = create_strategy("setforget100").build_decision(_context(quotes))
    assert decision.intent is not None, decision.reason
    assert decision.intent.profit_target_pct == Decimal("0.20")


def test_smallaccount_takes_50_percent():
    quotes = [_quote("ABC_P100", 100, OptionRight.PUT, "-0.30", 30)]
    decision = create_strategy("smallaccount").build_decision(_context(quotes))
    assert decision.intent is not None, decision.reason
    assert decision.intent.profit_target_pct == Decimal("0.50")


def test_monthlyetf_caps_at_one_contract():
    quotes = [_quote("ABC_P100", 100, OptionRight.PUT, "-0.30", 30)]
    decision = create_strategy("monthlyetf").build_decision(_context(quotes))
    assert decision.intent is not None, decision.reason
    assert decision.intent.legs[0].quantity == Decimal("1")


def test_coveredcall_requires_shares_and_basis_above_strike():
    quotes = [_quote("ABC_C105", 105, OptionRight.CALL, "0.20", 45)]
    ctx = _context(quotes)
    assert create_strategy("coveredcall").build_decision(ctx).reason == "MISSING_SHARES_OR_BASIS"
    ctx.metadata = {"shares": 100, "cost_basis": 110}
    decision = create_strategy("coveredcall").build_decision(ctx)
    assert decision.reason == "STRIKE_BELOW_COST_BASIS"
    ctx.metadata = {"shares": 100, "cost_basis": 100}
    decision = create_strategy("coveredcall").build_decision(ctx)
    assert decision.intent is not None, decision.reason


def test_wheelput_call_leg_never_below_basis():
    quotes = [_quote("ABC_C105", 105, OptionRight.CALL, "0.30", 30)]
    ctx = _context(quotes)
    ctx.metadata = {"wheel_mode": "CALL", "cost_basis": 110}
    decision = create_strategy("wheelput").build_decision(ctx)
    assert decision.reason == "STRIKE_BELOW_COST_BASIS"
    ctx.metadata = {"wheel_mode": "CALL", "cost_basis": 100}
    decision = create_strategy("wheelput").build_decision(ctx)
    assert decision.intent is not None, decision.reason


def test_kaching_builds_two_legs_with_defined_max_loss():
    quotes = [
        _quote("ABC_P70", 70, OptionRight.PUT, "-0.25", 120, bid="4.20", ask="4.30"),
        _quote("ABC_P74", 74, OptionRight.PUT, "-0.50", 8, bid="1.28", ask="1.38"),
    ]
    decision = create_strategy("kaching").build_decision(_context(quotes))
    assert decision.intent is not None, decision.reason
    assert len(decision.intent.legs) == 2
    # ($74 - $70 - $1.28) * 100 = $272 per contract.
    assert decision.intent.max_loss % Decimal("272") == 0
    assert decision.intent.profit_target_pct == Decimal("0.80")


def test_kachingspread_is_net_debit_with_stop_metadata():
    quotes = [
        _quote("ABC_C100", 100, OptionRight.CALL, "0.50", 30, bid="3.90", ask="3.97"),
        _quote("ABC_C105", 105, OptionRight.CALL, "0.30", 30, bid="1.87", ask="1.95"),
    ]
    decision = create_strategy("kachingspread").build_decision(_context(quotes))
    assert decision.intent is not None, decision.reason
    assert decision.intent.expected_premium < 0
    assert decision.intent.metadata["stop_pct"] == "0.35"


def test_amp122book_builds_book_tranche():
    quotes = [
        _quote("ABC_P100", 100, OptionRight.PUT, "-0.30", 150),
        _quote("ABC_P95", 95, OptionRight.PUT, "-0.18", 150),
        _quote("ABC_P85", 85, OptionRight.PUT, "-0.03", 150),
    ]
    decision = create_strategy("amp122book").build_decision(_context(quotes))
    assert decision.intent is not None, decision.reason
    assert len(decision.intent.legs) == 3
    assert decision.intent.metadata["single_ticket"] is True


def test_royal_bullput_is_net_credit():
    quotes = [
        _quote("ABC_P100", 100, OptionRight.PUT, "-0.35", 90, bid="2.75", ask="2.85"),
        _quote("ABC_P95", 95, OptionRight.PUT, "-0.20", 90, bid="1.00", ask="1.10"),
    ]
    decision = create_strategy("royalbullput").build_decision(_context(quotes))
    assert decision.intent is not None, decision.reason
    assert decision.intent.expected_premium > 0
    # Credit = 2.75 (bid) - 1.10 (ask) = 1.65; max loss = (5 - 1.65) * 100.
    assert decision.intent.max_loss == Decimal("335")


def test_factory_rejects_unknown_strategy():
    try:
        create_strategy("nope")
    except ValueError:
        return
    raise AssertionError("expected ValueError")


def test_earnings_block_skips_trade():
    from app.schemas import EarningsEvent

    quotes = [_quote("ABC_P100", 100, OptionRight.PUT, "-0.35", 14)]
    ctx = _context(quotes)
    ctx.earnings_events = [
        EarningsEvent(symbol="ABC", earnings_date=NOW.date() + timedelta(days=5))
    ]
    decision = create_strategy("weekly14").build_decision(ctx)
    assert decision.reason == "EARNINGS_SKIP"


def test_royal_debit_spreads_are_net_debit_with_correct_direction():
    """Regression: debit spreads must buy the near leg and sell the far leg.

    Buying the far leg inverted bull_call/bear_put into net credits, so the
    strategies were rejected almost every time (found by the 2-year backtest).
    """
    calls = [
        _quote("ABC_C100", 100, OptionRight.CALL, "0.35", 90, bid="2.75", ask="2.85"),
        _quote("ABC_C105", 105, OptionRight.CALL, "0.20", 90, bid="1.00", ask="1.10"),
    ]
    bull_call = create_strategy("royalbullcall").build_decision(_context(calls))
    assert bull_call.intent is not None, bull_call.reason
    assert bull_call.intent.expected_premium < 0  # debit
    by_action = {leg.action: leg for leg in bull_call.intent.legs}
    from app.schemas import OrderAction

    assert by_action[OrderAction.BUY].strike == Decimal("100")  # near, higher delta
    assert by_action[OrderAction.SELL].strike == Decimal("105")  # far
    assert bull_call.intent.max_loss > 0

    puts = [
        _quote("ABC_P100", 100, OptionRight.PUT, "-0.35", 90, bid="2.75", ask="2.85"),
        _quote("ABC_P95", 95, OptionRight.PUT, "-0.20", 90, bid="1.00", ask="1.10"),
    ]
    bear_put = create_strategy("royalbearput").build_decision(_context(puts))
    assert bear_put.intent is not None, bear_put.reason
    assert bear_put.intent.expected_premium < 0  # debit
    by_action = {leg.action: leg for leg in bear_put.intent.legs}
    assert by_action[OrderAction.BUY].strike == Decimal("100")  # near, higher delta
    assert by_action[OrderAction.SELL].strike == Decimal("95")  # far
