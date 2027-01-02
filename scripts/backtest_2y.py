#!/usr/bin/env python3
"""2-Jahres-Backtest ausführen (synthetische Benchmark-Daten).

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
from decimal import Decimal
from pathlib import Path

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
from app.strategies.factory import STRATEGY_NAMES


def main() -> int:
    parser = argparse.ArgumentParser(
        description="2-Jahres-Backtest (synthetische Benchmark-Daten) ausführen."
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
    parser.add_argument("--initial-equity", default=str(DEFAULT_INITIAL_EQUITY))
    parser.add_argument("--risk-budget", default=str(DEFAULT_RISK_BUDGET))
    parser.add_argument("--fee-per-leg", default=str(DEFAULT_FEE_PER_LEG))
    parser.add_argument("--slippage-bps", default=str(DEFAULT_SLIPPAGE_BPS))
    parser.add_argument("--shock-pct", default=str(DEFAULT_SHOCK_PCT))
    parser.add_argument(
        "--output-dir", default="var/backtests/backtest_2y",
        help="Zielverzeichnis für die Berichte",
    )
    parser.add_argument(
        "--save-data", action="store_true",
        help="Generierte Snapshots unter var/backtests/data sichern",
    )
    parser.add_argument(
        "--data-dir",
        help="Vorher gesicherte Snapshots nutzen statt zu generieren",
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
    report = run_benchmark(
        markets=markets,
        strategies=args.strategies,
        seed=args.seed,
        seeds=args.seeds,
        frequency=args.frequency,
        walk_forward=args.walk_forward,
        include_random_baseline=args.random_baseline,
        initial_equity=Decimal(args.initial_equity),
        risk_budget=Decimal(args.risk_budget),
        fee_per_leg=Decimal(args.fee_per_leg),
        slippage_bps=Decimal(args.slippage_bps),
        shock_pct=Decimal(args.shock_pct),
        data_dir=args.data_dir,
        save_data=args.save_data,
    )
    paths = write_reports(report, Path(args.output_dir))

    total_trades = sum(r["baseline"]["total_trades"] for r in report["results"])
    pbo = report.get("pbo", {}).get("overall", {}).get("pbo")
    print(f"Fertig: {total_trades} Baseline-Trades über {len(report['results'])} Läufe.")
    if pbo is not None:
        print(f"Overfitting-Risiko (PBO): {pbo * 100:.1f} %")
    print(f"Bericht (Markdown): {paths['markdown']}")
    print(f"Bericht (JSON):     {paths['json']}")
    print(f"Trades (CSV):       {paths['trades_csv']}")
    print(f"Equity-Kurven:      {len(paths['equity_svgs'])} SVG-Dateien in {args.output_dir}")
    print("Hinweis: synthetische Daten — keine Performance-Aussage (docs/BACKTEST_2Y.md).")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
