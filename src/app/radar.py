"""Market radar: watch many markets, scan several ETFs for put spreads, paper-trade one.

One position at a time. While a position is open the radar follows that symbol; when the
account is flat it opens the best candidate that passes the same strategy and risk gate as
the ``bot`` command.
"""

from __future__ import annotations

import json
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

from app.config import Settings
from app.market_watch import CRYPTO, FOREX, INDICES, STOCKS, BarSource, watch
from app.paper_bot import PaperBot
from app.paper_session import PaperSession
from app.utils import utc_now

# Option trading is limited to ETFs: the free feeds deliver no earnings dates, so the
# earnings block of the risk gate could not protect a single-stock position.
OPTION_ETFS = frozenset(
    "SPY QQQ IWM DIA GLD SLV TLT HYG EEM EFA XLE XLF XLI XLK XLP XLU XLV XLY SMH".split()
)


def _symbols(text: str) -> list[str]:
    return [part.strip().upper() for part in text.split(",") if part.strip()]


def watchlist(settings: Settings) -> dict[str, list[str]]:
    return {
        FOREX: _symbols(settings.radar_forex),
        CRYPTO: _symbols(settings.radar_crypto),
        STOCKS: _symbols(settings.radar_stocks),
        INDICES: _symbols(settings.radar_indices),
    }


def option_symbols(settings: Settings) -> list[str]:
    symbols = _symbols(settings.radar_option_symbols)
    unknown = [s for s in symbols if s not in OPTION_ETFS]
    if unknown:
        raise ValueError(
            f"OPTINSHANDEL_RADAR_OPTION_SYMBOLS: {', '.join(unknown)} nicht erlaubt. Möglich sind "
            f"ETFs: {', '.join(sorted(OPTION_ETFS))}. Einzelaktien nur beobachten "
            "(OPTINSHANDEL_RADAR_STOCKS)."
        )
    return symbols


