from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest

from app.audit_monitor import (
    AuditIntegrityError,
    JsonlAuditLog,
    MemoryAuditLog,
    SQLiteAuditLog,
    calculate_slippage,
)
from app.audit_monitor.base import ZERO_HASH, prepare_event
from app.config import Settings
from app.execution_engine import (
    ExecutionEngine,
    SandboxBrokerAdapter,
)
from app.schemas import (
    ExecutionMode,
    ExecutionStatus,
    Fill,
    LiveValidation,
)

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


def test_audit_log_surface_has_no_unused_alert_exports():
    """Fix: AlertDispatcher/WebhookAlertSink were dead code with an SSRF surface
    (webhook URLs came from config without validation) and are removed."""
    import app.audit_monitor as audit_monitor

    assert "AlertDispatcher" not in dir(audit_monitor)
    assert "WebhookAlertSink" not in dir(audit_monitor)


def test_audit_append_cost_is_constant_per_event(monkeypatch, tmp_path):
    """Fix: JSONL re-verified the whole chain (SQLite re-loaded AND re-verified
    every row) on each append -> O(n^2) over a session.  Appends must do O(1)
    work: prepare_event + one hash check, independent of chain length."""
    import app.audit_monitor.base as audit_base

    calls = {"count": 0}
    original_digest = audit_base.event_digest

    def counting_digest(event):
        calls["count"] += 1
        return original_digest(event)

    def run_append_benchmark(make_log, patch_module):
        import app.audit_monitor.jsonl as jsonl_module
        import app.audit_monitor.sqlite as sqlite_module

        target = {"jsonl": jsonl_module, "sqlite": sqlite_module}[patch_module]
        monkeypatch.setattr(target, "event_digest", counting_digest)
        log = make_log()
        for n in range(200):
            log.append("bench.event", {"n": n}, timestamp=NOW + timedelta(seconds=n))
        calls["count"] = 0
        for n in range(200, 210):
            log.append("bench.event", {"n": n}, timestamp=NOW + timedelta(seconds=n))
        delta = calls["count"]
        calls["count"] = 0
        log.verify()  # explicit full-chain verify remains available
        assert log.verify()
        assert delta <= 2 * 10 + 5, (
            "append must not re-hash the existing chain "
            f"(10 appends caused {delta} digest computations)"
        )
        assert len(log.list_events()) == 210

    def make_jsonl():
        return JsonlAuditLog(tmp_path / "bench.jsonl", fsync=False)

    def make_sqlite():
        return SQLiteAuditLog(str(tmp_path / "bench.sqlite3"))

    run_append_benchmark(make_jsonl, "jsonl")
    run_append_benchmark(make_sqlite, "sqlite")


def test_sqlite_audit_append_detects_tampered_tip():
    """The O(1) append must still refuse events that do not link to the chain tip."""
    log = SQLiteAuditLog(":memory:")
    log.append("test.first", {"n": 1}, timestamp=NOW)
    forged = prepare_event(
        event_type="test.forged",
        payload={"n": 2},
        previous_hash=ZERO_HASH,  # does not match the real tip
        timestamp=NOW + timedelta(seconds=1),
    )
    with pytest.raises(AuditIntegrityError):
        log.append_event(forged)
    log.close()


def test_jsonl_audit_append_detects_tampered_tip(tmp_path):
    log = JsonlAuditLog(tmp_path / "tamper.jsonl", fsync=False)
    log.append("test.first", {"n": 1}, timestamp=NOW)
    forged = prepare_event(
        event_type="test.forged",
        payload={"n": 2},
        previous_hash=ZERO_HASH,
        timestamp=NOW + timedelta(seconds=1),
    )
    with pytest.raises(AuditIntegrityError):
        log.append_event(forged)
