"""The paper bot end to end: derived inputs, small account, spread, exit, expiry, controls."""

import json
from collections import Counter
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient

from app.api.main import create_app
from app.cli import main
from app.config import Settings
from app.data_layer.enrich import black_scholes_delta, realized_volatility
from app.data_layer.expirations import select_expirations
from app.data_layer.massive import MassiveMarketDataAdapter
from app.data_layer.snapshot_builder import build_snapshot
from app.paper_bot import PaperBot, build_strategy, status_path
from app.paper_session import PaperSession
from app.schemas import OptionQuote, OptionRight
from app.vendor_transport import HttpResponse

START = datetime(2026, 3, 2, 16, 0, tzinfo=UTC)
EXPIRY = date(2026, 4, 6)  # 35 days out
CLOSES = [700 + (i % 2) for i in range(40)]  # calm market: IV well above realised


def _snapshot(as_of, prices, spot="700"):
    """Feed-like snapshot: IV but no delta, incomplete regime."""
    quotes = [
        OptionQuote(
            option_symbol=f"SPY{EXPIRY:%y%m%d}P{strike * 1000:08d}",
            underlying_symbol="SPY",
            expiration=EXPIRY,
            strike=Decimal(strike),
            right=OptionRight.PUT,
            bid=Decimal(bid),
            ask=Decimal(ask),
            iv=Decimal("0.18"),
            volume=500,
            open_interest=900,
            underlying_price=Decimal(spot),
            as_of=as_of,
            source="yahoo",
        )
        for strike, bid, ask in prices
    ]
    return build_snapshot(
        source="yahoo",
        symbol="SPY",
        underlying_ts=as_of,
        quotes=quotes,
        issues=Counter(),
        vix_level=Decimal("17"),
        vix_ts=as_of,
        vix_reason=None,
        vix_source="test",
        earnings_events=[],
    )


ENTRY = [(675, "7.00", "7.10"), (680, "8.00", "8.10"), (685, "9.00", "9.10")]
CHEAPER = [(675, "0.50", "0.55"), (680, "0.70", "0.75"), (685, "0.90", "0.95")]


class _Feed:
    def __init__(self):
        self.snapshot = None
        self.target_dte = None
        self.required_expirations: set[str] = set()

    def get_snapshot(self, symbol, as_of):
        return self.snapshot


def _bot(tmp_path, **env):
    values = {"OPTINSHANDEL_PAPER_TAIL_RISK_SCORE": "0.3", **env}
    settings = Settings(_env_file=None).model_copy(
        update={
            "paper_initial_equity": Decimal("10000"),
            "paper_risk_budget": None,
            "paper_tail_risk_score": Decimal(values["OPTINSHANDEL_PAPER_TAIL_RISK_SCORE"]),
            "kill_switch_path": str(tmp_path / "kill.json"),
        }
    )
    session = PaperSession(
        build_strategy("putspread", settings),
        initial_equity=settings.paper_initial_equity,
        risk_budget=settings.paper_risk_budget_value(settings.paper_initial_equity),
        settings=settings.model_copy(update={"broker_adapter": "sandbox"}),
    )
    feed, clock, lines = _Feed(), [START], []
    bot = PaperBot(
        session,
        feed,
        settings,
        symbol="SPY",
        history=lambda _symbol: CLOSES,
        state_path=tmp_path / "state.json",
        clock=lambda: clock[0],
        log=lines.append,
    )
    return bot, feed, clock, lines


def _cycle(bot, feed, clock, as_of, prices, **kwargs):
    clock[0] = as_of
    feed.snapshot = _snapshot(as_of, prices, **kwargs)
    return bot.run_once()


def test_small_account_opens_a_spread_and_takes_profit(tmp_path):
    bot, feed, clock, _lines = _bot(tmp_path)
    entry = _cycle(bot, feed, clock, START, ENTRY)
    assert entry.execution_status == "FILLED", entry
    position = bot.session.open_position
    assert [leg.action.value for leg in position.intent.legs] == ["SELL", "BUY"]
    assert position.intent.max_loss <= Decimal("500")  # 5 % of 10,000
    assert feed.target_dte == 35

    exit_event = _cycle(bot, feed, clock, START + timedelta(days=5), CHEAPER)
    assert exit_event.action == "exit", exit_event
    assert bot.session.trades[0].realized_pnl > 0
    assert bot.session.equity > Decimal("10000")
    assert json.loads(status_path(bot.state_path).read_text())["source"] == "yahoo"


