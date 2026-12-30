from __future__ import annotations

from datetime import datetime
from decimal import Decimal

import pytest
from pydantic import ValidationError

from app.audit_monitor import MemoryAuditLog
from app.backtest.demo import make_demo_snapshots
from app.backtest.engine import BacktestEngine
from app.backtest.suite import BacktestSuite, stress_result
from app.config import Settings
from app.execution_engine import ExecutionEngine, SandboxBrokerAdapter
from app.schemas import AuditEvent, ExecutionMode, OrderLeg
from app.strategies import create_strategy


def test_audit_and_leg_contracts_reject_naive_time_and_fractional_quantity(intent):
    with pytest.raises(ValidationError):
        AuditEvent(
            event_id="e", event_type="test", timestamp=datetime(2026, 1, 15),
            payload={},
        )
    values = intent.legs[0].model_dump()
    values["quantity"] = Decimal("0.5")
    with pytest.raises(ValidationError):
        OrderLeg.model_validate(values)


def test_mode_override_cannot_bypass_shadow_config(intent, context):
    broker = SandboxBrokerAdapter()
    engine = ExecutionEngine(
        Settings(execution_mode=ExecutionMode.SHADOW_PAPER),
        broker=broker,
        audit_log=MemoryAuditLog(),
    )
    report = engine.execute(intent, context, mode=ExecutionMode.PAPER)
    assert report.status.value == "REJECTED"
    assert report.error == "MODE_NOT_ENABLED_IN_CONFIG"
    assert broker._orders == {}


def test_chronological_split_runs_disjoint_partitions():
    snapshots = make_demo_snapshots()
    suite = BacktestSuite(create_strategy("playbook3535"))
    result = suite.run_split(
        snapshots,
        train_end=snapshots[1].as_of,
        test_start=snapshots[2].as_of,
        initial_equity=Decimal("1000000"),
        risk_budget=Decimal("20000"),
    )
    assert result["train"].metadata["out_of_sample"] is False
    assert result["test"].metadata["out_of_sample"] is True
    assert result["train"].total_trades == 1
    assert result["test"].total_trades == 0


def test_crash_and_spike_stress_recalculate_without_mutating_base():
    snapshots = make_demo_snapshots()
    base = BacktestEngine(create_strategy("playbook3535")).run(
        snapshots, initial_equity=Decimal("1000000"), risk_budget=Decimal("20000")
    )
    original_final = base.final_equity
    crash = stress_result(base, scenario="crash", shock_pct=Decimal("0.01"))
    assert crash.final_equity == original_final - Decimal("20000")
    assert crash.metadata["stress_scenario"] == "CRASH"
    assert base.final_equity == original_final
    spike = stress_result(base, scenario="spike", shock_pct=Decimal("0.001"))
    assert spike.slippage > base.slippage
    assert spike.final_equity == original_final - Decimal("2000")
