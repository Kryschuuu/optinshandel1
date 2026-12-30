from __future__ import annotations

import asyncio
import json
from decimal import Decimal
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.api.main import create_app
from app.audit_monitor import MemoryAuditLog
from app.backtest.demo import make_demo_snapshots
from app.backtest.loader import load_snapshots
from app.cli import main
from app.config import Settings
from app.paper_session import PaperSession
from app.risk_gate.kill_switch import KillSwitch
from app.schemas import ExecutionMode
from app.strategies import create_strategy
from app.tui import PaperTuiApp

EXAMPLE = Path(__file__).resolve().parents[1] / "examples" / "my_snapshots.json"


def _example_snapshots():
    return load_snapshots(EXAMPLE)


def test_paper_session_profit_target_exit_on_example():
    session = PaperSession(create_strategy("playbook3535"))
    report = session.run(_example_snapshots())

    assert report.snapshots_processed == 8
    assert len(report.trades) == 1
    trade = report.trades[0]
    # Entry credit 1.80*100; profit target reached at ask 0.44 on 2026-07-30.
    assert trade.entry_cash_flow == Decimal("180.00")
    assert trade.exit_cash_flow == Decimal("-44.00")
    assert trade.realized_pnl == Decimal("136.00")
    assert report.realized_pnl == Decimal("136.00")
    assert report.metadata["fees_modeled"] is False
    assert report.metadata["broker_kind"] == "sandbox_in_memory"
    assert report.events[0].action == "entry"
    assert report.events[0].execution_status == "FILLED"
    exit_events = [event for event in report.events if event.action == "exit"]
    assert exit_events and exit_events[0].execution_status == "FILLED"


def test_paper_session_holds_open_position_until_target():
    session = PaperSession(create_strategy("playbook3535"))
    report = session.run(make_demo_snapshots())

    # Demo asks 1.30/0.70 never reach the 63.00 target cost (35% of 180).
    assert report.trades == []
    assert len(report.open_positions) == 1
    assert report.open_positions[0].unrealized_pnl == Decimal("110.00")
    assert report.equity == Decimal("1000110.00")


def test_paper_session_resume_from_state_does_not_duplicate():
    snapshots = _example_snapshots()
    first = PaperSession(create_strategy("playbook3535"))
    first.run(snapshots[:3])

    second = PaperSession(create_strategy("playbook3535"))
    second.restore_state(json.loads(json.dumps(first.state_dict())))
    report = second.run(snapshots[3:])

    assert report.snapshots_processed == 8
    assert len(report.trades) == 1
    assert report.realized_pnl == Decimal("136.00")

    # Re-running already processed snapshots is a guarded no-op for trading.
    again = second.run(snapshots)
    assert again.snapshots_processed == 8
    assert len(again.trades) == 1
    assert again.realized_pnl == Decimal("136.00")


def test_paper_session_state_strategy_mismatch_is_rejected():
    session = PaperSession(create_strategy("playbook3535"))
    session.run(make_demo_snapshots()[:1])
    other = PaperSession(create_strategy("amp122"))
    try:
        other.restore_state(session.state_dict())
    except ValueError as exc:
        assert "refusing to resume" in str(exc)
    else:
        raise AssertionError("strategy-mismatched state must be rejected")


def test_paper_session_risk_block_is_recorded():
    session = PaperSession(create_strategy("playbook3535"))
    event = session.step(make_demo_snapshots()[2])  # wide spread day

    assert event.action == "entry"
    assert event.execution_status == "REJECTED"
    assert "SPREAD_LIMIT" in event.risk_codes
    assert session.open_position is None
    assert session.realized_pnl == Decimal("0")


