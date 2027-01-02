"""Tests for the opt-in hold-until-exit engine policy and the 2-year benchmark.

``exit_policy="next_quote"`` (default) must keep the original alpha behaviour
byte-for-byte; ``exit_policy="hold_until_exit"`` honours the strategy intent's
profit target, the defined max loss, expiration and a holding cap.
"""
from __future__ import annotations

from decimal import Decimal

import pytest

from app.backtest.benchmark import (
    EXIT_KWARGS,
    fridays,
    generate_snapshots,
    run_benchmark,
    save_snapshots,
    write_reports,
)
from app.backtest.demo import make_demo_snapshots
from app.backtest.engine import BacktestEngine
from app.backtest.loader import load_snapshots
from app.strategies import create_strategy
from app.strategies.factory import STRATEGY_NAMES


@pytest.mark.parametrize(
    ("kwargs", "match"),
    [
        ({"exit_policy": "nope"}, "exit_policy"),
        ({"stop_loss_pct": Decimal("0")}, "stop_loss_pct"),
        ({"close_at_expiry_dte": -1}, "close_at_expiry_dte"),
        ({"max_holding_bars": 0}, "max_holding_bars"),
    ],
)
def test_invalid_exit_parameters_are_rejected(kwargs, match):
    with pytest.raises(ValueError, match=match):
        BacktestEngine(create_strategy("playbook3535"), **kwargs)


def test_default_policy_keeps_one_snapshot_behaviour():
    """Legacy default: close at the next snapshot, reason NEXT_QUOTE."""
    result = BacktestEngine(create_strategy("playbook3535")).run(
        make_demo_snapshots(), initial_equity=Decimal("1000000"), risk_budget=Decimal("20000")
    )
    assert result.total_trades == 2
    assert {trade.exit_reason for trade in result.trades} == {"NEXT_QUOTE"}


def test_hold_policy_keeps_the_campaign_open_past_one_snapshot():
    """With hold_until_exit and no trigger, the campaign survives snapshots."""
    snapshots = make_demo_snapshots()
    holding = BacktestEngine(
        create_strategy("playbook3535"),
        exit_policy="hold_until_exit",
        max_holding_bars=2,
        close_at_expiry_dte=0,
    ).run(
        snapshots,
        initial_equity=Decimal("1000000"),
        risk_budget=Decimal("20000"),
    )
    legacy = BacktestEngine(create_strategy("playbook3535")).run(
        snapshots, initial_equity=Decimal("1000000"), risk_budget=Decimal("20000")
    )
    # Demo data has only a handful of snapshots and a 35 DTE target, so the
    # holding variant cannot cycle as often as the one-week variant.
    assert holding.total_trades <= legacy.total_trades
    assert all(trade.exit_reason != "NEXT_QUOTE" for trade in holding.trades)


def test_benchmark_unknown_market_requires_explicit_price():
    with pytest.raises(ValueError, match="Unknown market"):
        generate_snapshots("NOPE")
    assert generate_snapshots("NOPE", start_price=100.0)


def test_snapshots_are_deterministic_and_complete():
    first = generate_snapshots("SPY", seed=7)
    second = generate_snapshots("SPY", seed=7)
    assert len(first) == len(second) == 104
    assert [s.quotes[0].ask for s in first] == [s.quotes[0].ask for s in second]
    assert all(s.data_quality.value == "COMPLETE" for s in first)
    assert all(s.regime.as_of == s.as_of for s in first)
    assert len({s.as_of for s in first}) == len(first)
    # Weekly Fridays across two full years.
    assert len(fridays()) == 104
    # A different seed must produce a different path.
    assert first[-1].quotes[0].underlying_price != generate_snapshots("SPY", seed=8)[-1].quotes[0].underlying_price


def test_snapshot_roundtrip_feeds_the_loader(tmp_path):
    snapshots = generate_snapshots("IWM", seed=3)
    path = save_snapshots(snapshots, tmp_path / "IWM.json")
    loaded = load_snapshots(path)
    assert len(loaded) == len(snapshots)
    assert loaded[0].as_of == snapshots[0].as_of
    assert len(loaded[0].quotes) == len(snapshots[0].quotes)


def test_benchmark_reports_cover_all_variants(tmp_path):
    report = run_benchmark(
        markets={"SPY": 500.0},
        strategies=("weekly14", "royalbearput"),
        seed=11,
    )
    assert len(report["results"]) == 2
    entry = report["results"][0]
    for variant in ("baseline", "next_quote", "no_costs", "train", "test",
                    "stress_crash", "stress_spike"):
        assert variant in entry
    assert entry["baseline"]["total_trades"] > 0
    assert "exit_reasons" in entry
    paths = write_reports(report, tmp_path)
    assert paths["markdown"].exists() and paths["json"].exists()
    assert paths["trades_csv"].exists()
    assert "hold_until_exit" in paths["markdown"].read_text(encoding="utf-8")
    assert paths["equity_svgs"]


def test_benchmark_exit_policy_is_book_derived():
    assert EXIT_KWARGS["exit_policy"] == "hold_until_exit"
    assert set(STRATEGY_NAMES) >= {"weekly14", "setforget100", "royalbullput"}
