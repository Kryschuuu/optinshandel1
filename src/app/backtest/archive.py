"""Unique, self-describing archive for backtest reports.

Every run gets its own directory below ``var/backtests/runs/`` so reports are
never overwritten, plus an ``index.md``/``index.json`` overview that lists all
runs with the numbers needed to decide which one is worth opening.

Layout::

    var/backtests/
      index.md                       # human overview, newest first
      index.json                     # same data, machine readable
      runs/
        20270102T014456Z_daily_SPY-QQQ-IWM_all-seeds3/
          summary.md                 # full report (with abstract)
          summary.json               # raw data
          summary.pdf                # printable report (optional dependency)
          trades.csv
          equity_*.svg
"""

from __future__ import annotations

import json
import os
import re
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

#: Default base directory of the archive (relative to the repo root).
DEFAULT_ARCHIVE_DIR = "var/backtests"

_SLUG_UNSAFE = re.compile(r"[^A-Za-z0-9._-]+")


def _slug(text: str, *, limit: int = 48) -> str:
    cleaned = _SLUG_UNSAFE.sub("-", text.strip()).strip("-")
    return cleaned[:limit] or "run"


def _strategy_slug(strategies: list[str]) -> str:
    if not strategies:
        return "no-strategies"
    if len(strategies) <= 3:
        return _slug("-".join(strategies))
    return f"all-{len(strategies)}-strategies"


def run_identity(
    report: dict[str, Any],
    *,
    label: str | None = None,
    now: datetime | None = None,
) -> str:
    """Build a unique, readable run id from the report itself.

    Example: ``20270102T014456Z_daily_SPY-QQQ-IWM_all-9-strategies_seeds3``.
    The id contains when it ran, the resolution, the markets and the scope, so a
    filename alone answers "which backtest is this?".
    """
    data = report.get("data") or {}
    generated = report.get("generated_at")
    try:
        stamp = datetime.fromisoformat(generated) if generated else (now or datetime.now(UTC))
    except ValueError:
        stamp = now or datetime.now(UTC)
    if stamp.tzinfo is None:
        stamp = stamp.replace(tzinfo=UTC)

    markets = [str(market) for market in data.get("markets") or []]
    strategies = [str(entry.get("strategy")) for entry in report.get("results") or []]
    strategies = list(dict.fromkeys(strategies))
    seeds = data.get("seeds")
    parts = [
        stamp.astimezone(UTC).strftime("%Y%m%dT%H%M%SZ"),
        _slug(str(data.get("frequency") or "unknown")),
        _slug("-".join(markets)) if markets else "no-market",
        _strategy_slug(strategies),
    ]
    if seeds:
        parts.append(f"seeds{seeds}")
    if label:
        parts.append(_slug(label))
    return "_".join(parts)


def create_run_dir(base_dir: str | Path, run_id: str) -> Path:
    """Create ``base_dir/runs/<run_id>``; a suffix keeps equal ids unique."""
    runs = Path(base_dir) / "runs"
    runs.mkdir(parents=True, exist_ok=True)
    candidate = runs / run_id
    suffix = 2
    while candidate.exists():
        candidate = runs / f"{run_id}-{suffix}"
        suffix += 1
    candidate.mkdir(parents=True)
    return candidate


def _relative(target: Path, base: Path) -> str:
    try:
        return target.resolve().relative_to(base.resolve()).as_posix()
    except ValueError:
        return target.as_posix()


def summarise_run(entry: dict[str, Any], directory: Path, base: Path) -> dict[str, Any]:
    """Reduce a full report to the row shown in the index."""
    results = entry.get("results") or []
    trades = sum(result.get("baseline", {}).get("total_trades", 0) for result in results)
    net = sum(float(result.get("baseline", {}).get("net_pnl", 0) or 0) for result in results)
    pbo = ((entry.get("pbo") or {}).get("overall") or {}).get("pbo")
    data = entry.get("data") or {}
    period_starts = [r.get("period", {}).get("start") for r in results if r.get("period")]
    period_ends = [r.get("period", {}).get("end") for r in results if r.get("period")]
    return {
        "id": directory.name,
        "label": entry.get("run", {}).get("label"),
        "generated_at": entry.get("generated_at"),
        "period": {
            "start": min(period_starts)[:10] if period_starts else None,
            "end": max(period_ends)[:10] if period_ends else None,
        },
        "data_source": data.get("data_source"),
        "data_dir": data.get("data_dir"),
        "frequency": data.get("frequency"),
        "markets": data.get("markets") or [],
        "strategies": [result.get("strategy") for result in results],
        "seeds": data.get("seeds"),
        "risk_profile": (entry.get("parameters") or {}).get("risk_profile"),
        "runs": len(results),
        "trades": trades,
        "net_pnl": round(net, 2),
        "pbo": pbo,
        "guard_ok": not (entry.get("guard") or {}).get("errors"),
        "files": {
            key: _relative(directory / name, base)
            for key, name in (
                ("markdown", "summary.md"),
                ("json", "summary.json"),
                ("pdf", "summary.pdf"),
                ("csv", "trades.csv"),
            )
            if (directory / name).exists()
        },
    }


