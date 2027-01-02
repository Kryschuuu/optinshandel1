from __future__ import annotations

from decimal import Decimal
from pathlib import Path

import pytest

from app.backtest.demo import make_demo_snapshots
from app.backtest.engine import BacktestEngine
from app.backtest.loader import load_snapshots
from app.backtest.shadow import ShadowRunner
from app.research_agent import AntiOverfittingGuard, FunctionResearchTool, ResearchAgent
from app.strategies import create_strategy


def test_backtest_outputs_cost_aware_metrics():
    result = BacktestEngine(
        create_strategy("playbook3535"), slippage_bps=Decimal("1"), fee_per_leg=Decimal("0.65")
    ).run(
        make_demo_snapshots(), initial_equity=Decimal("1000000"), risk_budget=Decimal("20000")
    )
    assert result.total_trades == 2
    assert result.net_expectancy == result.net_pnl / 2
    assert result.slippage > 0
    assert result.fees > 0
    assert result.max_drawdown_pct >= 0
    assert result.recovery_time_bars >= 0
    assert result.tail_loss >= 0
    assert result.metadata["cost_model"]


def test_shadow_never_produces_filled_execution_reports():
    report = ShadowRunner(create_strategy("playbook3535")).run(
        make_demo_snapshots(), initial_equity=Decimal("1000000"), risk_budget=Decimal("20000")
    )
    assert report.snapshots == 3
    assert any(record.execution_report.status.value == "SHADOW" for record in report.records if record.execution_report)
    assert all(
        record.execution_report.status.value != "FILLED"
        for record in report.records if record.execution_report
    )
    assert report.metadata["broker_called"] is False


def test_missing_exit_quotes_are_flagged_not_hidden():
    snapshots = make_demo_snapshots()[:2]
    snapshots[1] = snapshots[1].model_copy(deep=True)
    snapshots[1].quotes = []
    result = BacktestEngine(create_strategy("playbook3535")).run(
        snapshots, initial_equity=Decimal("1000000"), risk_budget=Decimal("20000")
    )
    assert result.total_trades == 1
    assert result.trades[0].missing_exit_quotes is True
    assert result.metadata["missing_exit_quotes"] == 1


def test_snapshot_loader_roundtrip(tmp_path):
    path = tmp_path / "snapshots.json"
    path.write_text('{"snapshots": []}', encoding="utf-8")
    assert load_snapshots(path) == []


def test_snapshot_loader_missing_file_is_actionable(tmp_path):
    missing = tmp_path / "does_not_exist.json"
    with pytest.raises(FileNotFoundError, match="Snapshot file not found"):
        load_snapshots(missing)


def test_snapshot_loader_invalid_json_is_actionable(tmp_path):
    path = tmp_path / "broken.json"
    path.write_text("{not json", encoding="utf-8")
    with pytest.raises(ValueError, match="not valid JSON"):
        load_snapshots(path)


def test_snapshot_loader_invalid_payload_is_actionable(tmp_path):
    path = tmp_path / "invalid.json"
    path.write_text('[{"symbol": 1}]', encoding="utf-8")
    with pytest.raises(ValueError, match="failed validation"):
        load_snapshots(path)


def test_bundled_example_snapshots_span_documented_split():
    path = Path(__file__).resolve().parents[1] / "examples" / "my_snapshots.json"
    snapshots = load_snapshots(path)
    assert len(snapshots) == 8
    assert snapshots[0].as_of < snapshots[-1].as_of
    # The README OOS split (train-end 2026-06-30, test-start 2026-07-01) must
    # leave snapshots on both sides so the documented command can succeed.
    assert any(item.as_of.date().isoformat() <= "2026-06-30" for item in snapshots)
    assert any(item.as_of.date().isoformat() >= "2026-07-01" for item in snapshots)


def test_anti_overfitting_guard_requires_chronology_stress_and_oos():
    guard = AntiOverfittingGuard()
    valid = {
        "train_start": "2025-01-01", "train_end": "2025-06-01",
        "test_start": "2025-06-02", "test_end": "2025-12-01",
        "out_of_sample": True, "parameter_grid": {"delta": [0.3, 0.35]},
        "stress_tests": ["crash", "spike"],
    }
    assert guard.validate_backtest_spec(valid) == []
    invalid = dict(valid, out_of_sample=False, stress_tests=["crash"])
    assert "OUT_OF_SAMPLE_REQUIRED" in guard.validate_backtest_spec(invalid)
    with pytest.raises(ValueError):
        guard.ensure_valid(invalid)


def test_research_agent_orchestrates_tools_without_order_router():
    agent = ResearchAgent()
    agent.register_tool(FunctionResearchTool("backtest", lambda payload: {"trades": 2}))
    spec = {
        "train_start": "2025-01-01", "train_end": "2025-06-01",
        "test_start": "2025-06-02", "test_end": "2025-12-01",
        "out_of_sample": True, "parameter_grid": {}, "stress_tests": ["crash", "spike"],
    }
    result = agent.orchestrate_backtest(spec)
    assert result["result"] == {"trades": 2}
    assert result["order_router_called"] is False