def test_paper_session_kill_switch_blocks_then_reset_allows():
    kill_switch = KillSwitch()
    session = PaperSession(create_strategy("playbook3535"), kill_switch=kill_switch)
    snapshots = make_demo_snapshots()

    kill_switch.activate("test incident", actor="test")
    blocked = session.step(snapshots[0])
    assert blocked.execution_status == "REJECTED"
    assert "KILL_SWITCH_ACTIVE" in blocked.risk_codes
    assert session.open_position is None

    kill_switch.reset(actor="test", confirmation="MANUAL_RESET")
    entered = session.step(snapshots[1])
    assert entered.execution_status == "FILLED"
    assert session.open_position is not None


def _client(tmp_path, **settings_kwargs):
    app = create_app(
        Settings(audit_path=str(tmp_path / "api.jsonl"), **settings_kwargs),
        audit_log=MemoryAuditLog(),
    )
    return TestClient(app)


def test_api_paper_endpoint_requires_configured_paper_mode(tmp_path, intent, context):
    payload = {"intent": intent.model_dump(mode="json"), "context": context.model_dump(mode="json")}
    response = _client(tmp_path).post("/api/v1/execution/paper", json=payload)
    assert response.status_code == 200
    body = response.json()
    assert body["mode"] == "PAPER"
    assert body["status"] == "REJECTED"
    assert body["error"] == "MODE_NOT_ENABLED_IN_CONFIG"


def test_api_paper_endpoint_executes_on_sandbox_when_configured(tmp_path, intent, context):
    payload = {"intent": intent.model_dump(mode="json"), "context": context.model_dump(mode="json")}
    client = _client(tmp_path, execution_mode=ExecutionMode.PAPER)
    response = client.post("/api/v1/execution/paper", json=payload)
    assert response.status_code == 200
    body = response.json()
    assert body["mode"] == "PAPER"
    assert body["status"] == "FILLED"
    assert len(body["fills"]) == 1
    assert "optinshandel_paper_reports_total 1" in client.get("/metrics").text


def test_cli_paper_runs_persists_and_resumes(tmp_path, capsys):
    state = tmp_path / "state" / "paper_state.json"
    audit = tmp_path / "audit" / "paper.sqlite3"
    output = tmp_path / "report.json"
    args = [
        "paper", "--data", str(EXAMPLE), "--strategy", "playbook3535",
        "--state", str(state), "--audit", str(audit), "--output", str(output),
    ]

    assert main(args) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["snapshots_processed"] == 8
    assert len(payload["trades"]) == 1
    assert payload["realized_pnl"] == "136.00"
    assert state.is_file()
    assert audit.is_file()
    assert json.loads(output.read_text(encoding="utf-8"))["strategy"] == "playbook3535"

    # Second run resumes from state: no snapshot is processed twice.
    assert main(args) == 0
    resumed = json.loads(capsys.readouterr().out)
    assert resumed["snapshots_processed"] == 8
    assert len(resumed["trades"]) == 1
    assert resumed["realized_pnl"] == "136.00"


def test_cli_paper_missing_data_fails_without_traceback(tmp_path, capsys):
    exit_code = main([
        "paper", "--data", str(tmp_path / "missing.json"),
        "--state", str(tmp_path / "state.json"), "--audit", str(tmp_path / "audit.db"),
    ])
    captured = capsys.readouterr()
    assert exit_code == 1
    assert captured.out == ""
    assert captured.err.startswith("error: Snapshot file not found:")
    assert "Traceback" not in captured.err


def test_tui_steps_and_controls_session():
    async def scenario():
        app = PaperTuiApp(create_strategy("playbook3535"), make_demo_snapshots())
        async with app.run_test() as pilot:
            await pilot.press("s")
            assert app.processed == 1
            assert app.session.open_position is not None

            await pilot.press("s")
            await pilot.press("s")
            assert app.processed == 3
            assert app.session.unrealized_pnl == Decimal("110.00")

            await pilot.press("k")
            assert app.session.risk_gate.kill_switch.active

            await pilot.press("r")
            assert app.processed == 3, "a single r press must not reset the session"
            await pilot.press("r")
            assert app.processed == 0
            assert app.session.open_position is None
            assert not app.session.risk_gate.kill_switch.active

    asyncio.run(scenario())


