from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest

from app.audit_monitor import (
    AlertDispatcher,
    AuditIntegrityError,
    JsonlAuditLog,
    MemoryAuditLog,
    SQLiteAuditLog,
    calculate_slippage,
)
from app.config import Settings
from app.execution_engine import (
    ExecutionEngine,
    ProfitTargetPlanner,
    SandboxBrokerAdapter,
)
from app.schemas import (
    ExecutionMode,
    ExecutionStatus,
    Fill,
    LiveValidation,
    OrderAction,
)
from app.strategies import Playbook3535Strategy

NOW = datetime(2026, 1, 15, 12, 0, tzinfo=UTC)


def _engine(mode=ExecutionMode.SHADOW_PAPER, **kwargs):
    settings = Settings(execution_mode=mode, **kwargs)
    broker = SandboxBrokerAdapter()
    audit = MemoryAuditLog()
    engine = ExecutionEngine(settings, broker=broker, audit_log=audit)
    return engine, broker, audit


def test_default_mode_is_shadow_and_never_calls_broker(intent, context):
    engine, broker, audit = _engine()
    report = engine.execute(intent, context)
    assert report.status == ExecutionStatus.SHADOW
    assert broker._orders == {}
    assert report.metadata["broker_called"] is False
    assert audit.verify()


def test_paper_execution_is_idempotent(intent, context):
    engine, broker, _ = _engine(ExecutionMode.PAPER)
    first = engine.execute(intent, context)
    second = engine.execute(intent, context)
    assert first.status == ExecutionStatus.FILLED
    assert first.broker_order_id == second.broker_order_id
    assert len(broker._orders) == 1
    assert len(first.fills) == 1


def test_risk_block_prevents_broker_call(intent, context):
    context.quotes = []
    engine, broker, _ = _engine(ExecutionMode.PAPER)
    report = engine.execute(intent, context)
    assert report.status == ExecutionStatus.REJECTED
    assert "RISK_BLOCKED" in report.error
    assert broker._orders == {}


def test_live_mode_requires_explicit_approval_and_validation(intent, context):
    engine, _, _ = _engine(ExecutionMode.TINY_LIVE)
    report = engine.execute(intent, context)
    assert report.status == ExecutionStatus.REJECTED
    assert "LIVE" in report.error


class _NonPaperBroker(SandboxBrokerAdapter):
    paper_mode = False


def test_live_gate_accepts_only_deterministic_matching_validation(intent, context):
    settings = Settings(
        execution_mode=ExecutionMode.TINY_LIVE,
        live_approved=True,
        live_approval_reference="approval-1",
        live_max_notional=Decimal("100000"),
    )
    broker = _NonPaperBroker()
    engine = ExecutionEngine(settings, broker=broker, audit_log=MemoryAuditLog())
    validation = LiveValidation(passed=True, reference="approval-1", validated_at=NOW)
    report = engine.execute(intent, context, live_validation=validation)
    assert report.status == ExecutionStatus.FILLED
    validation.validator = "llm-agent"
    report = engine.execute(intent, context, live_validation=validation)
    assert report.status == ExecutionStatus.REJECTED
    assert "DETERMINISTIC" in report.error


def test_audit_failure_blocks_paper_submission(intent, context):
    class BrokenAudit:
        def append(self, *args, **kwargs):
            raise RuntimeError("disk full")

    broker = SandboxBrokerAdapter()
    engine = ExecutionEngine(
        Settings(execution_mode=ExecutionMode.PAPER), broker=broker, audit_log=BrokenAudit()
    )
    report = engine.execute(intent, context)
    assert report.status == ExecutionStatus.REJECTED
    assert "AUDIT_UNAVAILABLE" in report.error
    assert broker._orders == {}


def test_gtc_exit_uses_reference_prices_and_65_percent_target(research_context):
    intent = Playbook3535Strategy().build_decision(research_context).intent
    exit_intent = ProfitTargetPlanner().build_exit_intent(
        intent, {intent.legs[0].option_symbol: Decimal("1.00")}, as_of=NOW
    )
    # Entry credit 180; 65% realized means a 63 exit cost (35% remains).
    assert exit_intent.legs[0].action == OrderAction.BUY
    assert exit_intent.legs[0].limit_price == Decimal("0.63")
    assert exit_intent.expected_premium == Decimal("-63")
    assert exit_intent.max_loss == Decimal("63")
    assert exit_intent.time_in_force.value == "GTC"


def test_jsonl_audit_hash_chain_survives_reload(tmp_path):
    path = tmp_path / "events.jsonl"
    log = JsonlAuditLog(path, fsync=False)
    log.append("test.first", {"value": 1}, timestamp=NOW, event_id="one")
    log.append("test.second", {"value": 2}, timestamp=NOW + timedelta(seconds=1), event_id="two")
    assert log.verify()
    reloaded = JsonlAuditLog(path, fsync=False)
    assert len(reloaded.list_events()) == 2
    assert reloaded.verify()
    lines = path.read_text(encoding="utf-8").splitlines()
    payload = json.loads(lines[0])
    payload["payload"]["value"] = 999
    lines[0] = json.dumps(payload)
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    with pytest.raises(AuditIntegrityError):
        JsonlAuditLog(path, fsync=False)


def test_sqlite_audit_roundtrip(tmp_path):
    path = str(tmp_path / "events.sqlite3")
    log = SQLiteAuditLog(path)
    log.append("test.event", {"value": Decimal("1.25")}, timestamp=NOW)
    assert log.verify()
    log.close()
    reloaded = SQLiteAuditLog(path)
    assert len(reloaded.list_events()) == 1
    assert reloaded.verify()
    reloaded.close()


def test_slippage_expected_vs_actual_for_short_put(intent):
    leg = intent.legs[0]
    fill = Fill(
        fill_id="fill-1", option_symbol=leg.option_symbol, action=leg.action,
        quantity=leg.quantity, price=Decimal("1.70"), timestamp=NOW,
        expected_price=Decimal("1.80"),
    )
    result = calculate_slippage(intent, [fill])
    assert result.expected_slippage == 0
    assert result.actual_slippage == Decimal("10")
    assert result.adverse_slippage == Decimal("10")


def test_alert_dispatcher_contains_sink_failures():
    class BrokenSink:
        def send(self, event):
            raise RuntimeError("no network")

    log = MemoryAuditLog()
    event = log.append("test", {})
    errors = AlertDispatcher([BrokenSink()]).dispatch(event)
    assert len(errors) == 1