def test_backtest_advances_campaign_step_for_stage_limited_strategies():
    """Fix: the engine never passed campaign_step, so AMP 1-2-2's documented
    stage limit (CAMPAIGN_STAGE_LIMIT) could never fire in a backtest."""
    from app.strategies import Amp122CampaignStrategy

    strategy = Amp122CampaignStrategy(max_campaign_stages=1)
    result = BacktestEngine(strategy, apply_risk_gate=True).run(
        make_demo_snapshots(), initial_equity=Decimal("1000000"), risk_budget=Decimal("20000")
    )
    # Entry on day 0 opens stage 0; the next entry would be stage 1 >= limit 1.
    assert result.total_trades == 1
    assert any(
        entry["reason"] == "CAMPAIGN_STAGE_LIMIT" for entry in result.metadata["skipped"]
    ), result.metadata["skipped"]


def test_backtest_daily_pnl_resets_per_calendar_day():
    """Fix: daily_pnl was reset at every event, so the risk gate's daily-loss
    limit could never trigger.  It must measure equity against the calendar
    day's starting equity."""
    from datetime import timedelta

    from app.risk_gate import RiskGate
    from app.schemas import AccountState

    snapshots = make_demo_snapshots()
    # A second snapshot on the FIRST day with worse exit prices: the same-day
    # close is a loss, and the follow-up entry decision on that day must see a
    # negative daily_pnl (the previous code reset it to 0 at every event).
    worse = [
        quote.model_copy(
            update={"bid": quote.bid + Decimal("0.10"), "ask": quote.ask + Decimal("0.10")}
        )
        for quote in snapshots[0].quotes
    ]
    same_day = snapshots[0].model_copy(
        update={"as_of": snapshots[0].as_of + timedelta(hours=1), "quotes": worse}
    )
    snapshots = [snapshots[0], same_day, snapshots[1], snapshots[2]]

    recorded: list[AccountState] = []

    class RecordingGate(RiskGate):
        def evaluate(self, intent, context):  # noqa: D102
            recorded.append(context.account)
            return super().evaluate(intent, context)

    BacktestEngine(create_strategy("playbook3535"), risk_gate=RecordingGate()).run(
        snapshots, initial_equity=Decimal("1000000"), risk_budget=Decimal("20000")
    )
    assert recorded, "the risk gate must see at least one entry decision"
    assert recorded[0].daily_pnl == 0
    first_day = [a for a in recorded if a.day_start_equity == Decimal("1000000")]
    assert len(first_day) >= 2, "there must be more than one decision on the first day"
    assert any(a.daily_pnl < 0 for a in first_day), [
        str(a.daily_pnl) for a in first_day
    ]
    # The next calendar day starts a fresh daily P&L at zero.
    next_day = [a for a in recorded if a.day_start_equity != Decimal("1000000")]
    assert next_day and next_day[0].daily_pnl == 0


def test_shared_black_scholes_kernel_matches_the_reference_formulas():
    """One kernel serves benchmark, IV inversion and enrichment (no drift)."""
    import math

    from app.black_scholes import norm_cdf, price_and_delta
    from app.schemas import OptionRight

    spot, strike, years, iv, rate = 590.0, 580.0, 0.25, 0.28, 0.04
    d1 = (math.log(spot / strike) + (rate + 0.5 * iv * iv) * years) / (iv * math.sqrt(years))
    d2 = d1 - iv * math.sqrt(years)
    discount = math.exp(-rate * years)
    expected_call = spot * norm_cdf(d1) - strike * discount * norm_cdf(d2)
    expected_put = strike * discount * norm_cdf(-d2) - spot * norm_cdf(-d1)
    call_price, call_delta = price_and_delta(spot, strike, years, iv, rate, OptionRight.CALL)
    put_price, put_delta = price_and_delta(spot, strike, years, iv, rate, OptionRight.PUT)
    assert call_price == pytest.approx(expected_call, abs=1e-12)
    assert put_price == pytest.approx(expected_put, abs=1e-12)
    assert call_delta == pytest.approx(norm_cdf(d1), abs=1e-12)
    assert put_delta == pytest.approx(norm_cdf(d1) - 1.0, abs=1e-12)
    # Degenerate inputs return intrinsic values instead of raising.
    intrinsic, delta = price_and_delta(spot, strike, 0.0, iv, rate, OptionRight.PUT)
    assert intrinsic == pytest.approx(max(strike - spot, 0.0))
    assert delta == 0.0  # spot (590) is above the strike (580): no intrinsic put delta


def test_enrich_delta_and_alpaca_price_use_the_shared_kernel():
    from app.black_scholes import price_and_delta
    from app.data_layer.alpaca_history import _black_scholes_price
    from app.data_layer.enrich import black_scholes_delta
    from app.schemas import OptionRight

    args = (590.0, 580.0, 0.25, 0.28, 0.04, OptionRight.CALL)
    price, delta = price_and_delta(*args)
    assert _black_scholes_price(*args) == pytest.approx(price, abs=1e-12)
    assert black_scholes_delta(spot=590.0, strike=580.0, years=0.25, iv=0.28, rate=0.04,
                               right=OptionRight.CALL) == pytest.approx(delta, abs=1e-12)
