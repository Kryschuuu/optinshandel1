#!/usr/bin/env python3
"""2-Jahres-Backtest ausführen (synthetische oder importierte Daten).

Einfachster Aufruf (generiert Daten, läuft alle Strategien/Märkte/Varianten
und schreibt Berichte nach ``var/backtests/backtest_2y/``)::

    python scripts/backtest_2y.py

Weitere Optionen::

    python scripts/backtest_2y.py --markets SPY QQQ --strategies weekly14 playbook3535
    python scripts/backtest_2y.py --seed 7 --output-dir var/backtests/lauf2
    python scripts/backtest_2y.py --frequency weekly --seeds 1   # schneller Lauf
    python scripts/backtest_2y.py --seeds 5 --no-walk-forward    # mehr Marktwelten
    python scripts/backtest_2y.py --save-data          # Snapshots als JSON sichern
    python scripts/backtest_2y.py --data-dir var/backtests/data   # gespeicherte Daten nutzen

Die Daten sind synthetisch und illustrativ (keine echten Marktdaten, keine
Performance-Aussage). Vorgehensweise, Marktbegründung und Grenzen stehen in
``docs/BACKTEST_2Y.md``.
"""

from __future__ import annotations

import argparse
import sys
from decimal import Decimal, InvalidOperation
from pathlib import Path

from app.backtest import archive
from app.backtest.benchmark import (
    DEFAULT_FEE_PER_LEG,
    DEFAULT_INITIAL_EQUITY,
    DEFAULT_RISK_BUDGET,
    DEFAULT_SHOCK_PCT,
    DEFAULT_SLIPPAGE_BPS,
    FREQUENCIES,
    MARKETS,
    run_benchmark,
    write_reports,
)
from app.backtest.pdf_report import PDF_HINT, PdfUnavailable, write_pdf
from app.risk_gate import RiskGate
from app.risk_gate.config import RiskConfig
from app.strategies.factory import STRATEGY_NAMES

#: ``production`` uses the unchanged defaults. ``no-open-interest`` relaxes a
#: single check because Alpaca does not serve historical open interest: without
#: it every trade would be blocked and a real-data import would look empty.
RISK_PROFILES = ("production", "no-open-interest")


def build_risk_gate(profile: str) -> RiskGate | None:
    if profile == "production":
        return None
    if profile == "no-open-interest":
        return RiskGate(RiskConfig(min_open_interest=0))
    raise ValueError(f"unknown risk profile {profile!r}")


def decimal_arg(value: str, name: str, *, minimum: Decimal) -> Decimal:
    """Validated decimal CLI value; a bad value ends the run with one clear line."""
    try:
        number = Decimal(value)
    except InvalidOperation as exc:
        raise SystemExit(f"Fehler: {name}: {value!r} ist keine Dezimalzahl") from exc
    if not number.is_finite() or number < minimum:
        raise SystemExit(
            f"Fehler: {name} muss eine endliche Zahl >= {minimum} sein ({value!r})"
        )
    return number


