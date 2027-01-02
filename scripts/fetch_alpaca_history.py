#!/usr/bin/env python3
"""Echte historische Optionsketten von Alpaca laden und als Snapshots speichern.

Erzeugt je Symbol eine Datei ``<SYMBOL>.json`` im Format
``{"snapshots": [ ...MarketSnapshot... ]}`` plus ``manifest.json`` mit allen
Annahmen und der Abdeckung. Dieses Verzeichnis liest der Backtest direkt:

    python scripts/fetch_alpaca_history.py --symbols SPY QQQ IWM \\
        --start 2025-01-01 --end 2026-12-31 --out var/backtests/data

    python scripts/backtest_2y.py --data-dir var/backtests/data \\
        --risk-profile no-open-interest --frequency daily

Voraussetzungen:
* Alpaca-Konto mit Market-Data-Zugang (der kostenlose Basic-Plan genügt).
* Schlüssel als ``APCA_API_KEY_ID``/``APCA_API_SECRET_KEY`` **oder** als
  ``ALPACA_PAPER_API_KEY``/``ALPACA_PAPER_API_SECRET`` — in der ``.env``
  (Repo-Wurzel) oder in der Shell, oder über ``--api-key``/``--api-secret``.
  Schlüssel werden nie geloggt.

Wichtig: Bid/Ask und Open Interest sind **modelliert** bzw. nicht
punktgenau — Details im Manifest und in ``docs/BACKTEST_2Y.md``.
"""

from __future__ import annotations

import argparse
import sys
from datetime import date, timedelta
from decimal import Decimal

from app.data_layer.alpaca_history import (
    FEEDS,
    AlpacaCredentials,
    AlpacaHistoryClient,
    AlpacaHistoryError,
    ImportConfig,
    build_snapshots,
    write_manifest,
    write_snapshots,
)


def _parse_date(text: str) -> date:
    try:
        return date.fromisoformat(text)
    except ValueError as exc:
        raise argparse.ArgumentTypeError(f"kein ISO-Datum: {text}") from exc


