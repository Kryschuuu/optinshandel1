"""Trading journal: one self-contained HTML report from the saved paper session.

Read-only. Sources: the session state file, the bot status, the radar report, the audit
log and the operator's notes. Open the file in a browser; "print to PDF" gives a PDF.
"""

from __future__ import annotations

import csv
import io
import json
import sqlite3
from collections import Counter
from datetime import datetime
from html import escape
from pathlib import Path
from typing import Any

from app import __version__
from app.audit_monitor.base import verify_events
from app.charts import bar_chart, donut, empty, hbar_chart, line_chart, number, payoff_chart
from app.config import Settings
from app.schemas import AuditEvent
from app.utils import utc_now

MIN_SAMPLE = 30

REASONS = {
    "OK": "Einstieg ausgelöst",
    "POSITION_OPEN": "Position offen, halten",
    "IV_BELOW_20D_HV": "Prämie zu niedrig (IV unter HV)",
    "TAIL_RISK_BLOCK": "Tail-Risk zu hoch",
    "RISK_BUDGET": "Verlustbudget reicht nicht",
    "CASH_CAP": "Kapital reicht nicht",
    "NO_NET_CREDIT": "Spread bringt keine Prämie",
    "MISSING_35_DELTA_PUT": "Kein passender Put",
    "MISSING_LONG_PUT": "Kein Absicherungs-Put",
    "MISSING_OR_INCOMPLETE_REGIME": "Marktdaten unvollständig",
    "ALREADY_PROCESSED": "Datenstand schon verarbeitet",
    "POSITION_EXPIRED": "Position verfallen",
    "SPREAD_LIMIT": "Risk-Gate: Spread zu breit",
    "LIQUIDITY_LIMIT": "Risk-Gate: zu wenig Liquidität",
    "KILL_SWITCH_ACTIVE": "Risk-Gate: Kill-Switch aktiv",
    "TRADE_RISK_LIMIT": "Risk-Gate: Verlust je Trade zu hoch",
    "WORKING_CAPITAL_LIMIT": "Risk-Gate: Kapitalbindung zu hoch",
    "CASH_BUFFER_LIMIT": "Risk-Gate: Cash-Reserve verletzt",
    "DAILY_LOSS_LIMIT": "Risk-Gate: Tagesverlust erreicht",
    "MAX_DRAWDOWN": "Risk-Gate: maximaler Drawdown",
    "STALE_QUOTE": "Risk-Gate: Quote veraltet",
    "STALE_REGIME": "Risk-Gate: Marktlage veraltet",
}


def notes_path(state_path: str | Path) -> Path:
    path = Path(state_path)
    return path.with_name(path.stem + ".notes.jsonl")


def add_note(state_path: str | Path, text: str) -> None:
    text = text.strip()
    if not text:
        raise ValueError("Die Notiz ist leer.")
    path = notes_path(state_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps({"time": utc_now().isoformat(), "text": text}) + "\n")


def _json(path: Path) -> dict[str, Any]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _notes(state_path: Path) -> list[dict[str, str]]:
    try:
        lines = notes_path(state_path).read_text(encoding="utf-8").splitlines()
        return [json.loads(line) for line in lines if line.strip()]
    except (OSError, ValueError):
        return []


def _audit_status(path: Path) -> str:
    if not path.is_file():
        return "kein Audit-Log vorhanden"
    try:
        connection = sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro", uri=True)
        try:
            rows = connection.execute(
                "SELECT event_json FROM audit_events ORDER BY sequence"
            ).fetchall()
        finally:
            connection.close()
        events = [AuditEvent.model_validate(json.loads(row[0])) for row in rows]
    except (sqlite3.Error, ValueError):
        return "Audit-Log nicht lesbar"
    state = "Hash-Kette intakt" if verify_events(events) else "HASH-KETTE VERLETZT"
    return f"{len(events)} Einträge, {state}"


def _f(value: Any) -> float:
    try:
        result = float(value)
    except (TypeError, ValueError):
        return 0.0
    return result if result == result and abs(result) != float("inf") else 0.0


def _when(value: str | None) -> str:
    try:
        return datetime.fromisoformat(str(value).replace("Z", "+00:00")).strftime("%d.%m.%Y %H:%M")
    except ValueError:
        return "—"