class Radar:
    def __init__(
        self,
        settings: Settings,
        bars: BarSource,
        bot: PaperBot | None,
        *,
        trade: bool = True,
        report_path: str | Path | None = None,
        log: Callable[[str], None] = print,
    ) -> None:
        self.settings = settings
        self.bars = bars
        self.bot = bot
        self.trade = trade and bot is not None
        self.report_path = Path(report_path or settings.radar_path)
        self.log = log
        self.option_symbols = option_symbols(settings)

    def _trial(self, snapshot) -> tuple[str, Any]:
        """Run strategy and risk gate on a throwaway copy of the account."""
        real = self.bot.session
        trial = PaperSession(
            real.strategy,
            initial_equity=real.equity,
            risk_budget=real.risk_budget,
            settings=self.settings.model_copy(update={"broker_adapter": "sandbox"}),
        )
        event = trial.step(snapshot)
        if trial.open_position is None:
            return ", ".join(event.risk_codes) or event.strategy_reason or "kein Einstieg", None
        return "Kandidat", trial.open_position.intent

    def _scan_options(self, markets: list[dict[str, Any]]) -> tuple[list[dict], dict]:
        trends = {row["symbol"]: row["trend"] for row in markets}
        rows: list[dict[str, Any]] = []
        snapshots: dict[str, Any] = {}
        for symbol in self.option_symbols:
            row: dict[str, Any] = {"symbol": symbol, "trend": trends.get(symbol)}
            try:
                snapshot, problem = self.bot.prepare(symbol)
                if snapshot is None:
                    row["status"] = problem
                else:
                    row["status"], intent = self._trial(snapshot)
                    row["iv_hv"] = float(snapshot.regime.iv_20d_hv_ratio)
                    if intent is not None:
                        snapshots[symbol] = snapshot
                        short, long = intent.legs[0], intent.legs[1]
                        row.update(
                            strikes=f"{short.strike}/{long.strike}",
                            expiry=short.expiration.isoformat(),
                            credit=float(intent.expected_premium),
                            max_loss=float(intent.max_loss),
                        )
            except Exception as exc:  # noqa: BLE001 - one symbol must not stop the scan
                row["status"] = f"Fehler: {getattr(exc, 'reason', None) or exc}"
            rows.append(row)
        # Candidates first; a falling underlying ranks last; then the richest premium.
        rows.sort(
            key=lambda r: (
                r["status"] != "Kandidat",
                r.get("trend") == "abwärts",
                -r.get("iv_hv", 0),
            )
        )
        return rows, snapshots

    def _act(self, options: list[dict], snapshots: dict) -> str:
        session = self.bot.session
        symbol = session.active_symbol
        if symbol is None:
            best = next((r["symbol"] for r in options if r["status"] == "Kandidat"), None)
            if best is None:
                message = "Radar: kein Kandidat, Konto bleibt flach."
                self.bot.note(message)
                return message
            event = self.bot.apply(snapshots[best])
            return f"{best}: {event.action}, {event.execution_status or event.strategy_reason}"
        snapshot, problem = self.bot.prepare(symbol)
        if snapshot is None:
            self.bot.note(f"Radar: offene Position {symbol}: {problem}")
            return f"Offene Position {symbol}: {problem}"
        event = self.bot.apply(snapshot)
        return f"Offene Position {symbol}: {event.action}. {event.detail}"

    def _previous_signals(self) -> set[tuple[str, str]] | None:
        try:
            report = json.loads(self.report_path.read_text(encoding="utf-8"))
            return {(r["symbol"], s) for r in report["markets"] for s in r["signals"]}
        except (OSError, ValueError, KeyError, TypeError):
            return None

    def run_once(self) -> dict[str, Any]:
        seen = self._previous_signals()
        markets, errors = watch(watchlist(self.settings), self.bars)
        for row in markets:
            row["new_signals"] = [
                s for s in row["signals"] if seen is not None and (row["symbol"], s) not in seen
            ]
        options: list[dict] = []
        if self.bot is None:
            trade = "Options-Scan aus: OPTINSHANDEL_PAPER_TAIL_RISK_SCORE ist nicht gesetzt."
        else:
            # ETF trends are needed for ranking even if the ETF is not on a watch list.
            extra = [s for s in self.option_symbols if s not in {r["symbol"] for r in markets}]
            etf_rows, _ = watch({STOCKS: extra}, self.bars)
            options, snapshots = self._scan_options(markets + etf_rows)
            trade = self._act(options, snapshots) if self.trade else "Nur Beobachtung."
        report = {
            "updated_at": utc_now().isoformat(),
            "interval_seconds": self.settings.paper_interval_seconds,
            "trade": trade,
            "markets": markets,
            "options": options,
            "errors": errors,
        }
        self.report_path.parent.mkdir(parents=True, exist_ok=True)
        self.report_path.write_text(json.dumps(report, ensure_ascii=False), encoding="utf-8")
        self._print(report)
        return report

    def _print(self, report: dict[str, Any]) -> None:
        markets = report["markets"]
        flagged = [row for row in markets if row["signals"]]
        self.log(
            f"\n=== Radar {report['updated_at'][:16].replace('T', ' ')} UTC | "
            f"{len(markets)} Märkte, {len(flagged)} mit Signal ==="
        )
        for row in flagged:
            new = "NEU " if row["new_signals"] else "    "
            self.log(
                f"{new}{row['symbol']:10} {row['price']:>12} {row['change_1d_pct']:+6.2f}% "
                f"{row['trend']:9} {', '.join(row['signals'])}"
            )
        for row in report["options"]:
            if row["status"] == "Kandidat":
                detail = (
                    f"Put-Spread {row['strikes']} bis {row['expiry']}, Prämie {row['credit']:.0f} "
                    f"USD, max. Verlust {row['max_loss']:.0f} USD, IV/HV {row['iv_hv']:.2f}"
                )
            else:
                detail = row["status"]
            self.log(f"  Option {row['symbol']:5} {detail}")
        if report["errors"]:
            self.log(f"Nicht abrufbar: {'; '.join(report['errors'])}")
        self.log(f"Handel: {report['trade']}")

    def run(self, *, once: bool = False, sleep: Callable[[float], None] = time.sleep) -> None:
        while True:
            try:
                self.run_once()
            except Exception as exc:
                if once:
                    raise
                self.log(f"Fehler, neuer Versuch im nächsten Zyklus: {exc}")
            if once:
                return
            sleep(self.settings.paper_interval_seconds)
