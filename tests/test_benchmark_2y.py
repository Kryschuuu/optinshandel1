"""Tests for the opt-in hold-until-exit engine policy and the 2-year benchmark.

``exit_policy="next_quote"`` (default) must keep the original alpha behaviour
byte-for-byte; ``exit_policy="hold_until_exit"`` honours the strategy intent's
profit target, the defined max loss, expiration and a holding cap.
"""
from __future__ import annotations

from datetime import UTC, date, datetime
from decimal import Decimal

import pytest

from app.backtest.benchmark import (
    EXIT_KWARGS,
    _summary_markdown,
    fridays,
    generate_snapshots,
    run_benchmark,
    save_snapshots,
    write_reports,
)
from app.backtest.demo import make_demo_snapshots
from app.backtest.engine import BacktestEngine
from app.backtest.loader import load_snapshots
from app.backtest.suite import BacktestSuite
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
        generate_snapshots("NOPE", frequency="weekly")
    assert generate_snapshots("NOPE", start_price=100.0, frequency="weekly")


def test_snapshots_are_deterministic_and_complete():
    first = generate_snapshots("SPY", seed=7, frequency="weekly")
    second = generate_snapshots("SPY", seed=7, frequency="weekly")
    assert len(first) == len(second) == 104
    # Daily is the default and covers every weekday of the two years.
    assert len(generate_snapshots("SPY", seed=7)) == 520
    assert [s.quotes[0].ask for s in first] == [s.quotes[0].ask for s in second]
    assert all(s.data_quality.value == "COMPLETE" for s in first)
    assert all(s.regime.as_of == s.as_of for s in first)
    assert len({s.as_of for s in first}) == len(first)
    # Weekly Fridays across two full years.
    assert len(fridays()) == 104
    # A different seed must produce a different path.
    assert (
        first[-1].quotes[0].underlying_price
        != generate_snapshots("SPY", seed=8, frequency="weekly")[-1].quotes[0].underlying_price
    )


def test_snapshot_roundtrip_feeds_the_loader(tmp_path):
    snapshots = generate_snapshots("IWM", seed=3, frequency="weekly")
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


# ---------------------------------------------------------------------------
# Statistics (src/app/backtest/stats.py)
# ---------------------------------------------------------------------------

from app.backtest.stats import (  # noqa: E402
    annualized_sharpe,
    bootstrap_mean_ci,
    deflated_sharpe_ratio,
    expected_max_sharpe,
    kurtosis,
    percentile,
    probability_of_backtest_overfitting,
    sharpe_ratio,
    skewness,
    summarize_distribution,
)


def test_normal_quantiles_are_accurate():
    from app.backtest import stats

    assert stats._norm_ppf(0.975) == pytest.approx(1.959964, abs=1e-5)
    assert stats._norm_ppf(0.025) == pytest.approx(-1.959964, abs=1e-5)
    assert stats._norm_ppf(0.5) == pytest.approx(0.0, abs=1e-9)
    with pytest.raises(ValueError):
        stats._norm_ppf(1.5)


def test_percentile_and_distribution_summary():
    assert percentile([1, 2, 3, 4], 0.5) == pytest.approx(2.5)
    assert percentile([1, 2, 3, 4], 0.0) == 1
    assert percentile([5], 0.9) == 5
    summary = summarize_distribution([-10, 0, 10, 20])
    assert summary["runs"] == 4
    assert summary["median"] == pytest.approx(5.0)
    assert summary["share_positive_count"] == 2
    assert summary["share_positive"] == pytest.approx(0.5)
    assert summarize_distribution([]) == {"runs": 0}


def test_sharpe_handles_flat_and_noisy_curves():
    assert sharpe_ratio([0.01] * 10, 252) == 0.0  # no dispersion
    assert sharpe_ratio([0.01], 252) == 0.0  # too short
    noisy = [100.0, 101.0, 99.5, 102.0, 98.0, 103.0]
    assert annualized_sharpe(noisy, 252) != 0.0