def _days(trade: dict[str, Any]) -> float:
    try:
        start = datetime.fromisoformat(str(trade["entry_time"]).replace("Z", "+00:00"))
        end = datetime.fromisoformat(str(trade["exit_time"]).replace("Z", "+00:00"))
    except (KeyError, ValueError):
        return 0.0
    return (end - start).total_seconds() / 86400


def statistics(state: dict[str, Any]) -> dict[str, Any]:
    trades = state.get("closed_trades") or []
    results = [_f(t.get("realized_pnl")) for t in trades]
    wins, losses = [r for r in results if r > 0], [r for r in results if r <= 0]
    start = _f(state.get("initial_equity"))
    realized = _f(state.get("realized_pnl"))
    unrealized = _f(state.get("last_unrealized"))
    curve = state.get("equity_curve") or []
    on_risk = [
        _f(t.get("realized_pnl")) / _f(t.get("max_loss")) for t in trades if _f(t.get("max_loss"))
    ]
    return {
        "start": start,
        "equity": start + realized + unrealized,
        "realized": realized,
        "unrealized": unrealized,
        "return_pct": (realized + unrealized) / start * 100 if start else 0.0,
        "trades": len(results),
        "wins": len(wins),
        "losses": len(losses),
        "win_rate": len(wins) / len(results) * 100 if results else None,
        "avg_win": sum(wins) / len(wins) if wins else None,
        "avg_loss": sum(losses) / len(losses) if losses else None,
        "profit_factor": sum(wins) / -sum(losses) if sum(losses) < 0 else None,
        "expectancy": sum(results) / len(results) if results else None,
        "best": max(results) if results else None,
        "worst": min(results) if results else None,
        "avg_days": sum(map(_days, trades)) / len(trades) if trades else None,
        "avg_return_on_risk": sum(on_risk) / len(on_risk) * 100 if on_risk else None,
        "max_drawdown": max((_f(p.get("drawdown_pct")) for p in curve), default=0.0) * 100,
        "fees": _f(state.get("total_fees")),
        "slippage": _f(state.get("total_slippage")),
    }


def trades_csv(state: dict[str, Any]) -> str:
    """Closed trades for spreadsheets (semicolon separated, opens directly in German Excel)."""
    buffer = io.StringIO()
    writer = csv.writer(buffer, delimiter=";")
    columns = [
        "entry_time", "exit_time", "underlying", "strategy", "legs", "quantity",
        "entry_cash_flow", "exit_cash_flow", "realized_pnl", "max_loss", "exit_reason",
    ]  # fmt: skip
    writer.writerow(columns)
    for trade in state.get("closed_trades") or []:
        row = []
        for column in columns:
            value = trade.get(column)
            value = " / ".join(value) if isinstance(value, list) else value
            row.append("" if value is None else value)
        writer.writerow(row)
    return buffer.getvalue()


def _table(headers: list[str], rows: list[list[str]], message: str) -> str:
    if not rows:
        return empty(message)
    head = "".join(f"<th>{escape(h)}</th>" for h in headers)
    body = "".join(
        "<tr>" + "".join(f"<td>{escape(str(cell))}</td>" for cell in row) + "</tr>" for row in rows
    )
    return f'<div class="scroll"><table><tr>{head}</tr>{body}</table></div>'


def _usd(value: float | None) -> str:
    return "—" if value is None else f"{number(value)} USD"


def _opt(value: float | None, digits: int = 2, suffix: str = "") -> str:
    return "—" if value is None else f"{number(value, digits)}{suffix}"


def _card(title: str, value: str, tone: float | None = None) -> str:
    css = "" if not tone else (" pos" if tone > 0 else " neg")
    return (
        f'<div class="card"><span>{escape(title)}</span><b class="v{css}">{escape(value)}</b></div>'
    )


def _section(title: str, explanation: str, body: str) -> str:
    return f"<section><h2>{escape(title)}</h2><p class='hint'>{escape(explanation)}</p>{body}</section>"