def _docs_reference(base: Path, docs_dir: str | Path | None) -> str:
    """Link to the import documentation, relative to the archive when known."""
    if docs_dir is None:
        return "`docs/ALPACA_IMPORT.md`"
    target = Path(docs_dir) / "ALPACA_IMPORT.md"
    try:
        relative = os.path.relpath(target.resolve(), base.resolve()).replace(os.sep, "/")
    except (OSError, ValueError):  # pragma: no cover - exotic file systems
        return "`docs/ALPACA_IMPORT.md`"
    return f"[ALPACA_IMPORT.md]({relative})"


def _fmt_money(value: float) -> str:
    """German format: thousands dot, decimal comma (matches the reports)."""
    return f"{value:,.2f}".replace(",", "\u0000").replace(".", ",").replace("\u0000", ".")


def _fmt_pbo(pbo: float | None) -> str:
    return "—" if pbo is None else f"{pbo * 100:.1f} %".replace(".", ",")


def write_index(
    base_dir: str | Path, *, docs_dir: str | Path | None = None
) -> dict[str, Path]:
    """Rebuild ``index.md`` and ``index.json`` from every archived run.

    ``docs_dir`` only affects the documentation link: it is rendered relative to
    the archive so the link works when the file is opened locally.
    """
    base = Path(base_dir)
    runs_dir = base / "runs"
    rows: list[dict[str, Any]] = []
    if runs_dir.is_dir():
        for directory in sorted(runs_dir.iterdir()):
            summary = directory / "summary.json"
            if not summary.is_file():
                continue
            try:
                rows.append(summarise_run(json.loads(summary.read_text(encoding="utf-8")),
                                          directory, base))
            except (OSError, ValueError):
                continue
    rows.sort(key=lambda row: (row["generated_at"] or "", row["id"]), reverse=True)

    index_json = base / "index.json"
    index_json.write_text(
        json.dumps({"updated_at": datetime.now(UTC).isoformat(), "runs": rows},
                   indent=1, ensure_ascii=False),
        encoding="utf-8",
    )

    lines = [
        "# Backtest-Übersicht",
        "",
        f"Aktualisiert: {datetime.now(UTC).isoformat(timespec='seconds')}",
        "",
        f"{len(rows)} archivierte Läufe unter `runs/`. Jeder Lauf hat ein eigenes "
        "Verzeichnis und überschreibt nichts.",
        "",
    ]
    if not rows:
        lines.append("_Noch keine Läufe archiviert._")
    else:
        lines += [
            "| Datum (UTC) | Kennung | Daten | Märkte | Trades | Netto | PBO | Bericht |",
            "| --- | --- | --- | --- | ---: | ---: | ---: | --- |",
        ]
        for row in rows:
            report = row["files"].get("markdown")
            link = f"[Markdown]({report})" if report else "—"
            pdf = row["files"].get("pdf")
            if pdf:
                link += f" · [PDF]({pdf})"
            source = "importiert" if row["data_source"] == "imported" else "synthetisch"
            stamp = (row["generated_at"] or "")[:19].replace("T", " ")
            lines.append(
                f"| {stamp} | `{row['id']}` | {source} | "
                f"{', '.join(row['markets']) or '—'} | {row['trades']} | "
                f"{_fmt_money(row['net_pnl'])} | {_fmt_pbo(row['pbo'])} | {link} |"
            )
        lines += [
            "",
            "## Kennzahlen der Spalten",
            "",
            "- **Netto**: Summe des Netto-PnL über alle Strategie-Markt-Läufe.",
            "- **PBO**: Probability of Backtest Overfitting (Anteil der Splits, in denen "
            "der In-Sample-Sieger out-of-sample unter dem Median landet). 0 % = robust.",
            "- Datenquelle: *synthetisch* = generierte Ketten, *importiert* = echtes "
            f"Optionshistorie-Archiv (siehe {_docs_reference(base, docs_dir)}).",
        ]
    index_md = base / "index.md"
    index_md.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return {"markdown": index_md, "json": index_json}