def test_bootstrap_ci_is_deterministic_and_brackets_the_mean():
    values = list(range(1, 21))
    low, high = bootstrap_mean_ci(values, seed=7)
    assert (low, high) == bootstrap_mean_ci(values, seed=7)
    assert low < 10.5 < high
    with pytest.raises(ValueError):
        bootstrap_mean_ci([])


def test_skew_and_kurtosis_of_a_normal_sample():
    import random

    rng = random.Random(0)
    sample = [rng.gauss(0.0, 1.0) for _ in range(20000)]
    assert abs(skewness(sample)) < 0.1
    assert kurtosis(sample) == pytest.approx(3.0, abs=0.15)


def test_expected_max_sharpe_grows_with_trials():
    assert expected_max_sharpe(0.01, 1) == 0.0
    few = expected_max_sharpe(0.01, 5)
    many = expected_max_sharpe(0.01, 500)
    assert 0 < few < many


def test_deflated_sharpe_punishes_multiple_testing():
    import random

    rng = random.Random(3)
    returns = [rng.gauss(0.002, 0.01) for _ in range(400)]
    strong = deflated_sharpe_ratio(0.20, [0.01, 0.02, 0.03], returns)
    weak = deflated_sharpe_ratio(0.03, [0.02, 0.04, 0.01, 0.06, 0.05, 0.03, 0.02], returns)
    assert strong["deflated_sharpe"] > 0.95
    assert weak["deflated_sharpe"] < strong["deflated_sharpe"]
    assert strong["trials"] == 3