def _open_position(position: dict[str, Any] | None, unrealized: float) -> str:
    if not position:
        return empty("Keine offene Position.")
    intent = position.get("intent") or {}
    legs = intent.get("legs") or []
    rows = [
        [leg.get("action"), leg.get("underlying_symbol"), leg.get("right"), leg.get("strike"),
         leg.get("expiration"), leg.get("quantity"), leg.get("limit_price")]
        for leg in legs
    ]  # fmt: skip
    credit = _f(position.get("entry_cash_flow"))
    html = (
        f"<p>Eröffnet {_when(position.get('entry_time'))} UTC · Prämie {_usd(credit)} · "
        f"maximaler Verlust {_usd(_f(intent.get('max_loss')))} · "
        f"aktuell {_usd(unrealized)} unrealisiert</p>"
    )
    html += _table(["Aktion", "Wert", "Typ", "Strike", "Verfall", "Kontrakte", "Preis"], rows, "")
    puts = {leg.get("action"): leg for leg in legs if leg.get("right") == "PUT"}
    if len(legs) == 2 and set(puts) == {"SELL", "BUY"}:
        html += payoff_chart(
            _f(puts["SELL"]["strike"]),
            _f(puts["BUY"]["strike"]),
            credit,
            _f(puts["SELL"]["quantity"]),
        )
    return html


STYLE = """
body{font:14px/1.5 system-ui,Segoe UI,Arial,sans-serif;color:#0f172a;background:#f1f5f9;margin:0}
main{max-width:980px;margin:0 auto;padding:24px}
header{border-bottom:3px solid #1d4ed8;padding-bottom:8px}h1{margin:0;font-size:26px}
section{background:#fff;border:1px solid #e2e8f0;border-radius:10px;padding:16px 20px;margin:16px 0}
h2{font-size:17px;margin:0}.hint,.meta,.empty{color:#64748b;margin:2px 0 10px}
.cards{display:grid;grid-template-columns:repeat(auto-fill,minmax(180px,1fr));gap:10px}
.card{border:1px solid #e2e8f0;border-radius:8px;padding:10px;background:#f8fafc}
.card span{display:block;color:#64748b;font-size:12px}.v{font-size:19px}
.pos{color:#15803d}.neg{color:#b91c1c}.warn{background:#fef9c3;border-color:#fde047}
svg{width:100%;height:auto;font-size:12px}.scroll{overflow-x:auto}
table{border-collapse:collapse;width:100%;font-size:13px}
th,td{border-bottom:1px solid #e2e8f0;padding:5px 8px;text-align:left;white-space:nowrap}
@media print{body{background:#fff}main{max-width:none;padding:0}section{break-inside:avoid}}
"""


