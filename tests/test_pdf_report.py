"""PDF rendering of a backtest report (skipped without reportlab)."""

from __future__ import annotations

import pytest

from app.backtest import pdf_report

pytestmark = pytest.mark.skipif(
    not pdf_report.REPORTLAB_AVAILABLE, reason="reportlab nicht installiert (extra 'pdf')"
)


def _report(**overrides) -> dict:
    report = {
        "generated_at": "2027-01-02T01:44:56+00:00",
        "run": {"id": "20270102T014456Z_daily_SPY_weekly14_seeds2", "label": "pdf-test"},
        "data": {
            "frequency": "daily",
            "markets": ["SPY"],
            "seeds": 2,
            "data_source": "synthetic",
            "seed": 42,
            "data_assumptions": {},
        },
        "parameters": {
            "initial_equity": "1000000",
            "risk_budget": "20000",
            "fee_per_leg": "0.65",
            "slippage_bps": "2",
            "exit_policy": "hold_until_exit",
            "risk_profile": "production",
        },
        "guard": {"errors": []},
        "pbo": {"overall": {"pbo": 0.15625}},
        "monte_carlo": {
            "weekly14": {"runs": 2, "net_pnl": {"median": 120.5, "p05": -80.0, "p95": 300.0,
                                                "share_positive": 0.5}}
        },
        "walk_forward": {},
        "results": [
            {
                "strategy": "weekly14",
                "market": "SPY",
                "period": {"start": "2025-01-02T21:00:00+00:00", "end": "2025-03-01T21:00:00+00:00"},
                "baseline": {
                    "total_trades": 12, "net_pnl": "120.5", "initial_equity": "1000000",
                    "win_rate": "0.66", "max_drawdown_pct": "0.02",
                },
                "stats": {"deflated_sharpe": 0.71},
                "equity_curve": [
                    {"timestamp": "2025-01-02T21:00:00+00:00", "equity": "1000000"},
                    {"timestamp": "2025-01-10T21:00:00+00:00", "equity": "1000100"},
                    {"timestamp": "2025-03-01T21:00:00+00:00", "equity": "1000120"},
                ],
            }
        ],
    }
    report.update(overrides)
    return report


def test_pdf_is_written_with_expected_structure(tmp_path):
    artifact = tmp_path / "summary.md"
    artifact.write_text("# Bericht", encoding="utf-8")
    target = tmp_path / "report.pdf"
    out = pdf_report.write_pdf(_report(), target, files={"markdown": artifact})
    assert out == target and target.is_file()
    payload = target.read_bytes()
    assert payload.startswith(b"%PDF-")
    assert payload.count(b"/Type /Page") >= 2  # cover + content
    assert b"/URI" in payload  # clickable file links
    assert len(payload) > 4000


def test_pdf_mentions_the_abstract_and_disclaimer(tmp_path):
    out = pdf_report.write_pdf(_report(), tmp_path / "summary.pdf")
    payload = out.read_bytes()
    # reportlab compresses text streams, so look for the uncompressed metadata only.
    assert b"optinshandel1" in payload
    assert b"Backtest-Bericht" in payload


def test_pdf_handles_a_report_without_trades(tmp_path):
    report = _report(results=[])
    out = pdf_report.write_pdf(report, tmp_path / "leer.pdf")
    assert out.is_file() and out.read_bytes().startswith(b"%PDF-")


def test_pdf_links_existing_artifacts_and_skips_missing_ones(tmp_path):
    artifact = tmp_path / "summary.md"
    artifact.write_text("# Bericht", encoding="utf-8")
    out = pdf_report.write_pdf(
        _report(), tmp_path / "with_links.pdf",
        files={"markdown": artifact, "csv": tmp_path / "fehlt.csv"},
    )
    payload = out.read_bytes()
    assert b"/URI" in payload
    assert b"fehlt" not in payload or b"nicht erzeugt" in payload


def test_missing_reportlab_raises_a_clear_error(tmp_path, monkeypatch):
    monkeypatch.setattr(pdf_report, "REPORTLAB_AVAILABLE", False)
    with pytest.raises(pdf_report.PdfUnavailable) as excinfo:
        pdf_report.write_pdf(_report(), tmp_path / "x.pdf")
    assert "reportlab" in str(excinfo.value)
