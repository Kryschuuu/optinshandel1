"""Continuous paper trading: fetch, derive inputs, one session step, save, sleep."""

from __future__ import annotations

import json
import time
from collections.abc import Callable
from datetime import date, datetime, timedelta
from decimal import Decimal
from pathlib import Path

from app.config import Settings
from app.data_layer.base import MarketDataAdapter, SourceUnavailableError
from app.data_layer.enrich import enrich_snapshot
from app.journal import write_journal
from app.kill_switch_file import sync_kill_switch
from app.paper_session import PaperSession, PaperSessionEvent
from app.schemas import MarketSnapshot
from app.strategies.base import Strategy
from app.strategies.factory import create_strategy
from app.utils import utc_now


def build_strategy(name: str, settings: Settings) -> Strategy:
    strategy = create_strategy(name)
    if strategy.name == "putspread":
        strategy.width = settings.paper_spread_width  # type: ignore[attr-defined]
    return strategy


def status_path(state_path: str | Path) -> Path:
    path = Path(state_path)
    return path.with_name(path.stem + ".bot.json")


class PaperBot:
    def __init__(
        self,
        session: PaperSession,
        adapter: MarketDataAdapter,
        settings: Settings,
        *,
        symbol: str,
        history: Callable[[str], list[float]],
        state_path: str | Path,
        clock: Callable[[], datetime] = utc_now,
        log: Callable[[str], None] = print,
    ) -> None:
        if settings.paper_tail_risk_score is None:
            raise ValueError(
                "OPTINSHANDEL_PAPER_TAIL_RISK_SCORE fehlt (0 bis 1, z. B. 0.30). Das ist deine "
                "Einschätzung des Extremrisikos; über 0.80 wird nicht eröffnet. Keine "
                "Datenquelle liefert den Wert, deshalb handelt der Bot ohne ihn nicht."
            )
        self.session = session
        self.adapter = adapter
        self.settings = settings
        self.symbol = symbol
        self.history = history
        self.state_path = Path(state_path)
        self.clock = clock
        self.log = log
        self._closes: dict[tuple[str, date], list[float]] = {}

    def mark_started(self) -> None:
        self._status("Neue Session, noch keine Entscheidung.", None)

    def _history(self, symbol: str) -> list[float] | None:
        if self.settings.paper_iv_hv_ratio is not None:
            return None
        key = (symbol, self.clock().date())
        if key not in self._closes:
            self._closes[key] = self.history(symbol)
        return self._closes[key]

    def _fetch(self, symbol: str):
        position = self.session.open_position
        required = set()
        if position and position.intent.legs[0].underlying_symbol == symbol:
            required = {leg.expiration.isoformat() for leg in position.intent.legs}
        configure = getattr(self.adapter, "configure_chain", None)
        if configure is not None:
            configure(target_dte=self.settings.paper_target_dte, required=required)
        elif hasattr(self.adapter, "target_dte"):
            self.adapter.target_dte = self.settings.paper_target_dte
            self.adapter.required_expirations = required
        snapshot = self.adapter.get_snapshot(symbol, self.clock())
        if snapshot is None:
            raise SourceUnavailableError("Keine Daten", reason="no_data")
        return snapshot

    def prepare(self, symbol: str) -> tuple[MarketSnapshot | None, str | None]:
        """Fetch and enrich one symbol. ``(None, reason)`` if the data are stale."""
        snapshot = self._fetch(symbol)
        newest = max((quote.as_of for quote in snapshot.quotes), default=snapshot.as_of)
        if self.clock() - newest > timedelta(seconds=self.settings.paper_max_data_age_seconds):
            return None, (
                f"Markt geschlossen oder Daten veraltet (Stand {newest:%d.%m. %H:%M} UTC); "
                "keine Entscheidung."
            )
        return enrich_snapshot(
            snapshot,
            closes=self._history(symbol),
            tail_risk_score=self.settings.paper_tail_risk_score or Decimal("0"),
            target_dte=self.settings.paper_target_dte,
            risk_free_rate=self.settings.paper_risk_free_rate,
            iv_hv_override=self.settings.paper_iv_hv_ratio,
        ), None

    def apply(self, snapshot: MarketSnapshot) -> PaperSessionEvent:
        """One account step on a prepared snapshot, persisted."""
        sync_kill_switch(self.settings.kill_switch_path, self.session.risk_gate.kill_switch)
        self.symbol = snapshot.symbol
        event = self.session.step(snapshot)
        self.session.save_state(self.state_path)
        codes = f" [{', '.join(event.risk_codes)}]" if event.risk_codes else ""
        self._status(
            f"{event.action}/{event.strategy_reason or '-'}{codes} | IV/HV "
            f"{snapshot.regime.iv_20d_hv_ratio} | VIX {snapshot.regime.vix_level} | Equity "
            f"{self.session.equity:.2f}",
            snapshot.source,
        )
        self._write_journal()
        return event

    def _write_journal(self) -> None:
        if not self.settings.journal_auto:
            return
        try:
            write_journal(self.settings, state_path=self.state_path)
        except Exception as exc:  # noqa: BLE001 - a report must never stop the bot
            self.log(f"Journal konnte nicht geschrieben werden: {exc}")

    def note(self, message: str) -> None:
        """Status line for the dashboard without an account step."""
        self._status(message, None)

    def run_once(self) -> PaperSessionEvent | None:
        """One cycle. Returns ``None`` when no decision was taken (stale or no data)."""
        # An open position decides the symbol (the radar may have opened another one).
        symbol = self.session.active_symbol or self.symbol
        self.symbol = symbol
        snapshot, problem = self.prepare(symbol)
        if snapshot is None:
            self._status(problem or "Keine Daten", None)
            return None
        return self.apply(snapshot)

    def _status(self, message: str, source: str | None) -> None:
        now = self.clock()
        self.log(f"{now:%Y-%m-%d %H:%M:%S} UTC [{source or '-'}] {message}")
        path = status_path(self.state_path)
        path.parent.mkdir(parents=True, exist_ok=True)
        payload = {
            "updated_at": now.isoformat(),
            "symbol": self.symbol,
            "source": source,
            "message": message,
            "interval_seconds": self.settings.paper_interval_seconds,
        }
        path.write_text(json.dumps(payload), encoding="utf-8")

    def run(self, *, once: bool = False, sleep: Callable[[float], None] = time.sleep) -> None:
        while True:
            try:
                self.run_once()
            except Exception as exc:
                # A vendor or broker hiccup must not end an unattended bot.
                if once:
                    raise
                self._status(f"Fehler, neuer Versuch im nächsten Zyklus: {exc}", None)
            if once:
                return
            sleep(self.settings.paper_interval_seconds)
