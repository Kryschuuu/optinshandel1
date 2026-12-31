"""Dashboard read model, kill-switch from the GUI endpoints, CLI ops and config hygiene."""

from __future__ import annotations

import json
import re
import shutil
import subprocess
from decimal import Decimal
from html.parser import HTMLParser
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.api.main import create_app
from app.audit_monitor import MemoryAuditLog
from app.backtest.demo import make_demo_snapshots
from app.cli import main
from app.config import Settings
from app.execution_engine import BrokerNotConfigured
from app.paper_session import PaperSession
from app.strategies import create_strategy

ROOT = Path(__file__).resolve().parents[1]


def _client(tmp_path, **settings_kwargs) -> TestClient:
    settings = Settings(
        _env_file=None,
        audit_path=str(tmp_path / "api.jsonl"),
        paper_state_path=str(tmp_path / "paper_state.json"),
        **settings_kwargs,
    )
    return TestClient(create_app(settings, audit_log=MemoryAuditLog()))


# ------------------------------------------------------ paper session read model


def test_paper_session_endpoint_without_state_is_explicit(tmp_path):
    response = _client(tmp_path).get("/api/v1/paper/session")
    assert response.status_code == 200
    assert response.json()["status"] == "no_session"


def test_paper_session_endpoint_reads_state_read_only(tmp_path):
    session = PaperSession(create_strategy("playbook3535"), fee_per_leg=Decimal("1"))
    session.run(make_demo_snapshots())
    state_path = tmp_path / "paper_state.json"
    session.save_state(state_path)
    before = state_path.read_bytes()

    body = _client(tmp_path).get("/api/v1/paper/session").json()
    assert body["status"] == "ok"
    assert body["strategy"] == "playbook3535"
    assert body["broker_kind"] == "sandbox_in_memory"
    assert body["fees_modeled"] is True
    assert body["slippage_modeled"] is False
    assert body["margin_basis"] == "ALPHA_MAX_LOSS_APPROXIMATION"
    assert body["open_position"]["unrealized_pnl"] == str(session.unrealized_pnl)
    assert body["open_position"]["legs"][0]["mark"] is not None
    assert Decimal(body["equity"]) == session.equity
    assert state_path.read_bytes() == before, "the status endpoint must never mutate state"


def test_paper_session_endpoint_reports_corrupt_state_without_traceback(tmp_path):
    (tmp_path / "paper_state.json").write_text("{not json", encoding="utf-8")
    response = _client(tmp_path).get("/api/v1/paper/session")
    assert response.status_code == 200
    assert response.json()["status"] == "error"
    assert response.json()["error"].startswith("STATE_UNREADABLE")


# ----------------------------------------------------------- dashboard + GUI


def test_dashboard_uses_only_relative_urls_and_has_gui_sections(tmp_path):
    html = _client(tmp_path).get("/").text
    assert "localhost" not in html and "127.0.0.1" not in html
    assert not re.search(r"(fetch|src|href)\(?=?['\"]https?://", html)
    for endpoint in (
        "/api/v1/paper/session",
        "/api/v1/kill-switch",
        "/api/v1/kill-switch/activate",
        "/api/v1/kill-switch/reset",
        "/api/v1/audit/events",
    ):
        assert endpoint in html
    assert "MANUAL_RESET" in html
    assert "Offene Positionen" in html
    assert "<script src=" not in html  # no external JS dependency


def test_dashboard_layout_has_unique_ids_and_valid_inline_js(tmp_path):
    """The redesigned shell must keep unique DOM ids and syntactically valid JS.

    Duplicate ids were a real failure mode of the previous markup: cloning an
    id for the event feed wiped out its own filter controls during render.
    """
    html = _client(tmp_path).get("/").text

    class IdCollector(HTMLParser):
        def __init__(self) -> None:
            super().__init__()
            self.ids: list[str] = []

        def handle_starttag(self, tag, attrs):
            for key, value in attrs:
                if key == "id" and value:
                    self.ids.append(value)

    collector = IdCollector()
    collector.feed(html)
    duplicates = sorted({item for item in collector.ids if collector.ids.count(item) > 1})
    assert not duplicates, f"duplicate DOM ids: {duplicates}"

    for element_id in (
        "kpi-grid",
        "equity-sparkline",
        "equity-stats",
        "positions-body",
        "trades-body",
        "events-list",
        "event-search",
        "event-status",
        "audit-tail",
        "health",
        "modal",
        "modal-input",
        "toasts",
        "auto-refresh",
        "refresh-interval",
    ):
        assert f'id="{element_id}"' in html
    assert "innerHTML" not in html, "dynamic values must be rendered via textContent"
    script = re.search(r"<script>\s*(.*?)\s*</script>", html, re.S)
    assert script is not None
    node = shutil.which("node")
    if node:  # syntax check when a JS runtime is available; never required offline
        result = subprocess.run(
            [node, "--check", "-"], input=script.group(1), text=True, capture_output=True
        )
        assert result.returncode == 0, result.stderr