def render_journal(
    settings: Settings,
    *,
    state_path: str | Path | None = None,
    audit_path: str | Path = "var/audit/paper.sqlite3",
    refresh_seconds: int | None = None,
) -> str:
    state_file = Path(state_path or settings.paper_state_path)
    state = _json(state_file)
    bot = _json(state_file.with_name(state_file.stem + ".bot.json"))
    radar = _json(Path(settings.radar_path))
    notes = _notes(state_file)
    stats = statistics(state)
    trades = state.get("closed_trades") or []
    curve = state.get("equity_curve") or []
    events = state.get("events") or []
    dates = [_when(p.get("timestamp"))[:10] for p in curve]

    parts: list[str] = []
    if not state:
        parts.append(
            _section(
                "Noch keine Paper-Session",
                "Starte `make bot-fresh` oder `make radar-fresh` und erzeuge das Journal erneut.",
                "",
            )
        )
    elif stats["trades"] < MIN_SAMPLE:
        parts.append(
            f'<section class="warn">Nur {stats["trades"]} abgeschlossene Trades. Unter '
            f"{MIN_SAMPLE} sagen Trefferquote und Erwartungswert noch nichts Verlässliches.</section>"
        )

    cards = [
        _card("Startkapital", _usd(stats["start"])),
        _card("Equity", _usd(stats["equity"]), stats["equity"] - stats["start"]),
        _card("Rendite", _opt(stats["return_pct"], 2, " %"), stats["return_pct"]),
        _card("Realisiert", _usd(stats["realized"]), stats["realized"]),
        _card("Unrealisiert", _usd(stats["unrealized"]), stats["unrealized"]),
        _card("Max. Drawdown", _opt(stats["max_drawdown"], 2, " %")),
        _card("Trades", str(stats["trades"])),
        _card("Trefferquote", _opt(stats["win_rate"], 0, " %")),
        _card("Profit-Faktor", _opt(stats["profit_factor"])),
        _card("Erwartungswert je Trade", _usd(stats["expectancy"]), stats["expectancy"]),
        _card("Ø Gewinn", _usd(stats["avg_win"])),
        _card("Ø Verlust", _usd(stats["avg_loss"])),
        _card("Bester Trade", _usd(stats["best"]), stats["best"]),
        _card("Schlechtester Trade", _usd(stats["worst"]), stats["worst"]),
        _card("Ø Haltedauer", _opt(stats["avg_days"], 1, " Tage")),
        _card("Ø Rendite auf Risiko", _opt(stats["avg_return_on_risk"], 1, " %")),
        _card("Gebühren", _usd(stats["fees"])),
        _card("Slippage", _usd(stats["slippage"])),
    ]
    parts.append(
        _section(
            "Kennzahlen", "Begriffe: docs/GLOSSAR.md.", f'<div class="cards">{"".join(cards)}</div>'
        )
    )

    parts.append(
        _section(
            "Equity-Kurve",
            "Kontowert je Entscheidung; die gestrichelte Linie ist das Startkapital.",
            line_chart(
                [_f(p.get("equity")) for p in curve],
                dates,
                label="Equity-Kurve",
                reference=stats["start"],
            ),  # fmt: skip
        )
    )
    parts.append(
        _section(
            "Drawdown",
            "Abstand zum bisherigen Höchststand in Prozent. Ab 10 % eröffnet das Risk-Gate nichts.",
            line_chart(
                [-_f(p.get("drawdown_pct")) * 100 for p in curve],
                dates,
                label="Drawdown",
                colour="#b91c1c",
                area_to=0.0,
            ),  # fmt: skip
        )
    )

    results = [_f(t.get("realized_pnl")) for t in trades]
    labels = [_when(t.get("exit_time"))[:5] for t in trades]
    cumulative = [sum(results[: i + 1]) for i in range(len(results))]
    months: Counter[str] = Counter()
    symbols: Counter[str] = Counter()
    for trade, result in zip(trades, results, strict=True):
        months[str(trade.get("exit_time", ""))[:7]] += result
        symbols[trade.get("underlying") or "unbekannt"] += result
    ordered_months = sorted(months)
    parts += [
        _section("Ergebnis je Trade", "Ein Balken pro abgeschlossenem Trade (USD).",
                 bar_chart(results, labels, label="Ergebnis je Trade")),
        _section("Kumuliertes Ergebnis", "Summe aller abgeschlossenen Trades (USD).",
                 line_chart(cumulative, labels, label="Kumuliertes Ergebnis", reference=0.0)
                 if trades else empty("Noch keine abgeschlossenen Trades.")),
        _section("Monatsergebnis", "Realisiertes Ergebnis nach Ausstiegsmonat.",
                 bar_chart([months[m] for m in ordered_months], ordered_months,
                           label="Monatsergebnis")),
        _section("Gewinner und Verlierer", "Anteil der Trades mit Gewinn.",
                 donut(stats["wins"], stats["losses"])),
        _section("Ergebnis je Wert", "Welche Basiswerte Geld gebracht oder gekostet haben.",
                 hbar_chart(sorted(symbols.items(), key=lambda i: -i[1]),
                            label="Ergebnis je Wert", signed=True, digits=2)),
        _section("Offene Position", "Das Diagramm zeigt Gewinn oder Verlust am Verfallstag.",
                 _open_position(state.get("open_position"), stats["unrealized"])),
    ]  # fmt: skip

    trade_rows = [
        [_when(t.get("entry_time")), _when(t.get("exit_time")), t.get("underlying") or "—",
         " / ".join(t.get("legs") or []) or "—", _usd(_f(t.get("entry_cash_flow"))),
         _usd(_f(t.get("exit_cash_flow"))), _usd(_f(t.get("realized_pnl"))),
         number(_days(t), 1), t.get("exit_reason") or "—"]
        for t in reversed(trades)
    ]  # fmt: skip
    parts.append(
        _section(
            "Handelsbuch",
            "Alle abgeschlossenen Trades, neueste zuerst. Zeiten in UTC.",
            _table(
                [
                    "Einstieg",
                    "Ausstieg",
                    "Wert",
                    "Legs",
                    "Prämie",
                    "Rückkauf",
                    "Ergebnis",
                    "Tage",
                    "Grund",
                ],
                trade_rows,
                "Noch keine abgeschlossenen Trades.",
            ),  # fmt: skip
        )
    )

    reasons: Counter[str] = Counter()
    for event in events:
        codes = event.get("risk_codes") or [event.get("strategy_reason") or event.get("action")]
        reasons.update(REASONS.get(code, str(code)) for code in codes)
    decision_rows = [
        [_when(e.get("timestamp")), e.get("symbol") or "—", e.get("action"),
         ", ".join(e.get("risk_codes") or []) or e.get("strategy_reason") or "—",
         str(e.get("detail", ""))[:90]]
        for e in reversed(events[-25:])
    ]  # fmt: skip
    parts.append(
        _section(
            "Entscheidungen",
            "Warum gehandelt oder nicht gehandelt wurde (alle Zyklen), darunter die letzten 25.",
            hbar_chart(reasons.most_common(10), label="Häufigste Entscheidungsgründe")
            + _table(["Zeit", "Wert", "Aktion", "Code", "Detail"], decision_rows, ""),
        )
    )

    markets = radar.get("markets") or []
    if markets:
        moves = sorted(markets, key=lambda m: -_f(m.get("change_20d_pct")))
        chosen = moves[:8] + moves[8:][-8:]
        signal_rows = [
            [m.get("symbol"), m.get("group"), m.get("trend"), ", ".join(m.get("signals") or [])]
            for m in markets
            if m.get("signals")
        ]
        parts.append(
            _section(
                "Markt-Radar",
                f"Stand {_when(radar.get('updated_at'))} UTC. Stärkste und schwächste Märkte "
                "über 20 Tage (%), darunter die aktuellen Signale.",
                hbar_chart(
                    [(m.get("symbol"), _f(m.get("change_20d_pct"))) for m in chosen],
                    label="Veränderung über 20 Tage",
                    signed=True,
                    digits=2,
                )
                + _table(["Markt", "Gruppe", "Trend", "Signale"], signal_rows, "Keine Signale."),
            )  # fmt: skip
        )

    parts.append(
        _section(
            "Notizen",
            'Eigene Einträge mit: make journal NOTE="Text"',
            _table(
                ["Zeit (UTC)", "Notiz"],
                [[_when(n.get("time")), n.get("text", "")] for n in reversed(notes)],
                "Noch keine Notizen.",
            ),
        )
    )

    kill = _json(Path(settings.kill_switch_path))
    system = [
        ["Strategie", state.get("strategy") or "—"],
        ["Broker", state.get("broker_kind") or "—"],
        ["Max. Verlust je Trade", _usd(_f(state.get("risk_budget")))],
        ["Bot-Status", bot.get("message") or "—"],
        ["Kill-Switch", "AKTIV" if kill.get("active") else "aus"],
        ["Audit-Log", _audit_status(Path(audit_path))],
        ["Version", __version__],
    ]
    parts.append(
        _section(
            "System",
            "Technischer Stand zum Zeitpunkt des Berichts.",
            _table(["Punkt", "Wert"], system, ""),
        )
    )

    refresh = f'<meta http-equiv="refresh" content="{refresh_seconds}">' if refresh_seconds else ""
    return (
        '<!doctype html><html lang="de"><head><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width,initial-scale=1">'
        f"{refresh}<title>Trading-Journal · Optinshandel1</title><style>{STYLE}</style></head>"
        "<body><main><header><h1>Trading-Journal</h1>"
        f'<div class="meta">Paper-Handel (kein echtes Geld) · erstellt '
        f"{utc_now():%d.%m.%Y %H:%M} UTC · Optinshandel1 {__version__}</div></header>"
        + "".join(parts)
        + '<p class="meta">Keine Anlageberatung. Simulierte Ergebnisse sind kein Maßstab für '
        "echte Gewinne.</p></main></body></html>"
    )


def write_journal(
    settings: Settings,
    *,
    state_path: str | Path | None = None,
    output: str | Path | None = None,
    audit_path: str | Path = "var/audit/paper.sqlite3",
) -> Path:
    target = Path(output or settings.journal_path)
    target.parent.mkdir(parents=True, exist_ok=True)
    temporary = target.with_name(target.name + ".tmp")
    temporary.write_text(
        render_journal(settings, state_path=state_path, audit_path=audit_path), encoding="utf-8"
    )
    temporary.replace(target)
    return target
