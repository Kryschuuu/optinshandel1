"""Trading journal, live TUI and the shared kill switch."""

import asyncio
from datetime import timedelta

from fastapi.testclient import TestClient
from test_paper_bot import CHEAPER, ENTRY, START, _bot, _cycle

from app.api.main import create_app
from app.cli import main
from app.config import Settings
from app.journal import add_note, render_journal, statistics, trades_csv
from app.kill_switch_file import write_kill_switch
from app.tui_live import LiveMonitorApp


def _traded(tmp_path):
    bot, feed, clock, _lines = _bot(tmp_path)
    _cycle(bot, feed, clock, START, ENTRY)
    _cycle(bot, feed, clock, START + timedelta(days=5), CHEAPER)
    settings = bot.settings.model_copy(
        update={
            "paper_state_path": str(bot.state_path),
            "journal_path": str(tmp_path / "journal.html"),
            "audit_path": str(tmp_path / "api.jsonl"),
        }
    )
    return bot, settings


def test_journal_reports_statistics_charts_trades_and_notes(tmp_path):
    bot, settings = _traded(tmp_path)
    add_note(bot.state_path, "<script>alert(1)</script> Regel eingehalten")
    html = render_journal(settings)
    state = bot.session.state_dict()
    stats = statistics(state)
    assert stats["trades"] == 1 and stats["win_rate"] == 100 and stats["realized"] > 0
    assert stats["profit_factor"] is None  # no losing trade yet
    trade = state["closed_trades"][0]
    assert trade["underlying"] == "SPY" and trade["exit_reason"] == "Gewinnziel"
    for section in ("Equity-Kurve", "Drawdown", "Handelsbuch", "Entscheidungen", "Notizen"):
        assert f"<h2>{section}</h2>" in html
    assert html.count("<svg") >= 7
    assert "<script>" not in html and "&lt;script&gt;" in html
    assert trades_csv(state).splitlines()[1].count("SPY") == 1
    assert (tmp_path / "journal.html").exists() or settings.journal_auto


def test_journal_shows_the_open_position_payoff_and_survives_no_session(tmp_path):
    empty = Settings(_env_file=None).model_copy(
        update={"paper_state_path": str(tmp_path / "none.json")}
    )
    assert "Noch keine Paper-Session" in render_journal(empty)
    bot, feed, clock, _lines = _bot(tmp_path)
    _cycle(bot, feed, clock, START, ENTRY)
    assert "Break-even" in render_journal(empty, state_path=bot.state_path)


def test_journal_command_and_live_endpoint(tmp_path, capsys):
    bot, settings = _traded(tmp_path)
    output = tmp_path / "report.html"
    args = ["journal", "--state", str(bot.state_path), "--output", str(output)]
    assert main([*args, "--csv", "--note", "Test"]) == 0
    assert output.exists() and output.with_suffix(".csv").exists()
    client = TestClient(create_app(settings))
    page = client.get("/journal?refresh=60")
    assert page.status_code == 200 and 'content="60"' in page.text and "Test" in page.text
    assert "SPY" in client.get("/journal.csv").text


def test_dashboard_follows_a_kill_switch_released_elsewhere(tmp_path):
    settings = Settings(_env_file=None).model_copy(
        update={"audit_path": str(tmp_path / "a.jsonl"), "kill_switch_path": str(tmp_path / "k")}
    )
    client = TestClient(create_app(settings))
    client.post("/api/v1/kill-switch/activate", json={"reason": "x", "actor": "dash"})
    write_kill_switch(settings.kill_switch_path, {"active": False})
    assert client.get("/api/v1/kill-switch").json()["active"] is False


def test_live_monitor_shows_the_session_and_toggles_the_kill_switch(tmp_path):
    bot, settings = _traded(tmp_path)

    async def run():
        app = LiveMonitorApp(settings)
        async with app.run_test(size=(140, 40)) as pilot:
            assert app.query_one("#trades").row_count == 1
            assert app.query_one("#events").row_count >= 2
            await pilot.press("k")
            assert not (tmp_path / "kill.json").exists()
            await pilot.press("k")
            assert (tmp_path / "kill.json").exists()
            await pilot.press("j")
        assert (tmp_path / "journal.html").exists()

    asyncio.run(run())
