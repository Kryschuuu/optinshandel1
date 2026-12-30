from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from app.api.main import create_app
from app.audit_monitor import MemoryAuditLog
from app.config import Settings
from app.risk_gate import RiskGate


def test_global_kill_switch_blocks_and_requires_manual_reset(intent, context):
    gate = RiskGate()
    gate.kill_switch.activate("incident-test", actor="test-operator")
    decision = gate.evaluate(intent, context)
    assert not decision.allowed
    assert decision.kill_switch_active
    assert "KILL_SWITCH_ACTIVE" in {reason.code for reason in decision.reasons}
    with pytest.raises(PermissionError):
        gate.kill_switch.reset(confirmation="yes")
    gate.kill_switch.reset(confirmation="MANUAL_RESET", actor="test-operator")
    assert gate.evaluate(intent, context).allowed


def test_api_kill_switch_controls_readiness_and_risk(tmp_path, intent, context):
    app = create_app(
        Settings(audit_path=str(tmp_path / "kill.jsonl")), audit_log=MemoryAuditLog()
    )
    client = TestClient(app)
    activated = client.post(
        "/api/v1/kill-switch/activate",
        json={"reason": "incident-test", "actor": "test-operator"},
    )
    assert activated.status_code == 200
    assert activated.json()["active"] is True
    assert client.get("/health/ready").status_code == 503
    payload = {"intent": intent.model_dump(mode="json"), "context": context.model_dump(mode="json")}
    decision = client.post("/api/v1/risk/evaluate", json=payload).json()
    assert decision["decision"] == "BLOCK"
    assert client.post(
        "/api/v1/kill-switch/reset", json={"reason": "reset", "confirmation": "no"}
    ).status_code == 409
    reset = client.post(
        "/api/v1/kill-switch/reset",
        json={"reason": "reset", "actor": "test-operator", "confirmation": "MANUAL_RESET"},
    )
    assert reset.status_code == 200
    assert reset.json()["active"] is False
    assert client.get("/health/ready").status_code == 200