def test_kill_switch_via_gui_endpoints_requires_manual_reset(tmp_path):
    client = _client(tmp_path)
    assert client.get("/api/v1/kill-switch").json()["active"] is False

    activated = client.post(
        "/api/v1/kill-switch/activate", json={"reason": "dashboard test", "actor": "dashboard"}
    )
    assert activated.status_code == 200
    assert client.get("/api/v1/kill-switch").json()["active"] is True

    refused = client.post(
        "/api/v1/kill-switch/reset",
        json={"reason": "review", "actor": "dashboard", "confirmation": "yes please"},
    )
    assert refused.status_code == 409
    assert client.get("/api/v1/kill-switch").json()["active"] is True

    accepted = client.post(
        "/api/v1/kill-switch/reset",
        json={"reason": "review", "actor": "dashboard", "confirmation": "MANUAL_RESET"},
    )
    assert accepted.status_code == 200
    assert client.get("/api/v1/kill-switch").json()["active"] is False


def test_create_app_refuses_alpaca_broker_without_paper_keys(tmp_path):
    settings = Settings(
        _env_file=None,
        broker_adapter="alpaca",
        audit_path=str(tmp_path / "api.jsonl"),
    )
    with pytest.raises(BrokerNotConfigured):
        create_app(settings, audit_log=MemoryAuditLog())


def test_create_app_default_broker_is_sandbox(tmp_path):
    from app.execution_engine import SandboxBrokerAdapter

    app = create_app(
        Settings(_env_file=None, audit_path=str(tmp_path / "api.jsonl")),
        audit_log=MemoryAuditLog(),
    )
    assert isinstance(app.state.broker, SandboxBrokerAdapter)


# ------------------------------------------------------------------ CLI ops


def test_cli_paper_fee_and_slippage_flags_persist_and_resume(tmp_path, capsys):
    state = tmp_path / "state.json"
    audit = tmp_path / "audit.sqlite3"
    example = str(ROOT / "examples" / "my_snapshots.json")
    args = [
        "paper", "--data", example, "--state", str(state), "--audit", str(audit),
        "--fee-per-leg", "1", "--slippage-bps", "100",
    ]
    assert main(args) == 0
    first = json.loads(capsys.readouterr().out)
    assert first["metadata"]["fees_modeled"] is True
    assert first["metadata"]["slippage_modeled"] is True
    assert first["realized_pnl"] == "131.7600"

    # Resume with the same state: already-processed snapshots are skipped.
    assert main(args) == 0
    second = json.loads(capsys.readouterr().out)
    assert second["snapshots_processed"] == first["snapshots_processed"]
    assert second["realized_pnl"] == first["realized_pnl"]


@pytest.mark.parametrize(
    "extra, message",
    [
        (["--fee-per-leg", "abc"], "Invalid --fee-per-leg"),
        (["--slippage-bps", "-5"], "Invalid --slippage-bps"),
        (["--broker", "ibkr"], "invalid choice"),
    ],
)
def test_cli_paper_invalid_flags_exit_2_or_1_without_traceback(tmp_path, capsys, extra, message):
    argv = ["paper", "--state", str(tmp_path / "s.json"), "--audit", str(tmp_path / "a.db"), *extra]
    try:
        exit_code = main(argv)
    except SystemExit as exc:  # argparse rejects unknown choices with exit 2
        exit_code = exc.code
    captured = capsys.readouterr()
    assert exit_code in {1, 2}
    assert "Traceback" not in captured.err
    assert message in captured.err


def test_cli_paper_alpaca_without_keys_fails_closed_one_line(tmp_path, capsys, monkeypatch):
    monkeypatch.delenv("ALPACA_PAPER_API_KEY", raising=False)
    monkeypatch.delenv("OPTINSHANDEL_ALPACA_PAPER_API_KEY", raising=False)
    exit_code = main([
        "paper", "--broker", "alpaca", "--data", str(ROOT / "examples" / "my_snapshots.json"),
        "--state", str(tmp_path / "s.json"), "--audit", str(tmp_path / "a.db"),
    ])
    captured = capsys.readouterr()
    assert exit_code == 1
    assert captured.out == ""
    assert captured.err.count("\n") == 1
    assert "ALPACA_PAPER_API_KEY" in captured.err
    assert "Traceback" not in captured.err


