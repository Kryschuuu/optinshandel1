from __future__ import annotations

import json

from fastapi.testclient import TestClient

from app.api.main import create_app
from app.audit_monitor import MemoryAuditLog
from app.cli import main
from app.config import Settings


def _client(tmp_path):
    app = create_app(Settings(audit_path=str(tmp_path / "api.jsonl")), audit_log=MemoryAuditLog())
    return TestClient(app)


def test_api_health_metrics_and_dashboard(tmp_path):
    client = _client(tmp_path)
    assert client.get("/health").status_code == 200
    assert client.get("/health/ready").status_code == 200
    assert "optinshandel_info" in client.get("/metrics").text
    dashboard = client.get("/")
    assert dashboard.status_code == 200
    assert "fetch('/health')" in dashboard.text
    assert "localhost" not in dashboard.text


def test_api_risk_and_shadow_endpoints(tmp_path, intent, context):
    client = _client(tmp_path)
    payload = {"intent": intent.model_dump(mode="json"), "context": context.model_dump(mode="json")}
    risk = client.post("/api/v1/risk/evaluate", json=payload)
    assert risk.status_code == 200
    assert risk.json()["decision"] == "ALLOW"
    shadow = client.post("/api/v1/execution/shadow", json=payload)
    assert shadow.status_code == 200
    assert shadow.json()["status"] == "SHADOW"
    events = client.get("/api/v1/audit/events")
    assert events.status_code == 200
    assert len(events.json()) >= 1


def test_cli_backtest_and_shadow_write_json(tmp_path, capsys):
    backtest_path = tmp_path / "backtest.json"
    main([
        "backtest", "--strategy", "playbook3535", "--output", str(backtest_path),
        "--initial-equity", "1000000", "--risk-budget", "20000",
    ])
    output = capsys.readouterr().out
    assert json.loads(output)["total_trades"] == 2
    assert json.loads(backtest_path.read_text(encoding="utf-8"))["strategy"] == "playbook3535"
    shadow_path = tmp_path / "shadow.json"
    main(["shadow", "--strategy", "amp122", "--output", str(shadow_path)])
    capsys.readouterr()
    assert json.loads(shadow_path.read_text(encoding="utf-8"))["snapshots"] == 3


def test_cli_demo_runs_both_strategies(capsys):
    main(["demo"])
    payload = json.loads(capsys.readouterr().out)
    assert set(payload) == {"amp122", "playbook3535"}