def main() -> int:
    parser = argparse.ArgumentParser(
        description=(
            "2-Jahres-Backtest ausführen (synthetische Benchmark-Daten oder "
            "ein importiertes Datenverzeichnis)."
        )
    )
    parser.add_argument(
        "--markets", nargs="+", default=list(MARKETS),
        help=f"Märkte (Default: {' '.join(MARKETS)})",
    )
    parser.add_argument(
        "--strategies", nargs="+", default=list(STRATEGY_NAMES),
        help="Strategien (Default: alle registrierten)",
    )
    parser.add_argument("--seed", type=int, default=42, help="RNG-Seed der Hauptwelt (Default: 42)")
    parser.add_argument(
        "--seeds", type=int, default=3,
        help="Anzahl unabhängiger Marktwelten für die Monte-Carlo-Verteilung (Default: 3)",
    )
    parser.add_argument(
        "--frequency", choices=FREQUENCIES, default="daily",
        help="Snapshot-Auflösung: daily ist realistisch für Stops/Profit-Ziele (Default)",
    )
    parser.add_argument(
        "--no-walk-forward", dest="walk_forward", action="store_false",
        help="Walk-Forward-Fenster überspringen (deutlich schneller)",
    )
    parser.add_argument(
        "--no-random-baseline", dest="random_baseline", action="store_false",
        help="Zufallseinstieg-Benchmark überspringen",
    )
    parser.add_argument(
        "--risk-profile", choices=RISK_PROFILES, default="production",
        help=(
            "production = unveränderte Defaults; no-open-interest = lockert nur "
            "die Open-Interest-Prüfung (nötig für Alpaca-Importe, die kein "
            "historisches Open Interest liefern)"
        ),
    )
    parser.add_argument("--initial-equity", default=str(DEFAULT_INITIAL_EQUITY))
    parser.add_argument("--risk-budget", default=str(DEFAULT_RISK_BUDGET))
    parser.add_argument("--fee-per-leg", default=str(DEFAULT_FEE_PER_LEG))
    parser.add_argument("--slippage-bps", default=str(DEFAULT_SLIPPAGE_BPS))
    parser.add_argument("--shock-pct", default=str(DEFAULT_SHOCK_PCT))
    parser.add_argument(
        "--output-dir", default=archive.DEFAULT_ARCHIVE_DIR,
        help=(
            "Basisverzeichnis des Archivs; jeder Lauf bekommt ein eigenes "
            f"Unterverzeichnis unter runs/ (Standard {archive.DEFAULT_ARCHIVE_DIR})"
        ),
    )
    parser.add_argument(
        "--label", default=None,
        help="Kurzname für diesen Lauf (erscheint im Verzeichnisnamen und Bericht)",
    )
    parser.add_argument(
        "--no-pdf", dest="pdf", action="store_false",
        help="PDF-Bericht überspringen (braucht reportlab)",
    )
    parser.add_argument(
        "--save-data", action="store_true",
        help="Generierte Snapshots unter var/backtests/data sichern",
    )
    parser.add_argument(
        "--data-dir",
        help=(
            "Vorher gesicherte oder importierte Snapshots nutzen statt zu generieren "
            "(z. B. aus scripts/fetch_alpaca_history.py)"
        ),
    )
    args = parser.parse_args()

    unknown_markets = [m for m in args.markets if m not in MARKETS]
    if unknown_markets and not args.data_dir:
        parser.error(f"Unbekannte Märkte: {', '.join(unknown_markets)} (bekannt: {', '.join(MARKETS)})")
    unknown_strategies = [s for s in args.strategies if s not in STRATEGY_NAMES]
    if unknown_strategies:
        parser.error(f"Unbekannte Strategien: {', '.join(unknown_strategies)}")

    markets = {symbol: MARKETS[symbol] for symbol in args.markets if symbol in MARKETS}
    if args.data_dir:
        markets = {symbol: 0.0 for symbol in args.markets}

    print(
        f"Starte 2-Jahres-Backtest: {len(markets)} Märkte x {len(args.strategies)} Strategien "
        f"x {args.seeds} Marktwelten ({args.frequency}) ..."
    )
    try:
        report = run_benchmark(
            markets=markets,
            strategies=args.strategies,
            seed=args.seed,
            seeds=args.seeds,
            frequency=args.frequency,
            walk_forward=args.walk_forward,
            include_random_baseline=args.random_baseline,
            initial_equity=decimal_arg(args.initial_equity, "--initial-equity", minimum=Decimal("0.01")),
            risk_budget=decimal_arg(args.risk_budget, "--risk-budget", minimum=Decimal("0.01")),
            fee_per_leg=decimal_arg(args.fee_per_leg, "--fee-per-leg", minimum=Decimal("0")),
            slippage_bps=decimal_arg(args.slippage_bps, "--slippage-bps", minimum=Decimal("0")),
            shock_pct=decimal_arg(args.shock_pct, "--shock-pct", minimum=Decimal("0")),
            data_dir=args.data_dir,
            save_data=args.save_data,
            risk_gate=build_risk_gate(args.risk_profile),
        )
    except FileNotFoundError as exc:
        print(f"Fehler: {exc}", file=sys.stderr)
        if args.data_dir:
            print(
                f"Hinweis: {args.data_dir} enthält keine verwertbaren Snapshot-Dateien "
                f"(gesucht: {args.data_dir}/<SYMBOL>.json). Importiere erst Daten, z. B.:",
                file=sys.stderr,
            )
            print(
                f"  python scripts/fetch_alpaca_history.py --start 2025-01-01 "
                f"--end 2026-12-31 --out {args.data_dir}",
                file=sys.stderr,
            )
        return 1
    except ValueError as exc:
        print(f"Fehler: {exc}", file=sys.stderr)
        return 1
    base = Path(args.output_dir)
    run_id = archive.run_identity(report, label=args.label)
    run_dir = archive.create_run_dir(base, run_id)
    report["run"] = {"id": run_dir.name, "label": args.label, "dir": str(run_dir)}
    paths = write_reports(report, run_dir)

    pdf_path: Path | None = None
    if args.pdf:
        try:
            pdf_path = write_pdf(
                report,
                run_dir / "summary.pdf",
                files={
                    "markdown": paths["markdown"],
                    "json": paths["json"],
                    "csv": paths["trades_csv"],
                },
                docs_dir=Path(__file__).resolve().parents[1] / "docs",
            )
            paths["pdf"] = pdf_path
        except PdfUnavailable as exc:
            print(f"Hinweis: {exc}")
    index_paths = archive.write_index(
        base, docs_dir=Path(__file__).resolve().parents[1] / "docs"
    )

    total_trades = sum(r["baseline"]["total_trades"] for r in report["results"])
    pbo = report.get("pbo", {}).get("overall", {}).get("pbo")
    print(f"Fertig: {total_trades} Baseline-Trades über {len(report['results'])} Läufe.")
    if args.risk_profile != "production":
        print(
            f"Hinweis: Risk-Profil '{args.risk_profile}' — die Open-Interest-Prüfung "
            "ist deaktiviert (kein historisches OI verfügbar)."
        )
    if pbo is not None:
        print(f"Overfitting-Risiko (PBO): {pbo * 100:.1f} %")
    print(f"Lauf:               {run_dir.name}")
    print(f"Bericht (Markdown): {paths['markdown']}")
    if pdf_path is not None:
        print(f"Bericht (PDF):      {pdf_path}")
    else:
        print(f"Bericht (PDF):      übersprungen — {PDF_HINT}")
    print(f"Bericht (JSON):     {paths['json']}")
    print(f"Trades (CSV):       {paths['trades_csv']}")
    print(f"Equity-Kurven:      {len(paths['equity_svgs'])} SVG-Dateien in {run_dir}")
    print(f"Übersicht aller Läufe: {index_paths['markdown']}")
    if report["data"].get("data_source") == "imported":
        print(
            f"Hinweis: importierte Kurse aus {args.data_dir} — Spanne und Open Interest "
            "sind modelliert/nicht vorhanden, daher keine reine Performance-Aussage "
            "(docs/ALPACA_IMPORT.md)."
        )
    else:
        print("Hinweis: synthetische Daten — keine Performance-Aussage (docs/BACKTEST_2Y.md).")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
