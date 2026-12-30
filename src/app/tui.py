"""Terminal UI for driving a paper session snapshot by snapshot.

Requires the optional ``textual`` dependency (``pip install -e '.[tui]'``).
The UI steps through the provided snapshots, shows every strategy/risk/broker
decision, the open position with mark-to-market, closed trades and equity,
and can toggle the global kill switch of the session's risk gate.
"""
from __future__ import annotations

from datetime import datetime
from decimal import Decimal

from textual.app import App, ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal
from textual.widgets import Button, DataTable, Footer, Header, Static

from app.audit_monitor.memory import MemoryAuditLog
from app.paper_session import PaperSession
from app.schemas import MarketSnapshot
from app.strategies.base import Strategy


def _fmt(value: Decimal) -> str:
    return f"{value:,.2f}"


def _fmt_time(value: datetime) -> str:
    return value.strftime("%Y-%m-%d %H:%M")


class PaperTuiApp(App):
    """Step, play, reset and kill-switch a :class:`PaperSession` from the terminal."""

    TITLE = "Optinshandel1 · Paper Session"
    SUB_TITLE = "sandbox broker · fills at limit · no fees/slippage modelled"
    BINDINGS = [
        Binding("s", "step", "Step"),
        Binding("p", "play_pause", "Play/Pause"),
        Binding("r", "reset", "Reset"),
        Binding("k", "kill_switch", "Kill-Switch"),
        Binding("q", "quit", "Quit"),
    ]
    CSS = """
    #summary { height: 4; padding: 1 2; background: $boost; }
    #controls { height: 3; padding: 0 1; }
    #controls Button { margin-right: 1; }
    DataTable { height: 1fr; }
    """

    def __init__(
        self,
        strategy: Strategy,
        snapshots: list[MarketSnapshot],
        *,
        initial_equity: Decimal = Decimal("1000000"),
        risk_budget: Decimal = Decimal("20000"),
        base_quantity: Decimal = Decimal("1"),
        autoplay_interval: float = 0.8,
    ) -> None:
        super().__init__()
        self._strategy = strategy
        self._snapshots = sorted(snapshots, key=lambda item: item.as_of)
        self._initial_equity = initial_equity
        self._risk_budget = risk_budget
        self._base_quantity = base_quantity
        self.autoplay_interval = autoplay_interval
        self.session = self._new_session()
        self.processed = 0
        self.playing = False
        self._reset_confirm_pending = False

    def _new_session(self) -> PaperSession:
        return PaperSession(
            self._strategy,
            initial_equity=self._initial_equity,
            risk_budget=self._risk_budget,
            base_quantity=self._base_quantity,
            audit_log=MemoryAuditLog(),
        )

    # ------------------------------------------------------------------ layout
    def compose(self) -> ComposeResult:
        yield Header()
        yield Static("…", id="summary")
        with Horizontal(id="controls"):
            yield Button("Step (s)", id="step")
            yield Button("Play/Pause (p)", id="play_pause")
            yield Button("Reset (r)", id="reset")
            yield Button("Kill-Switch (k)", id="kill_switch")
        yield DataTable(id="events")
        yield DataTable(id="positions")
        yield DataTable(id="trades")
        yield Footer()

    def on_mount(self) -> None:
        events = self.query_one("#events", DataTable)
        events.add_columns("Zeit", "Aktion", "Strategie/Risk/Status", "Detail")
        positions = self.query_one("#positions", DataTable)
        positions.add_columns("Intent", "Legs", "Entry CF", "Unrealized", "Marks", "Ziel")
        trades = self.query_one("#trades", DataTable)
        trades.add_columns("Exit", "Entry CF", "Exit CF", "Realized P&L")
        self.set_interval(self.autoplay_interval, self._tick)
        self._refresh()

    # ------------------------------------------------------------------ actions
    def action_step(self) -> None:
        self._reset_confirm_pending = False
        if self.processed >= len(self._snapshots):
            self.notify("Keine weiteren Snapshots.", severity="information")
            return
        self.session.step(self._snapshots[self.processed])
        self.processed += 1
        if self.processed >= len(self._snapshots):
            self.playing = False
            self.notify("Session beendet: alle Snapshots verarbeitet.", severity="information")
        self._refresh()

    def action_play_pause(self) -> None:
        self._reset_confirm_pending = False
        if self.processed >= len(self._snapshots):
            self.notify("Keine weiteren Snapshots.", severity="information")
            return
        self.playing = not self.playing
        self._refresh()

    def action_reset(self) -> None:
        # Two-step confirmation: the first press only arms the reset.  A session
        # reset discards open positions and history, so it must never happen on
        # a single accidental keypress, and it is written to the audit log.
        if not self._reset_confirm_pending:
            self._reset_confirm_pending = True
            self.notify(
                "Reset bestätigen: r erneut drücken (Session wird komplett verworfen).",
                severity="warning",
            )
            return
        self._reset_confirm_pending = False
        self.session.execution_engine.audit_log.append(
            "session.manual_reset",
            {
                "processed_snapshots": self.processed,
                "had_open_position": self.session.open_position is not None,
            },
            actor="tui",
        )
        self.session = self._new_session()
        self.processed = 0
        self.playing = False
        self._refresh()
        self.notify("Session zurückgesetzt.", severity="information")

    def action_kill_switch(self) -> None:
        kill_switch = self.session.risk_gate.kill_switch
        audit_log = self.session.execution_engine.audit_log
        if kill_switch.active:
            kill_switch.reset(actor="tui", confirmation="MANUAL_RESET")
            audit_log.append(
                "kill_switch.reset", {"actor": "tui", "confirmation": "MANUAL_RESET"}, actor="tui"
            )
            self.notify("Kill-Switch zurückgesetzt.", severity="warning")
        else:
            kill_switch.activate("Activated from TUI", actor="tui")
            audit_log.append(
                "kill_switch.activated", {"reason": "Activated from TUI", "actor": "tui"}, actor="tui"
            )
            self.notify("Kill-Switch AKTIV — neue Entries werden blockiert.", severity="error")
        self._refresh()

    def on_button_pressed(self, event: Button.Pressed) -> None:
        action = {
            "step": self.action_step,
            "play_pause": self.action_play_pause,
            "reset": self.action_reset,
            "kill_switch": self.action_kill_switch,
        }.get(event.button.id or "")
        if action is not None:
            action()

    def _tick(self) -> None:
        if self.playing and self.processed < len(self._snapshots):
            self.action_step()

    # ------------------------------------------------------------------ refresh
    def _refresh(self) -> None:
        report = self.session.report()
        kill = report.metadata.get("kill_switch_active", False)
        total = len(self._snapshots)
        state = "▶ läuft" if self.playing else "❚❚ pausiert"
        self.query_one("#summary", Static).update(
            f"Strategie: {report.strategy} · Modus: PAPER (Sandbox-Broker)\n"
            f"Snapshots: {self.processed}/{total} · {state} · Kill-Switch: "
            f"{'AKTIV' if kill else 'aus'}\n"
            f"Equity: {_fmt(report.equity)} · Realisiert: {_fmt(report.realized_pnl)} · "
            f"Unrealisiert: {_fmt(report.unrealized_pnl)} · Cash: {_fmt(report.cash)} · "
            f"Offen: {len(report.open_positions)} · Trades: {len(report.trades)}"
        )

        events = self.query_one("#events", DataTable)
        events.clear()
        for event in report.events[-100:]:
            status = event.execution_status or event.strategy_reason or "—"
            codes = f" [{','.join(event.risk_codes)}]" if event.risk_codes else ""
            events.add_row(
                _fmt_time(event.timestamp),
                event.action,
                f"{status}{codes}",
                event.detail[:110],
            )

        positions = self.query_one("#positions", DataTable)
        positions.clear()
        for view in report.open_positions:
            target = (
                f"{view.profit_target_pct * 100:.0f}%"
                if view.profit_target_pct is not None
                else "—"
            )
            positions.add_row(
                view.intent_id[:26],
                ", ".join(view.legs)[:60],
                _fmt(view.entry_cash_flow),
                _fmt(view.unrealized_pnl),
                "ok" if view.marks_complete else "fehlend",
                target,
            )

        trades = self.query_one("#trades", DataTable)
        trades.clear()
        for trade in report.trades:
            trades.add_row(
                _fmt_time(trade.exit_time),
                _fmt(trade.entry_cash_flow),
                _fmt(trade.exit_cash_flow),
                _fmt(trade.realized_pnl),
            )


def run_paper_tui(
    strategy: Strategy,
    snapshots: list[MarketSnapshot],
    *,
    initial_equity: Decimal = Decimal("1000000"),
    risk_budget: Decimal = Decimal("20000"),
    base_quantity: Decimal = Decimal("1"),
    autoplay_interval: float = 0.8,
) -> None:
    if autoplay_interval <= 0:
        raise ValueError("--interval must be positive")
    app = PaperTuiApp(
        strategy,
        snapshots,
        initial_equity=initial_equity,
        risk_budget=risk_budget,
        base_quantity=base_quantity,
        autoplay_interval=autoplay_interval,
    )
    app.run()
