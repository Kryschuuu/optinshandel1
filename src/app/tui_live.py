"""Terminal monitor for the running paper bot or radar (read-only except kill switch)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from textual.app import App, ComposeResult
from textual.binding import Binding
from textual.widgets import DataTable, Footer, Header, Static, TabbedContent, TabPane

from app.config import Settings
from app.journal import statistics, write_journal
from app.kill_switch_file import sync_kill_switch, write_kill_switch
from app.risk_gate import KillSwitch


def _read(path: Path) -> dict[str, Any]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


TABLES = {
    "events": ("Zeit (UTC)", "Wert", "Aktion", "Grund", "Detail"),
    "trades": ("Ausstieg (UTC)", "Wert", "Ergebnis USD", "Grund"),
    "position": ("Aktion", "Wert", "Typ", "Strike", "Verfall", "Kontrakte"),
    "markets": ("Markt", "Kurs", "1 Tag %", "20 Tage %", "Trend", "Signale"),
    "options": ("ETF", "Status", "Strikes", "Verfall", "Prämie", "Max. Verlust"),
}
TITLES = {
    "position": "Position",
    "events": "Entscheidungen",
    "trades": "Trades",
    "markets": "Märkte",
    "options": "Options-Scan",
}


class LiveMonitorApp(App):
    TITLE = "Optinshandel1 · Live-Monitor (Paper)"
    BINDINGS = [
        Binding("r", "reload", "Neu laden"),
        Binding("j", "journal", "Journal schreiben"),
        Binding("k", "kill_switch", "Kill-Switch"),
        Binding("q", "quit", "Beenden"),
    ]
    CSS = "#summary { height: 5; padding: 0 2; background: $boost; }"

    def __init__(self, settings: Settings, *, refresh_seconds: float = 5.0) -> None:
        super().__init__()
        self.settings = settings
        self.refresh_seconds = refresh_seconds
        self.state_path = Path(settings.paper_state_path)
        self._kill_confirm = False

    def compose(self) -> ComposeResult:
        yield Header()
        yield Static("…", id="summary")
        with TabbedContent():
            for name, title in TITLES.items():
                with TabPane(title):
                    yield DataTable(id=name)
        yield Footer()

    def on_mount(self) -> None:
        for name, columns in TABLES.items():
            self.query_one(f"#{name}", DataTable).add_columns(*columns)
        self.set_interval(self.refresh_seconds, self.action_reload)
        self.action_reload()

    def _fill(self, name: str, rows: list[list[Any]]) -> None:
        table = self.query_one(f"#{name}", DataTable)
        table.clear()
        for row in rows:
            table.add_row(*[str("—" if cell is None else cell) for cell in row])

    def _kill_active(self) -> bool:
        switch = KillSwitch()
        sync_kill_switch(self.settings.kill_switch_path, switch)
        return switch.active

    def action_reload(self) -> None:
        state = _read(self.state_path)
        bot = _read(self.state_path.with_name(self.state_path.stem + ".bot.json"))
        radar = _read(Path(self.settings.radar_path))
        stats = statistics(state)
        kill = "AKTIV" if self._kill_active() else "aus"
        head = (
            f"Equity {stats['equity']:,.2f} USD (Start {stats['start']:,.2f}) · realisiert "
            f"{stats['realized']:,.2f} · unrealisiert {stats['unrealized']:,.2f} · Trades "
            f"{stats['trades']} · Kill-Switch {kill}\n"
            if state
            else f"Noch keine Session. Start: make bot-fresh oder make radar-fresh · Kill-Switch {kill}\n"
        )
        head += f"Bot: {bot.get('updated_at', '—')[:16].replace('T', ' ')} {bot.get('message', 'läuft nicht')}\n"
        head += f"Radar: {radar.get('trade', 'kein Lauf')}"
        self.query_one("#summary", Static).update(head)
        position = (state.get("open_position") or {}).get("intent") or {}
        self._fill(
            "position",
            [[leg.get(k) for k in ("action", "underlying_symbol", "right", "strike",
                                   "expiration", "quantity")]
             for leg in position.get("legs", [])],
        )  # fmt: skip
        self._fill(
            "events",
            [[str(e.get("timestamp", ""))[:16].replace("T", " "), e.get("symbol"), e.get("action"),
              ",".join(e.get("risk_codes") or []) or e.get("strategy_reason"),
              str(e.get("detail", ""))[:80]]
             for e in reversed((state.get("events") or [])[-100:])],
        )  # fmt: skip
        self._fill(
            "trades",
            [[str(t.get("exit_time", ""))[:16].replace("T", " "), t.get("underlying"),
              t.get("realized_pnl"), t.get("exit_reason")]
             for t in reversed(state.get("closed_trades") or [])],
        )  # fmt: skip
        self._fill(
            "markets",
            [[m.get("symbol"), m.get("price"), m.get("change_1d_pct"), m.get("change_20d_pct"),
              m.get("trend"), ", ".join(m.get("signals") or [])]
             for m in radar.get("markets") or []],
        )  # fmt: skip
        self._fill(
            "options",
            [[o.get("symbol"), o.get("status"), o.get("strikes"), o.get("expiry"),
              o.get("credit"), o.get("max_loss")]
             for o in radar.get("options") or []],
        )  # fmt: skip

    def action_journal(self) -> None:
        path = write_journal(self.settings, state_path=self.state_path)
        self.notify(f"Journal: {path.resolve()}")

    def action_kill_switch(self) -> None:
        """Press twice; stops (or releases) the bot through the shared kill-switch file."""
        if not self._kill_confirm:
            self._kill_confirm = True
            self.notify("Zum Umschalten des Kill-Switch k erneut drücken.", severity="warning")
            self.set_timer(5, lambda: setattr(self, "_kill_confirm", False))
            return
        self._kill_confirm = False
        switch = KillSwitch()
        sync_kill_switch(self.settings.kill_switch_path, switch)
        if switch.active:
            snapshot = switch.reset(actor="tui-live", confirmation="MANUAL_RESET")
        else:
            snapshot = switch.activate("Activated from live TUI", actor="tui-live")
        write_kill_switch(self.settings.kill_switch_path, snapshot)
        self.action_reload()
