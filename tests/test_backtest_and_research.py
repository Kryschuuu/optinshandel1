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
