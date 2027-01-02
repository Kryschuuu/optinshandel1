from __future__ import annotations

import json
from pathlib import Path

from fastapi.testclient import TestClient

from app.api.main import create_app
from app.audit_monitor import MemoryAuditLog
from app.cli import main
from app.config import Settings
from app.strategies.factory import STRATEGY_NAMES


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
    assert "apiFetch('/health')" in dashboard.text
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
    assert main(["demo"]) == 0
    payload = json.loads(capsys.readouterr().out)
    # Demo runs every registered strategy; the original three must be present.
    assert {"amp122", "playbook3535", "putspread"} <= set(payload)
    assert set(payload) == set(STRATEGY_NAMES)


def test_cli_missing_data_file_fails_without_traceback(tmp_path, capsys):
    missing = tmp_path / "missing.json"
    exit_code = main(["backtest", "--data", str(missing), "--strategy", "playbook3535"])
    captured = capsys.readouterr()
    assert exit_code == 1
    assert captured.out == ""
    assert captured.err.count("\n") == 1
    assert captured.err.startswith("error: Snapshot file not found:")
    assert "Traceback" not in captured.err


def test_cli_invalid_out_of_sample_args_fail_without_traceback(capsys):
    exit_code = main(["backtest", "--out-of-sample", "--strategy", "playbook3535"])
    captured = capsys.readouterr()
    assert exit_code == 1
    assert "--out-of-sample requires --train-end" in captured.err
    assert "Traceback" not in captured.err


def test_cli_bundled_example_backtest_oos_and_stress(capsys):
    example = str(Path(__file__).resolve().parents[1] / "examples" / "my_snapshots.json")

    assert main(["backtest", "--data", example, "--strategy", "playbook3535"]) == 0
    plain = json.loads(capsys.readouterr().out)
    assert plain["total_trades"] >= 1
    assert plain["metadata"]["risk_blocks"] == []

    assert main([
        "backtest", "--data", example, "--strategy", "playbook3535",
        "--out-of-sample", "--train-end", "2026-06-30T23:59:59Z",
        "--test-start", "2026-07-01T00:00:00Z",
    ]) == 0
    split = json.loads(capsys.readouterr().out)
    assert split["train"]["total_trades"] >= 1
    assert split["test"]["total_trades"] >= 1

    assert main([
        "backtest", "--data", example, "--strategy", "playbook3535",
        "--stress-test", "--stress-scenario", "crash", "--stress-shock-pct", "0.05",
    ]) == 0
    stressed = json.loads(capsys.readouterr().out)
    assert stressed["metadata"]["stress_scenario"] == "CRASH"
    assert stressed["net_pnl"] < plain["net_pnl"]


def test_cli_rejects_non_positive_and_garbage_numeric_args_without_traceback(capsys):
    """Fix: backtest/shadow/worker/paper/tui parsed numeric args as raw Decimal,
    so negative equity/risk-budget/base-quantity slipped through silently."""
    for argv, bad_arg in (
        (["backtest", "--initial-equity", "-5"], "--initial-equity"),
        (["backtest", "--risk-budget", "0"], "--risk-budget"),
        (["shadow", "--base-quantity", "-1"], "--base-quantity"),
        (["worker", "--initial-equity", "not-a-number"], "--initial-equity"),
        (["paper", "--risk-budget", "-10"], "--risk-budget"),
        (["backtest", "--stress-test", "--stress-shock-pct", "-0.5"], "--stress-shock-pct"),
        (["backtest", "--slippage-bps", "-1"], "--slippage-bps"),
    ):
        exit_code = main(argv)
        assert exit_code == 1, argv
        captured = capsys.readouterr()
        assert captured.err.startswith("error: Invalid"), (argv, captured.err)
        assert bad_arg in captured.err, (argv, captured.err)
        assert "Traceback" not in captured.err


def test_cli_tui_validates_interval_and_args_before_importing_textual(capsys):
    exit_code = main(["tui", "--interval", "not-a-float"])
    assert exit_code == 1
    captured = capsys.readouterr()
    assert captured.err.startswith("error: Invalid --interval"), captured.err
    assert "Traceback" not in captured.err