def warn_deprecated_cli_credentials(args: argparse.Namespace, stream=None) -> None:
    """CLI-Keys landen in Prozessliste (/proc/<pid>/cmdline) und Shell-Historie."""
    if not (getattr(args, "api_key", None) or getattr(args, "api_secret", None)):
        return
    stream = stream or sys.stderr
    print(
        "WARNUNG: --api-key/--api-secret erscheinen in der Prozessliste und der "
        "Shell-Historie. Setze die Schlüssel stattdessen in der .env "
        "(APCA_API_KEY_ID/APCA_API_SECRET_KEY oder ALPACA_PAPER_API_KEY/"
        "ALPACA_PAPER_API_SECRET) oder exportiere sie in der Shell. Die Flags "
        "werden in einer künftigen Version entfernt.",
        file=stream,
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Historische Optionsketten von Alpaca laden (Backtest-Daten)."
    )
    parser.add_argument("--symbols", nargs="+", default=["SPY", "QQQ", "IWM"])
    parser.add_argument("--start", type=_parse_date, default=date(2025, 1, 1))
    parser.add_argument("--end", type=_parse_date, default=date(2026, 12, 31))
    parser.add_argument("--out", default="var/backtests/data", help="Zielverzeichnis")
    parser.add_argument("--feed", choices=FEEDS, default="indicative",
                        help="indicative (kostenlos) oder opra (Abo)")
    parser.add_argument("--open-interest", choices=("none", "current"), default="none",
                        help="none = nicht verfügbar; current = aktueller Stand als Proxy")
    parser.add_argument("--max-dte", type=int, default=105)
    parser.add_argument("--strike-window", type=float, default=0.15,
                        help="Strikes nur innerhalb ±dieses Anteils um den Basiswert")
    parser.add_argument("--min-quotes", type=int, default=20,
                        help="Tage mit weniger Quotes werden übersprungen")
    parser.add_argument("--spread-base", type=float, default=0.02,
                        help="Modellierte Spanne am Geld (Anteil des Preises)")
    parser.add_argument("--spread-slope", type=float, default=0.30,
                        help="Zuschlag je Einheit |ln(K/S)|")
    parser.add_argument("--spread-cap", type=float, default=0.25)
    parser.add_argument("--min-volume", type=int, default=0,
                        help="Kontrakte unter diesem Tagesvolumen ignorieren")
    parser.add_argument("--tail-risk-score", default="0.25",
                        help="Operator-Wert für das Risk-Gate (0..1)")
    parser.add_argument("--rate", type=float, default=0.04, help="Zins für Black-Scholes")
    parser.add_argument("--calls-per-minute", type=int, default=180,
                        help="Drosselung; Basic-Plan erlaubt 200/Minute")
    parser.add_argument("--max-contracts", type=int, default=20000)
    parser.add_argument("--api-key", help="überschreibt APCA_API_KEY_ID")
    parser.add_argument("--api-secret", help="überschreibt APCA_API_SECRET_KEY")
    parser.add_argument("--estimate", action="store_true",
                        help="nur Kontrakte und Bars zählen, keine Options-Bars laden")
    args = parser.parse_args(argv)
    warn_deprecated_cli_credentials(args)

    try:
        credentials = AlpacaCredentials.resolve(
            key_id=args.api_key, secret_key=args.api_secret
        )
    except AlpacaHistoryError as exc:
        print(f"Fehler: {exc}", file=sys.stderr)
        print(
            "Hinweis: trage APCA_API_KEY_ID/APCA_API_SECRET_KEY oder "
            "ALPACA_PAPER_API_KEY/ALPACA_PAPER_API_SECRET in .env (Repo-Wurzel) "
            "ein — oder exportiere sie in der Shell.",
            file=sys.stderr,
        )
        return 2
    print(f"Authentifizierung: {credentials.describe()}")

    client = AlpacaHistoryClient(credentials, calls_per_minute=args.calls_per_minute)
    print(f"Alpaca-Import: {', '.join(args.symbols)} | {args.start} bis {args.end} "
          f"| Feed: {args.feed} | Open Interest: {args.open_interest}")

    failures = 0
    for symbol in args.symbols:
        config = ImportConfig(
            symbol=symbol,
            start=args.start,
            end=args.end,
            feed=args.feed,
            rate=args.rate,
            max_dte=args.max_dte,
            strike_window=args.strike_window,
            min_quotes=args.min_quotes,
            spread_base=args.spread_base,
            spread_slope=args.spread_slope,
            spread_cap=args.spread_cap,
            min_volume=args.min_volume,
            tail_risk_score=Decimal(args.tail_risk_score),
            open_interest=args.open_interest,
            max_contracts=args.max_contracts,
        )
        try:
            if args.estimate:
                closes = client.stock_bars(symbol, config.start, config.end)
                contracts = client.option_contracts(
                    symbol,
                    expiration_gte=config.start,
                    expiration_lte=config.end + timedelta(days=config.max_dte + 7),
                )
                print(
                    f"{symbol}: {len(closes)} Handelstage, {len(contracts)} Kontrakte, "
                    f"≈ {max(1, len(contracts) // 100)} Options-Bar-Requests "
                    f"(ohne Pagination)"
                )
                continue
            snapshots, manifest = build_snapshots(client, config, progress=lambda m: print(f"  {m}"))
        except AlpacaHistoryError as exc:
            print(f"{symbol}: FEHLER ({exc.reason}) {exc}", file=sys.stderr)
            failures += 1
            continue
        except ValueError as exc:
            print(f"{symbol}: FEHLER ({exc})", file=sys.stderr)
            failures += 1
            continue

        path = write_snapshots(snapshots, f"{args.out}/{symbol.upper()}.json")
        write_manifest(manifest, f"{args.out}/{symbol.upper()}.manifest.json")
        complete = manifest["complete_snapshots"]
        total = manifest["snapshots"]
        print(
            f"{symbol}: {total} Snapshots ({complete} vollständig), "
            f"{manifest['quotes']} Quotes, {manifest['skipped_days_count']} Tage übersprungen "
            f"-> {path}"
        )
        if total == 0:
            print(f"{symbol}: WARNUNG keine verwertbaren Snapshots", file=sys.stderr)
        elif complete < total:
            print(
                f"{symbol}: WARNUNG {total - complete} Snapshots ohne vollständige "
                "Regime-Daten (Risk-Gate blockt diese Tage)",
                file=sys.stderr,
            )

    if failures:
        print(f"{failures} Symbol(e) fehlgeschlagen.", file=sys.stderr)
        return 1
    print()
    print("Nächster Schritt:")
    print(f"  python scripts/backtest_2y.py --data-dir {args.out} --risk-profile no-open-interest")
    print("  (--risk-profile no-open-interest lockert nur die Open-Interest-Prüfung,")
    print("   weil Alpaca kein historisches Open Interest liefert.)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
