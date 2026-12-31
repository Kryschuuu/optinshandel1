"""CLI behaviour for the Massive feed, the legacy Polygon name and `doctor`.

All tests are offline: keys are absent or the recorded fake transport is injected.
"""
from __future__ import annotations

from pathlib import Path

import pytest
from test_massive_adapter import RecordedMassiveTransport

import app.cli as cli
from app.cli import _print_decision_summary, main
from app.data_layer import MassiveMarketDataAdapter

ROOT = Path(__file__).resolve().parents[1]


class _Event:
    def __init__(self, action: str, reason: str | None) -> None:
        self.action = action
        self.strategy_reason = reason


class _Report:
    def __init__(self, events: list[_Event]) -> None:
        self.events = events


def test_paper_massive_without_key_is_one_line_error(tmp_path, capsys):
    exit_code = main([
        "paper", "--feed", "massive", "--symbol", "SPY",
        "--state", str(tmp_path / "s.json"), "--audit", str(tmp_path / "a.db"),
    ])
    captured = capsys.readouterr()
    assert exit_code == 1
    assert "MASSIVE_API_KEY" in captured.err
    assert "Traceback" not in captured.err
    assert captured.out == ""


def test_legacy_feed_name_polygon_is_accepted_and_maps_to_massive(tmp_path, capsys):
    # argparse would exit 2 for an unknown choice; the legacy name must reach the Massive path.
    exit_code = main([
        "paper", "--feed", "polygon", "--symbol", "SPY",
        "--state", str(tmp_path / "s.json"), "--audit", str(tmp_path / "a.db"),
    ])
    captured = capsys.readouterr()
    assert exit_code == 1
    assert "MASSIVE_API_KEY" in captured.err


def test_doctor_without_key_exits_1_and_names_the_variable(capsys):
    with pytest.raises(SystemExit) as info:
        main(["doctor"])
    assert info.value.code == 1
    out = capsys.readouterr().out
    assert "MASSIVE_API_KEY" in out
    assert "Alpaca" in out and "übersprungen" in out


def test_doctor_with_fake_transport_reports_each_endpoint_and_exits_0(monkeypatch, capsys):
    monkeypatch.setenv("MASSIVE_API_KEY", "test-massive-key")
    original = cli.create_market_data_adapter

    def fake_factory(name, *args, **kwargs):
        assert name == "massive"
        adapter = original(name, *args, settings=kwargs.get("settings"), transport=RecordedMassiveTransport())
        assert isinstance(adapter, MassiveMarketDataAdapter)
        return adapter

    monkeypatch.setattr(cli, "create_market_data_adapter", fake_factory)
    # No return normally: a successful doctor run returns None (no SystemExit).
    cli._doctor(type("Args", (), {"symbol": "ABC"})())
    out = capsys.readouterr().out
    assert "[OK] stocks snapshot" in out
    assert "[OK] indices snapshot (VIX)" in out
    assert "[OK] options chain snapshot" in out
    assert "Ergebnis: alles OK" in out
    assert "test-massive-key" not in out


def test_decision_summary_names_the_regime_gap(capsys):
    _print_decision_summary(_Report([_Event("skip", "MISSING_OR_INCOMPLETE_REGIME")] * 2))
    err = capsys.readouterr().err
    assert "paper decisions: skip/MISSING_OR_INCOMPLETE_REGIME=2" in err
    assert "fail-closed" in err


def test_decision_summary_without_regime_gap_has_no_note(capsys):
    _print_decision_summary(_Report([_Event("entry", "OK"), _Event("hold", "POSITION_OPEN")]))
    err = capsys.readouterr().err
    assert "entry/OK=1" in err and "hold/POSITION_OPEN=1" in err
    assert "note:" not in err


def test_decision_summary_is_silent_without_events(capsys):
    _print_decision_summary(_Report([]))
    assert capsys.readouterr().err == ""


def test_sandbox_paper_run_prints_decisions_to_stderr(tmp_path, capsys):
    exit_code = main([
        "paper", "--data", str(ROOT / "examples" / "my_snapshots.json"),
        "--state", str(tmp_path / "s.json"), "--audit", str(tmp_path / "a.db"),
        "--fresh",
    ])
    captured = capsys.readouterr()
    assert exit_code == 0
    assert "paper decisions:" in captured.err