def test_paper_session_state_mandate_mismatch_is_rejected():
    session = PaperSession(create_strategy("playbook3535"))
    session.run(make_demo_snapshots()[:1])
    state = json.loads(json.dumps(session.state_dict()))

    for field, value in (
        ("initial_equity", "99999999"),
        ("risk_budget", "12345"),
        ("base_quantity", "7"),
    ):
        mutated = json.loads(json.dumps(state))
        mutated[field] = value
        with pytest.raises(ValueError, match=field):
            PaperSession(create_strategy("playbook3535")).restore_state(mutated)

    mutated = json.loads(json.dumps(state))
    mutated["account_id"] = "COMPLETELY-DIFFERENT"
    with pytest.raises(ValueError, match="account"):
        PaperSession(create_strategy("playbook3535")).restore_state(mutated)


@pytest.mark.parametrize("field", ["cash", "peak_equity", "last_marks"])
def test_paper_session_state_non_finite_decimal_is_rejected(field):
    session = PaperSession(create_strategy("playbook3535"))
    state = json.loads(json.dumps(session.state_dict()))
    if field == "last_marks":
        state[field] = {"ABC_20260220_P100": "NaN"}
    else:
        state[field] = "NaN"
    with pytest.raises(ValueError, match="finite"):
        PaperSession(create_strategy("playbook3535")).restore_state(state)


def test_paper_session_state_restores_active_kill_switch():
    session = PaperSession(create_strategy("playbook3535"))
    session.risk_gate.kill_switch.activate("incident-42", actor="operator")
    state = json.loads(json.dumps(session.state_dict()))
    assert state["kill_switch"]["active"] is True

    resumed = PaperSession(create_strategy("playbook3535"))
    assert resumed.risk_gate.kill_switch.active is False
    resumed.restore_state(state)
    assert resumed.risk_gate.kill_switch.active is True
    assert resumed.risk_gate.kill_switch.snapshot()["reason"] == "incident-42"


def test_tui_reset_requires_confirmation_and_is_audited():
    """Fix: the TUI reset discarded the whole session on a single keypress
    without confirmation and without an audit trail."""
    async def scenario():
        app = PaperTuiApp(create_strategy("playbook3535"), make_demo_snapshots())
        async with app.run_test() as pilot:
            await pilot.press("s")
            await pilot.press("r")
            assert app.processed == 1, "first r press must only arm the confirmation"
            assert app._reset_confirm_pending is True

            await pilot.press("s")
            assert app._reset_confirm_pending is False, "any other action disarms the reset"
            await pilot.press("r")
            await pilot.press("r")
            assert app.processed == 0

            events = [
                event.event_type for event in app.session.execution_engine.audit_log.list_events()
            ]
            assert events == [], "the disarmed reset must not have written an audit event"

    asyncio.run(scenario())


def test_tui_reset_writes_audit_event_and_kill_switch_is_audited():
    async def scenario():
        app2 = PaperTuiApp(create_strategy("playbook3535"), make_demo_snapshots())
        async with app2.run_test() as pilot:
            await pilot.press("k")
            assert app2.session.risk_gate.kill_switch.active
            await pilot.press("k")
            assert not app2.session.risk_gate.kill_switch.active
            events = [
                event.event_type for event in app2.session.execution_engine.audit_log.list_events()
            ]
            assert "kill_switch.activated" in events
            assert "kill_switch.reset" in events

    asyncio.run(scenario())


def test_tui_manual_reset_is_recorded_in_the_discarded_session_audit_log():
    async def scenario():
        app = PaperTuiApp(create_strategy("playbook3535"), make_demo_snapshots())
        async with app.run_test() as pilot:
            await pilot.press("s")
            old_session = app.session
            await pilot.press("r")
            await pilot.press("r")
            assert app.session is not old_session
            events = [
                event.event_type for event in old_session.execution_engine.audit_log.list_events()
            ]
            assert "session.manual_reset" in events, events

    asyncio.run(scenario())