def test_cli_paper_polygon_feed_without_key_fails_closed(tmp_path, capsys, monkeypatch):
    monkeypatch.delenv("MASSIVE_API_KEY", raising=False)
    monkeypatch.delenv("OPTINSHANDEL_MASSIVE_API_KEY", raising=False)
    exit_code = main([
        "paper", "--feed", "massive", "--symbol", "ABC",
        "--state", str(tmp_path / "s.json"), "--audit", str(tmp_path / "a.db"),
    ])
    captured = capsys.readouterr()
    assert exit_code == 1
    assert "MASSIVE_API_KEY" in captured.err
    assert "Traceback" not in captured.err


# ------------------------------------------------------------ config hygiene


def test_shadow_paper_remains_the_default_execution_mode():
    from app.schemas import ExecutionMode

    assert Settings(_env_file=None).execution_mode == ExecutionMode.SHADOW_PAPER
    assert Settings(_env_file=None).live_approved is False


def test_env_example_contains_names_only_for_vendor_secrets():
    text = (ROOT / ".env.example").read_text(encoding="utf-8")
    secret_names = (
        "MASSIVE_API_KEY",
        "ALPACA_PAPER_API_KEY",
        "ALPACA_PAPER_API_SECRET",
    )
    for name in secret_names:
        assignments = [
            line for line in text.splitlines()
            if re.match(rf"^\s*#?\s*{name}\s*=", line)
        ]
        assert assignments, f"{name} must be documented"
        for line in assignments:
            value = line.split("=", 1)[1].strip()
            assert value == "", f"{name} must not carry a value in .env.example"
    assert "OPTINSHANDEL_BROKER_ADAPTER=sandbox" in text or "OPTINSHANDEL_BROKER_ADAPTER=mock" in text
    assert "EXECUTION_MODE=SHADOW_PAPER" in text


def test_version_is_consistent_across_release_artifacts():
    from app import __version__

    version = (ROOT / "VERSION").read_text(encoding="utf-8").strip()
    assert __version__ == version
    assert f'version = "{version}"' in (ROOT / "pyproject.toml").read_text(encoding="utf-8")
    assert f"**Version:** `{version}`" in (ROOT / "README.md").read_text(encoding="utf-8")
    assert f"## [{version}]" in (ROOT / "CHANGELOG.md").read_text(encoding="utf-8")


def test_paper_session_endpoint_exposes_dashboard_read_model(tmp_path):
    session = PaperSession(
        create_strategy("playbook3535"), fee_per_leg=Decimal("1"), slippage_bps=Decimal("10")
    )
    session.run(make_demo_snapshots())
    state_path = tmp_path / "paper_state.json"
    session.save_state(state_path)
    raw = json.loads(state_path.read_text(encoding="utf-8"))

    body = _client(tmp_path).get("/api/v1/paper/session").json()
    assert body["status"] == "ok"
    assert body["risk_budget"] == raw["risk_budget"]
    assert Decimal(body["peak_equity"]) == Decimal(raw["peak_equity"])
    assert Decimal(body["total_fees"]) == Decimal(raw["total_fees"])
    assert Decimal(body["total_slippage"]) == Decimal(raw["total_slippage"])
    assert body["trade_count"] == len(raw["closed_trades"])
    expected_drawdown = max(
        (Decimal(str(point["drawdown_pct"])) for point in raw["equity_curve"]),
        default=Decimal("0"),
    )
    assert Decimal(body["max_drawdown_pct"]) == expected_drawdown


def test_paper_session_endpoint_survives_non_numeric_decimal_fields(tmp_path):
    """Fix: fee_per_leg/slippage_bps were parsed outside the InvalidOperation
    guard, so a state file with a corrupt decimal raised a 500."""
    state_path = tmp_path / "paper_state.json"
    session = PaperSession(create_strategy("playbook3535"), fee_per_leg=Decimal("1"))
    session.run(make_demo_snapshots())
    session.save_state(state_path)
    raw = json.loads(state_path.read_text(encoding="utf-8"))
    raw["fee_per_leg"] = "not-a-decimal"
    raw["slippage_bps"] = None
    state_path.write_text(json.dumps(raw), encoding="utf-8")

    response = _client(tmp_path).get("/api/v1/paper/session")
    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "ok"
    assert Decimal(body["equity"]) == Decimal("0")
