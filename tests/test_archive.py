"""Archive naming, run directories and the cross-run index."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path

from app.backtest import archive


def _report(**overrides) -> dict:
    report = {
        "generated_at": "2027-01-02T01:44:56.500512+00:00",
        "data": {
            "frequency": "daily",
            "markets": ["SPY", "QQQ"],
            "seeds": 3,
            "data_source": "synthetic",
            "data_dir": None,
        },
        "parameters": {"risk_profile": "production", "initial_equity": "1000000"},
        "guard": {"errors": []},
        "pbo": {"overall": {"pbo": 0.1666666}},
        "results": [
            {
                "strategy": "weekly14",
                "market": "SPY",
                "period": {"start": "2024-01-02T21:00:00+00:00", "end": "2025-12-31T21:00:00+00:00"},
                "baseline": {"total_trades": 10, "net_pnl": "1234.5", "initial_equity": "1000000"},
            },
            {
                "strategy": "setforget100",
                "market": "QQQ",
                "period": {"start": "2024-01-02T21:00:00+00:00", "end": "2025-12-31T21:00:00+00:00"},
                "baseline": {"total_trades": 4, "net_pnl": "-234.5", "initial_equity": "1000000"},
            },
        ],
    }
    report.update(overrides)
    return report


def test_run_identity_contains_date_scope_and_label():
    report = _report()
    identity = archive.run_identity(report, label="alpaca import")
    assert identity.startswith("20270102T014456Z")
    assert "daily" in identity
    assert "SPY-QQQ" in identity
    assert "seeds3" in identity
    assert identity.endswith("alpaca-import")  # spaces become dashes
    assert " " not in identity


def test_run_identity_summarises_many_strategies():
    results = [
        {"strategy": f"strategy{index}", "market": "SPY", "baseline": {}, "period": {}}
        for index in range(9)
    ]
    identity = archive.run_identity(_report(results=results))
    assert "all-9-strategies" in identity


def test_create_run_dir_never_reuses_a_directory(tmp_path):
    first = archive.create_run_dir(tmp_path, "same-id")
    second = archive.create_run_dir(tmp_path, "same-id")
    assert first != second
    assert first.parent == second.parent == tmp_path / "runs"
    assert first.name == "same-id"
    assert second.name == "same-id-2"


def test_write_index_lists_runs_newest_first(tmp_path):
    older = tmp_path / "runs" / "20260101T000000Z_daily_SPY_all"
    newer = tmp_path / "runs" / "20270102T000000Z_daily_QQQ_all"
    for directory, generated in (
        (older, "2026-01-01T00:00:00+00:00"),
        (newer, "2027-01-02T00:00:00+00:00"),
    ):
        directory.mkdir(parents=True)
        report = _report(generated_at=generated)
        (directory / "summary.json").write_text(json.dumps(report), encoding="utf-8")
        (directory / "summary.md").write_text("# Bericht", encoding="utf-8")

    paths = archive.write_index(tmp_path)
    text = paths["markdown"].read_text(encoding="utf-8")
    data = json.loads(paths["json"].read_text(encoding="utf-8"))

    assert [row["id"] for row in data["runs"]] == [newer.name, older.name]
    assert newer.name in text and older.name in text
    assert text.index(newer.name) < text.index(older.name)  # newest first
    assert "16,7 %" in text  # PBO formatted for humans
    assert "[Markdown]" in text and "summary.md" in text
    # Aggregated numbers end up in the index, not just in the single report.
    row = data["runs"][0]
    assert row["trades"] == 14
    assert row["net_pnl"] == 1000.0
    assert row["period"] == {"start": "2024-01-02", "end": "2025-12-31"}


def test_index_marks_imported_data_and_pdf_links(tmp_path):
    directory = tmp_path / "runs" / "20270102T000000Z_daily_SPY_import"
    directory.mkdir(parents=True)
    report = _report()
    report["data"]["data_source"] = "imported"
    report["data"]["data_dir"] = "var/backtests/data"
    (directory / "summary.json").write_text(json.dumps(report), encoding="utf-8")
    (directory / "summary.pdf").write_bytes(b"%PDF-1.4")

    paths = archive.write_index(tmp_path)
    text = paths["markdown"].read_text(encoding="utf-8")
    assert "importiert" in text
    assert "[PDF]" in text


def test_index_handles_an_empty_archive(tmp_path):
    paths = archive.write_index(tmp_path)
    assert "Noch keine Läufe archiviert" in paths["markdown"].read_text(encoding="utf-8")
    assert json.loads(paths["json"].read_text(encoding="utf-8"))["runs"] == []


def test_identity_is_stable_for_the_same_report():
    report = _report()
    assert archive.run_identity(report) == archive.run_identity(report)


def test_identity_falls_back_without_generated_at():
    report = _report(generated_at=None)
    identity = archive.run_identity(report, now=datetime(2027, 3, 4, 5, 6, 7, tzinfo=UTC))
    assert identity.startswith("20270304T050607Z")


def test_relative_paths_in_index_are_relative_to_the_archive(tmp_path):
    directory = tmp_path / "runs" / "run"
    directory.mkdir(parents=True)
    (directory / "summary.json").write_text(json.dumps(_report()), encoding="utf-8")
    (directory / "summary.md").write_text("# x", encoding="utf-8")
    (directory / "trades.csv").write_text("a,b\n", encoding="utf-8")

    data = json.loads(archive.write_index(tmp_path)["json"].read_text(encoding="utf-8"))
    files = data["runs"][0]["files"]
    assert files["markdown"] == "runs/run/summary.md"
    assert files["csv"] == "runs/run/trades.csv"
    assert Path(tmp_path / files["markdown"]).is_file()