def test_pbo_is_zero_for_a_dominant_strategy_and_neutral_for_noise():
    # Strategy 0 beats strategy 1 in every block -> the in-sample winner also
    # wins out of sample, so no overfitting signal.
    dominant = [[0.01, -0.01] for _ in range(48)]
    assert probability_of_backtest_overfitting(dominant, n_splits=8)["pbo"] == 0.0

    # Alternating blocks: whoever wins in-sample loses out of sample.
    alternating = [
        [0.02 if (index // 6) % 2 == 0 else -0.02, -0.02 if (index // 6) % 2 == 0 else 0.02]
        for index in range(48)
    ]
    assert probability_of_backtest_overfitting(alternating, n_splits=8)["pbo"] > 0.9


def test_pbo_validates_its_inputs():
    with pytest.raises(ValueError):
        probability_of_backtest_overfitting([[0.01]])
    with pytest.raises(ValueError):
        probability_of_backtest_overfitting([[0.01, 0.02]], n_splits=8)
    with pytest.raises(ValueError):
        probability_of_backtest_overfitting([[0.01, 0.02]] * 20, n_splits=7)


# ---------------------------------------------------------------------------
# Daily data and robustness layers
# ---------------------------------------------------------------------------


def test_daily_and_weekly_snapshots_share_market_characteristics():
    daily = generate_snapshots("SPY", seed=5, frequency="daily")
    weekly = generate_snapshots("SPY", seed=5, frequency="weekly")
    assert len(daily) > len(weekly) * 4  # ~520 weekdays vs 104 Fridays
    assert all(snapshot.as_of.weekday() < 5 for snapshot in daily)
    assert all(snapshot.as_of.weekday() == 4 for snapshot in weekly)
    # Annualised characteristics must match, otherwise the frequencies would
    # not be comparable.
    def annualized_vol(snapshots):
        closes = [float(snapshot.quotes[0].underlying_price) for snapshot in snapshots]
        returns = [closes[i] / closes[i - 1] - 1 for i in range(1, len(closes))]
        sample = returns[: 252 if len(snapshots) > 200 else len(returns)]
        mean = sum(sample) / len(sample)
        var = sum((r - mean) ** 2 for r in sample) / (len(sample) - 1)
        return (var * (252 if len(snapshots) > 200 else 52)) ** 0.5

    assert 0.07 < annualized_vol(daily) < 0.30
    assert 0.07 < annualized_vol(weekly) < 0.30


def test_expirations_are_friday_anchored_and_persist_across_days():
    from app.backtest.benchmark import expirations_for

    friday = date(2025, 1, 3)
    for day in friday, date(2025, 1, 6), date(2025, 1, 8):
        expiries = expirations_for(day)
        assert all(expiry.weekday() == 4 for expiry in expiries)
        assert expiries == sorted(expiries)
        assert len(expiries) >= 5
    # A contract entered on Friday must still exist on the following Monday.
    monday = date(2025, 1, 6)
    assert set(expirations_for(friday)) & set(expirations_for(monday))


def test_walk_forward_windows_are_consecutive_and_cover_the_period():
    from app.backtest.benchmark import walk_forward_windows

    snapshots = generate_snapshots("IWM", seed=2, frequency="weekly")
    windows = walk_forward_windows(snapshots, train_months=6, test_months=3)
    assert len(windows) >= 3
    for (start, stop), (next_start, _) in zip(windows, windows[1:], strict=False):
        assert start < stop
        assert next_start == stop  # no gaps, no overlap
    assert windows[0][0] > snapshots[0].as_of.date()


def test_benchmark_includes_robustness_layers(tmp_path):
    report = run_benchmark(
        markets={"SPY": 500.0},
        strategies=("weekly14", "setforget100"),
        seeds=2,
        frequency="weekly",
        walk_forward=True,
        include_random_baseline=True,
    )
    # Guard passed and is reported.
    assert report["guard"]["errors"] == []
    # Benchmarks exist for the market, including a random-entry baseline.
    assert report["benchmarks"]["SPY"]["random_entry"]["total_trades"] >= 0
    assert len(report["benchmarks"]["SPY"]["worlds"]) == 2
    # Monte Carlo: one entry per strategy with one run per world.
    for name in ("weekly14", "setforget100"):
        entry = report["monte_carlo"][name]
        assert entry["runs"] == 2
        assert 0.0 <= entry["net_pnl"]["share_positive"] <= 1.0
        assert entry["net_pnl"]["p05"] <= entry["net_pnl"]["p95"]
    # Walk-forward produced windows with per-window numbers.
    windows = report["walk_forward"]["SPY"]["weekly14"]["windows"]
    assert windows and all("net_pnl" in row for row in windows)
    # Statistics are attached and the deflated Sharpe knows all trials.
    stats = report["results"][0]["stats"]
    assert stats["trades"] == report["results"][0]["baseline"]["total_trades"]
    assert stats["deflated_sharpe"] is None or 0.0 <= stats["deflated_sharpe"] <= 1.0
    # PBO is computed over the period-aligned strategy matrix.
    assert "overall" in report["pbo"]
    paths = write_reports(report, tmp_path)
    text = paths["markdown"].read_text(encoding="utf-8")
    assert "Monte-Carlo" in text and "Walk-Forward" in text and "Deflated Sharpe" in text


def test_run_split_can_report_a_partial_dataset():
    """Short data sets report the partition they cover instead of aborting."""
    snapshots = generate_snapshots("SPY", seed=7, frequency="daily")[:30]
    suite = BacktestSuite(create_strategy("weekly14"))
    split = suite.run_split(
        snapshots,
        train_end=datetime(2025, 12, 31, tzinfo=UTC),
        test_start=datetime(2026, 1, 1, tzinfo=UTC),
        allow_empty=True,
        initial_equity=Decimal("10000000"),
        risk_budget=Decimal("200000"),
    )
    assert split["split"]["complete"] is False
    assert split["split"]["test_snapshots"] == 0
    assert split["train"].total_trades > 0
    with pytest.raises(ValueError):
        suite.run_split(
            snapshots,
            train_end=datetime(2025, 12, 31, tzinfo=UTC),
            test_start=datetime(2026, 1, 1, tzinfo=UTC),
        )


def _quick_report(**kwargs) -> dict:
    defaults = dict(
        markets={"SPY": 42},
        strategies=("weekly14", "setforget100"),
        seeds=1,
        frequency="weekly",
        walk_forward=False,
        include_random_baseline=False,
    )
    defaults.update(kwargs)
    return run_benchmark(**defaults)


def test_report_starts_with_an_abstract():
    report = _quick_report()
    markdown = _summary_markdown(report)
    assert "## Kurzfassung" in markdown
    # The abstract must come before every detail section.
    assert markdown.index("## Kurzfassung") < markdown.index("## Überblick")
    abstract = markdown.split("## Kurzfassung", 1)[1].split("## Überblick", 1)[0]
    assert "Strategien" in abstract
    assert "Trades" in abstract
    assert "synthetische" in abstract
    assert "zwei unabhängige" not in abstract  # 1 world is singular


def test_abstract_handles_zero_trades():
    report = _quick_report(initial_equity=Decimal("1000"))
    abstract = _summary_markdown(report).split("## Kurzfassung", 1)[1].split("## Überblick", 1)[0]
    assert "kein einziger Trade" in abstract
    assert "Skip- und Block-Gründe" in abstract or "Prüfung" in abstract


def test_archived_run_keeps_its_identity_in_the_report(tmp_path):
    from app.backtest import archive

    report = _quick_report()
    run_id = archive.run_identity(report, label="unit test")
    directory = archive.create_run_dir(tmp_path, run_id)
    report["run"] = {"id": directory.name, "label": "unit test", "dir": str(directory)}
    paths = write_reports(report, directory)
    archive.write_index(tmp_path)

    markdown = paths["markdown"].read_text(encoding="utf-8")
    assert f"**Lauf:** `{directory.name}`" in markdown
    assert "**Bezeichnung:** unit test" in markdown
    assert (tmp_path / "index.md").is_file()
    assert directory.parent.name == "runs"


def test_missing_data_dir_reports_a_clean_error_instead_of_a_traceback(tmp_path):
    """Regression: --data-dir ohne importierte Daten bricht mit einer Zeile ab."""
    import os
    import subprocess
    import sys
    from pathlib import Path

    root = Path(__file__).resolve().parents[1]
    env = {**os.environ, "PYTHONPATH": str(root / "src")}
    process = subprocess.run(
        [
            sys.executable, "scripts/backtest_2y.py",
            "--data-dir", str(tmp_path / "leer"),
            "--markets", "SPY", "--strategies", "putspread",
            "--seeds", "1", "--no-walk-forward", "--no-random-baseline", "--no-pdf",
        ],
        capture_output=True, text=True, env=env, cwd=root, timeout=180,
    )
    assert process.returncode == 1
    assert "Snapshot file not found" in process.stderr
    assert "fetch_alpaca_history" in process.stderr
    assert "Traceback" not in process.stderr


def test_backtest_2y_rejects_invalid_decimal_arguments(tmp_path):
    import os
    import subprocess
    import sys
    from pathlib import Path

    root = Path(__file__).resolve().parents[1]
    env = {**os.environ, "PYTHONPATH": str(root / "src")}
    for flag, value in (
        ("--initial-equity", "not-a-number"),
        ("--initial-equity", "-5"),
        ("--risk-budget", "0.0.0"),
        ("--slippage-bps", "abc"),
    ):
        process = subprocess.run(
            [
                sys.executable, "scripts/backtest_2y.py", flag, value,
                "--markets", "SPY", "--strategies", "putspread", "--no-pdf",
            ],
            capture_output=True, text=True, env=env, cwd=root, timeout=120,
        )
        assert process.returncode == 1, (flag, value)
        assert "Fehler" in process.stderr
        assert "Traceback" not in process.stderr
