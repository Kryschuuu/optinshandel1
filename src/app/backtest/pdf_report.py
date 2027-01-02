"""Printable PDF version of a backtest report (optional dependency).

The Markdown report stays the source of truth; this module renders the same
numbers as a page-laid-out document with a cover, a clickable table of contents,
tables, equity/relative-performance charts and links to the archived files.

``reportlab`` is optional: without it the importer and the backtest still work,
the PDF is simply skipped. Install with ``pip install -e '.[pdf]'``.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

try:  # pragma: no cover - exercised by the importorskip test
    from reportlab.lib import colors
    from reportlab.lib.enums import TA_LEFT
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
    from reportlab.lib.units import mm
    from reportlab.platypus import (
        BaseDocTemplate,
        Flowable,
        Frame,
        PageTemplate,
        Paragraph,
        Spacer,
        Table,
        TableStyle,
    )
    from reportlab.platypus.tableofcontents import TableOfContents

    REPORTLAB_AVAILABLE = True
except ImportError:  # pragma: no cover - fallback path
    REPORTLAB_AVAILABLE = False
    BaseDocTemplate = Flowable = object  # type: ignore[assignment,misc]


PDF_HINT = "PDF-Bericht braucht reportlab: pip install -e '.[pdf]'"

INK = "#1f2933"
MUTED = "#6b7280"
ACCENT = "#1d4ed8"
GOOD = "#15803d"
BAD = "#b91c1c"


class PdfUnavailable(RuntimeError):
    """Raised when reportlab is not installed."""


#: Manifest/Daten-Keys -> deutsche Beschriftung im PDF.
ASSUMPTION_LABELS = {
    "bid_ask": "Geld-Brief-Spanne",
    "implied_volatility": "Implizite Volatilität",
    "delta": "Delta",
    "vix_level": "VIX-Wert (Regime)",
    "tail_risk_score": "Tail-Risk-Score",
    "open_interest": "Open Interest",
    "earnings": "Earnings-Termine",
    "snapshots_per_symbol": "Snapshots je Symbol",
    "quotes": "Quotes",
    "api_calls": "API-Aufrufe",
}
PARAMETER_LABELS = {
    "initial_equity": "Startkapital je Lauf",
    "risk_budget": "Risk-Budget je Trade",
    "fee_per_leg": "Gebühr je Leg",
    "slippage_bps": "Slippage (bps)",
    "exit_policy": "Exit-Policy",
    "close_at_expiry_dte": "Schließen bei Restlaufzeit (Tage)",
    "max_holding_bars": "Maximale Haltezeit (Bars)",
    "risk_profile": "Risk-Profil",
    "shock_pct": "Schockanteil (Stresstest)",
}


def _styles():
    sheet = getSampleStyleSheet()
    body = ParagraphStyle(
        "body", parent=sheet["BodyText"], fontName="Helvetica", fontSize=9.5,
        leading=13.5, textColor=colors.HexColor(INK), alignment=TA_LEFT, spaceAfter=4,
    )
    return {
        "title": ParagraphStyle(
            "title", parent=body, fontName="Helvetica-Bold", fontSize=22, leading=26,
            spaceAfter=6,
        ),
        "subtitle": ParagraphStyle(
            "subtitle", parent=body, fontSize=11, leading=15, textColor=colors.HexColor(MUTED),
        ),
        "h1": ParagraphStyle(
            "h1", parent=body, fontName="Helvetica-Bold", fontSize=15, leading=19,
            spaceBefore=14, spaceAfter=6, textColor=colors.HexColor(ACCENT),
        ),
        "h2": ParagraphStyle(
            "h2", parent=body, fontName="Helvetica-Bold", fontSize=11.5, leading=15,
            spaceBefore=10, spaceAfter=4,
        ),
        "body": body,
        "small": ParagraphStyle("small", parent=body, fontSize=8, leading=10.5,
                                textColor=colors.HexColor(MUTED)),
        "cell": ParagraphStyle("cell", parent=body, fontSize=8, leading=10.5, spaceAfter=0),
        "cellnum": ParagraphStyle("cellnum", parent=body, fontSize=8, leading=10.5,
                                  alignment=2, spaceAfter=0),
        "quote": ParagraphStyle(
            "quote", parent=body, fontSize=9, leading=12.5, leftIndent=8, rightIndent=8,
            borderPadding=6, backColor=colors.HexColor("#f3f4f6"),
            borderColor=colors.HexColor("#d1d5db"), borderWidth=0.6,
        ),
    }


class LineChart(Flowable):
    """Minimal line chart drawn with canvas primitives (no image files needed)."""

    def __init__(
        self,
        values: list[float],
        *,
        title: str,
        reference: float | None = None,
        width: float = 165 * mm,
        height: float = 52 * mm,
        colour: str = ACCENT,
        fill: bool = True,
    ) -> None:
        super().__init__()
        self.values = values
        self.title = title
        self.reference = reference
        self.width = width
        self.height = height
        self.colour = colors.HexColor(colour)
        self.fill = fill

    def wrap(self, *_args):
        return self.width, self.height

    def draw(self):
        canvas = self.canv
        left, bottom = 2 * mm, 8 * mm
        plot_w = self.width - left - 4 * mm
        plot_h = self.height - bottom - 6 * mm
        canvas.saveState()
        canvas.setFont("Helvetica-Bold", 8.5)
        canvas.setFillColor(colors.HexColor(INK))
        canvas.drawString(left, self.height - 4 * mm, self.title)

        values = self.values or [0.0]
        low, high = min(values), max(values)
        if self.reference is not None:
            low, high = min(low, self.reference), max(high, self.reference)
        if high - low < 1e-9:
            high = low + 1.0

        canvas.setStrokeColor(colors.HexColor("#e5e7eb"))
        canvas.setLineWidth(0.4)
        canvas.setFont("Helvetica", 6.5)
        canvas.setFillColor(colors.HexColor(MUTED))
        for step in range(5):
            y = bottom + plot_h * step / 4
            canvas.line(left, y, left + plot_w, y)
            level = low + (high - low) * step / 4
            canvas.drawRightString(left - 1.5 * mm, y - 1.2 * mm, f"{level:,.0f}".replace(",", " "))

        def to_xy(index: int, value: float) -> tuple[float, float]:
            x = left + plot_w * (index / max(len(values) - 1, 1))
            y = bottom + plot_h * (value - low) / (high - low)
            return x, y

        if self.reference is not None:
            canvas.setStrokeColor(colors.HexColor(MUTED))
            canvas.setDash(3, 3)
            _, ref_y = to_xy(0, self.reference)
            canvas.line(left, ref_y, left + plot_w, ref_y)
            canvas.setDash()

        points = [to_xy(index, value) for index, value in enumerate(values)]
        if self.fill and len(points) > 1:
            path = canvas.beginPath()
            path.moveTo(points[0][0], bottom)
            for x, y in points:
                path.lineTo(x, y)
            path.lineTo(points[-1][0], bottom)
            path.close()
            canvas.setFillColor(self.colour)
            canvas.setFillAlpha(0.10)
            canvas.drawPath(path, stroke=0, fill=1)
            canvas.setFillAlpha(1)

        canvas.setStrokeColor(self.colour)
        canvas.setLineWidth(1.3)
        canvas.setLineJoin(1)
        path = canvas.beginPath()
        path.moveTo(*points[0])
        for point in points[1:]:
            path.lineTo(*point)
        canvas.drawPath(path, stroke=1, fill=0)

        canvas.setFont("Helvetica", 7)
        canvas.setFillColor(colors.HexColor(MUTED))
        canvas.drawString(left, 2 * mm, f"{len(values)} Punkte")
        canvas.drawRightString(left + plot_w, 2 * mm,
                               f"Spanne {high - low:,.0f}".replace(",", " "))
        canvas.restoreState()


class BarChart(Flowable):
    """Horizontal bars, e.g. net PnL per strategy (handles all-negative sets)."""

    def __init__(
        self,
        items: list[tuple[str, float]],
        *,
        title: str,
        width: float = 165 * mm,
        row_height: float = 5.4 * mm,
    ) -> None:
        super().__init__()
        self.items = items
        self.title = title
        self.width = width
        self.row_height = row_height
        self.height = 9 * mm + row_height * max(len(items), 1)

    def wrap(self, *_args):
        return self.width, self.height

    def draw(self):
        canvas = self.canv
        label_w = 42 * mm
        value_w = 20 * mm
        plot_w = max(self.width - label_w - value_w, 20 * mm)
        canvas.saveState()
        canvas.setFont("Helvetica-Bold", 8.5)
        canvas.setFillColor(colors.HexColor(INK))
        canvas.drawString(0, self.height - 4 * mm, self.title)

        values = [value for _, value in self.items] or [0.0]
        span = max(abs(min(values)), abs(max(values)), 1.0)
        mixed = min(values) < 0 < max(values)
        if mixed:
            zero_x, avail = label_w + plot_w / 2, plot_w / 2
        elif max(values) <= 0:
            zero_x, avail = label_w + plot_w, plot_w
        else:
            zero_x, avail = label_w, plot_w

        top = self.height - 7.5 * mm
        for index, (label, value) in enumerate(self.items):
            y = top - index * self.row_height
            canvas.setFont("Helvetica", 7.5)
            canvas.setFillColor(colors.HexColor(INK))
            canvas.drawString(0, y + 1.0 * mm, label[:32])
            bar_w = max((abs(value) / span) * avail, 0.6)
            canvas.setFillColor(colors.HexColor(GOOD if value >= 0 else BAD))
            if value >= 0:
                canvas.rect(zero_x, y, bar_w, self.row_height * 0.5, stroke=0, fill=1)
                text_x = zero_x + bar_w + 1.5 * mm
                canvas.drawString(text_x, y + 1.0 * mm, _money(value))
            else:
                canvas.rect(zero_x - bar_w, y, bar_w, self.row_height * 0.5, stroke=0, fill=1)
                canvas.drawRightString(zero_x - bar_w - 1.5 * mm, y + 1.0 * mm, _money(value))

        canvas.setStrokeColor(colors.HexColor("#9ca3af"))
        canvas.setLineWidth(0.5)
        canvas.line(zero_x, top - len(self.items) * self.row_height + 0.5 * mm,
                    zero_x, top + 1.5 * mm)
        canvas.restoreState()


def _plain(text: str) -> str:
    """Strip the Markdown the PDF does not render (bold markers, backticks)."""
    return text.replace("**", "").replace("`", "")


def _money(value: Any) -> str:
    """Thousands separator; small amounts keep two decimals."""
    try:
        number = float(value)
    except (TypeError, ValueError):
        return "—"
    digits = 2 if abs(number) < 1000 else 0
    return f"{number:,.{digits}f}".replace(",", "\u0000").replace(".", ",").replace("\u0000", ".")


def _count(value: Any) -> str:
    """Whole numbers for counts (trades, worlds, windows)."""
    try:
        return f"{int(float(value)):,}".replace(",", " ")
    except (TypeError, ValueError):
        return "—"


def _pct(value: Any, digits: int = 1) -> str:
    try:
        return f"{float(value) * 100:.{digits}f} %".replace(".", ",")
    except (TypeError, ValueError):
        return "—"


def _number(value: Any, digits: int = 3) -> str:
    try:
        return f"{float(value):.{digits}f}".replace(".", ",")
    except (TypeError, ValueError):
        return "—"


def _table(rows: list[list[Any]], *, widths: list[float], styles, header: bool = True) -> Table:
    data = []
    for row in rows:
        data.append([
            Paragraph(str(cell), styles["cell"] if column == 0 or not _is_number(cell)
                      else styles["cellnum"])
            for column, cell in enumerate(row)
        ])
    table = Table(data, colWidths=widths, repeatRows=1 if header else 0)
    style = [
        ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 2.5),
        ("TOPPADDING", (0, 0), (-1, -1), 2.5),
        ("LINEBELOW", (0, 0), (-1, -2), 0.3, colors.HexColor("#e5e7eb")),
    ]
    if header:
        style += [
            ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#eef2ff")),
            ("FONTNAME", (0, 0), (-1, 0), "Helvetica-Bold"),
            ("LINEBELOW", (0, 0), (-1, 0), 0.7, colors.HexColor("#c7d2fe")),
        ]
    table.setStyle(TableStyle(style))
    return table


def _is_number(value: Any) -> bool:
    try:
        float(str(value).replace(" ", "").replace("%", "").replace(",", "."))
        return True
    except (TypeError, ValueError):
        return False


class _ReportDoc(BaseDocTemplate):
    """Doc template that registers section anchors for the table of contents."""

    def __init__(self, path: str | Path, *, title: str, subject: str) -> None:
        super().__init__(
            str(path), pagesize=A4,
            leftMargin=20 * mm, rightMargin=20 * mm, topMargin=18 * mm, bottomMargin=18 * mm,
            title=title, subject=subject, author="optinshandel1",
        )
        frame = Frame(self.leftMargin, self.bottomMargin, self.width, self.height, id="body")
        self.addPageTemplates([
            PageTemplate(id="page", frames=[frame], onPage=self._decorate),
        ])
        self._title = title
        self._run_id = subject

    def _decorate(self, canvas, doc):
        canvas.saveState()
        canvas.setStrokeColor(colors.HexColor("#e5e7eb"))
        canvas.setLineWidth(0.5)
        canvas.line(20 * mm, A4[1] - 14 * mm, A4[0] - 20 * mm, A4[1] - 14 * mm)
        canvas.setFont("Helvetica", 7)
        canvas.setFillColor(colors.HexColor(MUTED))
        canvas.drawString(20 * mm, A4[1] - 12.5 * mm, "optinshandel1 · Backtest-Bericht")
        canvas.drawRightString(A4[0] - 20 * mm, A4[1] - 12.5 * mm, self._run_id)
        canvas.drawString(20 * mm, 11 * mm, "Keine Anlageberatung · Näherung, siehe Grenzen")
        canvas.drawRightString(A4[0] - 20 * mm, 11 * mm, f"Seite {doc.page}")
        canvas.restoreState()

    def afterFlowable(self, flowable):  # noqa: N802 - reportlab API
        key = getattr(flowable, "_toc_key", None)
        if not key:
            return
        self.canv.bookmarkPage(key)
        self.canv.addOutlineEntry(getattr(flowable, "_toc_text", key), key, level=0)
        self.notify("TOCEntry", (0, getattr(flowable, "_toc_text", key), self.page, key))


def _heading(text: str, key: str, styles) -> Flowable:
    paragraph = Paragraph(f'<a name="{key}"/>{text}', styles["h1"])
    paragraph._toc_key = key  # type: ignore[attr-defined] - read in afterFlowable
    paragraph._toc_text = text  # type: ignore[attr-defined] - read in afterFlowable
    return paragraph


def _link(path: Path | None, label: str, styles) -> str:
    if path is None or not path.exists():
        return f"<font color='{MUTED}'>{label} (nicht erzeugt)</font>"
    uri = path.resolve().as_uri()
    return f'<a href="{uri}" color="{ACCENT}">{label}</a><br/><font size=7 color="{MUTED}">{uri}</font>'


def render_pdf(
    report: dict[str, Any],
    path: str | Path,
    *,
    files: dict[str, Path] | None = None,
    docs_dir: Path | None = None,
) -> Path:
    """Render ``report`` to ``path`` and return it."""
    if not REPORTLAB_AVAILABLE:
        raise PdfUnavailable(PDF_HINT)

    from app.backtest.benchmark import summary_abstract

    styles = _styles()
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    run = report.get("run") or {}
    data = report.get("data") or {}
    params = report.get("parameters") or {}
    results = report.get("results") or []
    run_id = str(run.get("id") or data.get("frequency") or "backtest")

    doc = _ReportDoc(target, title="Backtest-Bericht", subject=run_id)
    story: list[Flowable] = []

    # -- Deckblatt -------------------------------------------------------
    story.append(Paragraph("Backtest-Bericht", styles["title"]))
    # Zeitstempel und Umfang getrennt, damit die lange Kennung sauber umbricht.
    stamp_part, _, scope_part = run_id.partition("_")
    story.append(Paragraph(
        'Lauf <font face="Courier" size="9"><b>'
        f"{stamp_part}</b></font> · {scope_part.replace('_', ' · ')}",
        styles["subtitle"]))
    if run.get("label"):
        story.append(Paragraph(f"Bezeichnung: {run['label']}", styles["subtitle"]))
    story.append(Paragraph(
        f"Erzeugt: {report.get('generated_at', '—')} · Datenquelle: "
        f"{'importiert' if data.get('data_source') == 'imported' else 'synthetisch'} · "
        f"Auflösung: {data.get('frequency', '—')}", styles["small"]))
    story.append(Spacer(1, 6 * mm))

    abstract = summary_abstract(report)
    body_text = []
    for line in abstract[2:]:
        if line.startswith("## "):
            continue
        if line.strip():
            body_text.append(line)
    story.append(Paragraph("Kurzfassung", styles["h1"]))
    for paragraph in body_text:
        story.append(Paragraph(_plain(paragraph), styles["quote"]))
        story.append(Spacer(1, 2 * mm))

    story.append(Spacer(1, 4 * mm))
    story.append(Paragraph("Inhalt", styles["h2"]))
    toc = TableOfContents()
    toc.levelStyles = [ParagraphStyle(
        "toc", fontName="Helvetica", fontSize=9, leading=13, textColor=colors.HexColor(INK),
        leftIndent=4,
    )]
    story.append(toc)
    story.append(Spacer(1, 3 * mm))
    story.append(Paragraph(
        "Alle Zahlen dieses PDF stehen auch maschinenlesbar im JSON desselben Laufs. "
        "Die Dateien sind unten verlinkt.", styles["small"]))

    # -- Daten und Annahmen ---------------------------------------------
    story.append(_heading("Daten und Annahmen", "daten", styles))
    story.append(Paragraph(
        "Der Bericht ist so ehrlich wie seine Daten. Diese Punkte sind <b>nicht</b> aus "
        "dem Markt gemessen, sondern gesetzt oder abgeleitet:", styles["body"]))
    assumptions = (data.get("data_assumptions") or {})
    rows = [["Feld", "Herkunft / Annahme"]]
    rows.append(["Kursdaten", "importiert (Alpaca-Schlusskurse)"
                 if data.get("data_source") == "imported" else "synthetisch erzeugt"])
    if data.get("data_dir"):
        rows.append(["Datenverzeichnis", str(data["data_dir"])])
    for key, value in assumptions.items():
        if key == "snapshots_per_symbol" and not value:
            continue
        rows.append([ASSUMPTION_LABELS.get(key, key.replace("_", " ")), str(value)])
    if not assumptions:
        rows.append(["Modell", "synthetische Ketten, Seed "
                     f"{data.get('seed')}, zwei Regime"])
    story.append(_table(rows, widths=[32 * mm, 138 * mm], styles=styles))

    story.append(Paragraph("Parameter", styles["h2"]))
    param_rows = [["Parameter", "Wert"]]
    for key in (
        "initial_equity", "risk_budget", "fee_per_leg", "slippage_bps", "exit_policy",
        "close_at_expiry_dte", "max_holding_bars", "risk_profile", "shock_pct",
    ):
        if key in params:
            label = PARAMETER_LABELS.get(key, key.replace("_", " "))
            value = params[key]
            if key in {"initial_equity", "risk_budget"}:
                value = _money(value)
            param_rows.append([label, str(value)])
    story.append(_table(param_rows, widths=[55 * mm, 115 * mm], styles=styles))

    # -- Ergebnisse ------------------------------------------------------
    story.append(_heading("Ergebnisse", "ergebnisse", styles))
    per_strategy: dict[str, float] = {}
    for entry in results:
        name = str(entry.get("strategy"))
        per_strategy[name] = per_strategy.get(name, 0.0) + float(
            entry.get("baseline", {}).get("net_pnl", 0) or 0)
    ranked = sorted(per_strategy.items(), key=lambda item: item[1], reverse=True)
    if ranked:
        story.append(BarChart(ranked, title="Summe Netto-PnL je Strategie (alle Märkte)"))
        story.append(Spacer(1, 3 * mm))

    result_rows = [["Strategie", "Markt", "Trades", "Netto", "Trefferquote", "Max DD", "DSR"]]
    for entry in results[:40]:
        baseline = entry.get("baseline") or {}
        stats = entry.get("stats") or {}
        result_rows.append([
            str(entry.get("strategy")), str(entry.get("market")),
            _count(baseline.get("total_trades")),
            _money(baseline.get("net_pnl")),
            _pct(baseline.get("win_rate")),
            _pct(baseline.get("max_drawdown_pct")),
            _number(stats.get("deflated_sharpe")),
        ])
    story.append(Paragraph("Strategie × Markt (Baseline, mit Kosten)", styles["h2"]))
    story.append(_table(result_rows, widths=[38 * mm, 18 * mm, 18 * mm, 30 * mm, 26 * mm, 20 * mm, 20 * mm],
                        styles=styles))
    if len(results) > 40:
        story.append(Paragraph(f"Nur die ersten 40 von {len(results)} Läufen.", styles["small"]))

    # Equity-Kurve des besten Laufs
    best = max(results, key=lambda entry: float(
        (entry.get("baseline") or {}).get("net_pnl", 0) or 0), default=None)
    if best and best.get("equity_curve"):
        values = [float(point["equity"]) for point in best["equity_curve"]]
        story.append(Spacer(1, 3 * mm))
        story.append(LineChart(
            values,
            title=f"Equity: {best.get('strategy')} auf {best.get('market')} "
                  f"(bester Lauf, Start {_money((best.get('baseline') or {}).get('initial_equity'))})",
            reference=float((best.get("baseline") or {}).get("initial_equity") or 0) or None,
        ))

    # -- Robustheit ------------------------------------------------------
    story.append(_heading("Robustheit", "robustheit", styles))
    pbo = (report.get("pbo") or {}).get("overall") or {}
    pbo_value = pbo.get("pbo")
    story.append(Paragraph(
        "PBO (Probability of Backtest Overfitting): "
        f"<b>{_pct(pbo_value) if pbo_value is not None else 'nicht berechenbar'}</b> — "
        "Anteil der Splits, in denen der In-Sample-Sieger out-of-sample unter dem Median "
        "landet. 0 % wäre robust, 50 % ein Münzwurf.", styles["body"]))
    mc = report.get("monte_carlo") or {}
    if mc:
        mc_rows = [["Strategie", "Welten", "Median Netto", "5 %", "95 %", "positiv"]]
        for name, block in list(mc.items())[:15]:
            net = (block or {}).get("net_pnl") or {}
            mc_rows.append([
                name, _count(block.get("runs")), _money(net.get("median")),
                _money(net.get("p05")), _money(net.get("p95")),
                _pct(net.get("share_positive")),
            ])
        story.append(Paragraph("Monte-Carlo über unabhängige Marktwelten", styles["h2"]))
        story.append(_table(mc_rows, widths=[46 * mm, 18 * mm, 30 * mm, 26 * mm, 26 * mm, 24 * mm],
                            styles=styles))
    walk = report.get("walk_forward") or {}
    if walk:
        wf_rows = [["Markt", "Strategie", "Fenster", "davon mit Trades", "positiv", "Konsistenz"]]
        for market, strategies in walk.items():
            for name, block in list((strategies or {}).items())[:12]:
                if not isinstance(block, dict):
                    continue
                wf_rows.append([
                    market, name, _count(len(block.get("windows") or [])),
                    _count(block.get("windows_with_trades")),
                    _count(block.get("positive_windows")),
                    _pct(block.get("consistency")),
                ])
        story.append(Paragraph("Walk-Forward über aufeinanderfolgende Quartale", styles["h2"]))
        story.append(_table(wf_rows, widths=[18 * mm, 40 * mm, 20 * mm, 32 * mm, 20 * mm, 30 * mm],
                            styles=styles))

    # -- Grenzen ---------------------------------------------------------
    story.append(_heading("Grenzen", "grenzen", styles))
    limits = [
        "Die Daten sind synthetisch." if data.get("data_source") != "imported" else
        "Spanne und Open Interest sind modelliert bzw. nicht verfügbar.",
        "Eine offene Campaign zur Zeit: Kapital ist nie parallel investiert.",
        "Wenige Trades ergeben breite Konfidenzintervalle — Ranking ist dann Rauschen.",
        "Der Stop-Loss greift beim vollen Maximalverlust des Intents, nicht bei einem Teil.",
        "Keine Dividenden, keine Zinsänderungen, keine Ausübungszuweisungen.",
    ]
    for limit in limits:
        story.append(Paragraph(f"• {limit}", styles["body"]))

    # -- Dateien und Links ----------------------------------------------
    story.append(_heading("Dateien und Verweise", "dateien", styles))
    files = files or {}
    story.append(Paragraph(_link(files.get("markdown"), "Bericht (Markdown)", styles), styles["body"]))
    story.append(Paragraph(_link(files.get("json"), "Rohdaten (JSON)", styles), styles["body"]))
    story.append(Paragraph(_link(files.get("csv"), "Trades (CSV)", styles), styles["body"]))
    if docs_dir is not None and docs_dir.is_dir():
        story.append(Paragraph(
            f'<a href="{(docs_dir / "BACKTEST_2Y.md").resolve().as_uri()}" color="{ACCENT}">'
            "Dokumentation: Methodik und Märkte</a> · "
            f'<a href="{(docs_dir / "ALPACA_IMPORT.md").resolve().as_uri()}" color="{ACCENT}">'
            "Dokumentation: Import echter Kurse</a>", styles["body"]))
    story.append(Spacer(1, 3 * mm))
    story.append(Paragraph(
        "Keine Anlageberatung. Der Bericht prüft Konsistenz und relative Unterschiede "
        "unter dokumentierten Annahmen; er sagt nichts über zukünftige Renditen.",
        styles["small"]))

    doc.multiBuild(story)
    return target


def write_pdf(
    report: dict[str, Any],
    path: str | Path,
    *,
    files: dict[str, Path] | None = None,
    docs_dir: Path | None = None,
) -> Path:
    """Convenience wrapper mirroring the other writers."""
    return render_pdf(report, path, files=files, docs_dir=docs_dir)


__all__ = [
    "PDF_HINT",
    "PdfUnavailable",
    "REPORTLAB_AVAILABLE",
    "render_pdf",
    "write_pdf",
]
