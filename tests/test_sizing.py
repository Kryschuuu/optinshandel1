from __future__ import annotations

from decimal import Decimal

from app.risk_gate.sizing import fractional_kelly_sizer


def test_fractional_kelly_is_clamped_by_trade_budget():
    result = fractional_kelly_sizer(
        win_rate="0.60",
        avg_win="100",
        avg_loss="50",
        equity="100000",
        max_risk_per_trade="1000",
        fractional="0.25",
    )
    # Full Kelly = .6 - .4/2 = .4; quarter Kelly = .1; equity risk = 10000,
    # explicit budget caps it at 1000, and avg loss is 50 per contract.
    assert result.kelly_fraction == Decimal("0.4")
    assert result.fractional_kelly_fraction == Decimal("0.1")
    assert result.units == Decimal("20")
    assert result.risk_amount == Decimal("1000")


def test_negative_expectancy_produces_zero_size():
    result = fractional_kelly_sizer(
        win_rate="0.40", avg_win="50", avg_loss="100", equity="100000", max_risk_per_trade="1000"
    )
    assert result.units == 0
    assert result.risk_amount == 0


def test_invalid_statistics_fail_closed():
    result = fractional_kelly_sizer(
        win_rate="not-a-number", avg_win="100", avg_loss="50", equity="100000", max_risk_per_trade="1000"
    )
    assert result.units == 0
    assert result.reason == "INVALID_INPUT_ZERO_SIZE"


def test_kelly_cap_and_fraction_are_enforced():
    result = fractional_kelly_sizer(
        win_rate="0.90",
        avg_win="100",
        avg_loss="1",
        equity="100000",
        max_risk_per_trade="100000",
        fractional="0.25",
        kelly_cap="0.10",
    )
    assert result.kelly_fraction == Decimal("0.10")
    assert result.fractional_kelly_fraction == Decimal("0.025")