def test_expired_position_is_settled_at_intrinsic_value(tmp_path):
    bot, feed, clock, _lines = _bot(tmp_path)
    _cycle(bot, feed, clock, START, ENTRY)
    legs = bot.session.open_position.intent.legs
    width = legs[0].strike - legs[1].strike
    credit = bot.session.open_position.entry_cash_flow
    after = datetime(2026, 4, 7, 16, 0, tzinfo=UTC)
    clock[0] = after
    # Next cycle only lists a later expiry; the spot is far below both strikes.
    later = _snapshot(after, ENTRY, spot="600")
    later.quotes[:] = [q.model_copy(update={"expiration": date(2026, 5, 15)}) for q in later.quotes]
    feed.snapshot = later
    bot.run_once()
    assert bot.session.trades[0].realized_pnl == credit - width * 100


def test_stale_data_takes_no_decision(tmp_path):
    bot, feed, clock, lines = _bot(tmp_path)
    clock[0] = START + timedelta(hours=20)
    feed.snapshot = _snapshot(START, ENTRY)
    assert bot.run_once() is None
    assert bot.session.open_position is None and "veraltet" in lines[-1]


def test_dashboard_kill_switch_stops_the_bot(tmp_path):
    bot, feed, clock, _lines = _bot(tmp_path)
    settings = Settings(_env_file=None).model_copy(
        update={
            "kill_switch_path": bot.settings.kill_switch_path,
            "audit_path": str(tmp_path / "audit.jsonl"),
        }
    )
    client = TestClient(create_app(settings))
    client.post("/api/v1/kill-switch/activate", json={"reason": "stop", "actor": "test"})
    assert "KILL_SWITCH" in " ".join(_cycle(bot, feed, clock, START, ENTRY).risk_codes)
    assert bot.session.open_position is None
    client.post(
        "/api/v1/kill-switch/reset",
        json={"reason": "ok", "actor": "test", "confirmation": "MANUAL_RESET"},
    )
    later = START + timedelta(minutes=15)
    assert _cycle(bot, feed, clock, later, ENTRY).execution_status == "FILLED"


def test_bot_refuses_to_start_without_a_tail_risk_judgement(tmp_path):
    settings = Settings(_env_file=None).model_copy(update={"paper_tail_risk_score": None})
    with pytest.raises(ValueError, match="TAIL_RISK_SCORE"):
        PaperBot(None, None, settings, symbol="SPY", history=None, state_path=tmp_path / "s")


def test_paper_demo_uses_configured_start_capital(tmp_path, monkeypatch, capsys):
    for name in ("INITIAL_EQUITY", "RISK_BUDGET", "STRATEGY"):
        monkeypatch.delenv(f"OPTINSHANDEL_PAPER_{name}")
    state = tmp_path / "state.json"
    assert main(["paper", "--state", str(state), "--audit", str(tmp_path / "a.db")]) == 0
    raw = json.loads(state.read_text())
    assert raw["initial_equity"] == "10000" and raw["open_position"]  # exit: wide demo spread


def test_delta_volatility_and_expiry_selection():
    delta = black_scholes_delta(
        spot=100, strike=100, years=1, iv=0.2, rate=0.05, right=OptionRight.CALL
    )
    assert delta == pytest.approx(0.6368, abs=1e-4)
    assert realized_volatility([100] * 30) == 0 and realized_volatility([100] * 5) is None
    days = ["2026-03-03", "2026-03-20", "2026-04-06", "2026-06-19"]
    assert select_expirations(
        days, today=date(2026, 3, 2), limit=4, target_dte=35, required={"2026-03-03"}
    ) == ["2026-04-06", "2026-03-03"]


def test_massive_market_access_separates_plan_from_open_markets():
    class Transport:
        def request(self, method, url, **_kwargs):
            if "X:BTCUSD" in url or "C:EURUSD" in url:
                return HttpResponse(200, '{"status": "OK", "results": []}')
            return HttpResponse(403, '{"status": "NOT_AUTHORIZED"}')

    adapter = MassiveMarketDataAdapter("k", transport=Transport(), sleep=lambda _s: None)
    assert adapter.market_access() == [
        ("Crypto", "open"),
        ("Currencies", "open"),
        ("Stocks", "plan"),
        ("Indices", "plan"),
    ]


def test_bundled_example_completes_a_spread_trade_with_the_default_capital(tmp_path, monkeypatch):
    for name in ("INITIAL_EQUITY", "RISK_BUDGET", "STRATEGY"):
        monkeypatch.delenv(f"OPTINSHANDEL_PAPER_{name}")
    state = tmp_path / "state.json"
    args = ["--data", "examples/my_snapshots.json", "--state", str(state)]
    assert main(["paper", *args, "--audit", str(tmp_path / "a.db")]) == 0
    assert Decimal(json.loads(state.read_text())["realized_pnl"]) > 0


def test_bot_and_replay_do_not_silently_share_a_session(tmp_path, capsys):
    state = tmp_path / "state.json"
    status_path(state).write_text("{}")
    assert main(["paper", "--state", str(state), "--audit", str(tmp_path / "a.db")]) != 0
    assert "Paper-Bot" in capsys.readouterr().err
