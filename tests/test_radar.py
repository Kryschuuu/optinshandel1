"""Market radar: signals, provider fallback, multi-ETF scan, one paper position."""

from datetime import date, timedelta
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient
from test_paper_bot import CHEAPER, ENTRY, START, _bot, _snapshot

from app.api.main import create_app
from app.config import Settings
from app.data_layer.base import SourceUnavailableError
from app.market_watch import FOREX, STOCKS, BarSource, analyse, watch
from app.radar import Radar, option_symbols


def _bars(closes):
    return [(date(2026, 1, 1) + timedelta(days=i), float(v)) for i, v in enumerate(closes)]


RISING = _bars(range(100, 160))


def test_signals_and_trend():
    row = analyse(RISING)
    assert row["trend"] == "aufwärts" and row["rsi"] == 100
    assert {"Ausbruch 20-Tage-Hoch", "überkauft (RSI)"} <= set(row["signals"])
    calm = analyse(_bars([100 + i % 2 for i in range(60)]))
    assert calm["trend"] == "seitwärts" and calm["signals"] == []
    with pytest.raises(SourceUnavailableError):
        analyse(RISING[:30])


def test_massive_is_only_a_paced_fallback_for_forex_and_crypto():
    def yahoo(_ticker):
        raise SourceUnavailableError("down", reason="yahoo_down")

    asked, pauses = [], []

    def massive(ticker, _start, _end):
        asked.append(ticker)
        return RISING

    source = BarSource(yahoo, massive, sleep=pauses.append)
    rows, errors = watch({FOREX: ["EURUSD", "GBPUSD"], STOCKS: ["AAPL"]}, source)
    assert asked == ["C:EURUSD", "C:GBPUSD"] and pauses == [12.5]
    assert len(rows) == 2 and errors == ["AAPL: yahoo_down"]


def _radar(tmp_path, **kwargs):
    bot, feed, clock, _lines = _bot(tmp_path)
    prices = {"SPY": ENTRY, "QQQ": ENTRY}

    def get_snapshot(symbol, _as_of):
        if symbol not in prices:
            raise SourceUnavailableError("none", reason="no_data")
        snapshot = _snapshot(clock[0], prices[symbol])
        quotes = [q.model_copy(update={"underlying_symbol": symbol}) for q in snapshot.quotes]
        regime = snapshot.regime.model_copy(update={"symbol": symbol})
        return snapshot.model_copy(update={"symbol": symbol, "quotes": quotes, "regime": regime})

    feed.get_snapshot = get_snapshot
    settings = bot.settings.model_copy(
        update={"radar_option_symbols": "SPY,QQQ,IWM", "radar_path": str(tmp_path / "r.json")}
    )
    source = BarSource(lambda _ticker: RISING)
    radar = Radar(settings, source, bot, log=lambda _line: None, **kwargs)
    return radar, bot, clock, prices


def test_radar_opens_one_position_and_follows_its_symbol(tmp_path):
    radar, bot, clock, prices = _radar(tmp_path)
    report = radar.run_once()
    by_symbol = {row["symbol"]: row for row in report["options"]}
    assert by_symbol["SPY"]["status"] == by_symbol["QQQ"]["status"] == "Kandidat"
    assert by_symbol["IWM"]["status"] == "Fehler: no_data"
    held = bot.session.active_symbol
    assert held == report["options"][0]["symbol"]

    # The plain bot, configured for SPY, must keep following the radar's position.
    bot.symbol = "SPY" if held == "QQQ" else "QQQ"
    clock[0] = START + timedelta(days=5)
    prices[held] = CHEAPER
    assert bot.run_once().action == "exit"
    assert Decimal(bot.session.equity) > Decimal("10000")

    settings = Settings(_env_file=None).model_copy(
        update={"radar_path": str(radar.report_path), "audit_path": str(tmp_path / "a.jsonl")}
    )
    payload = TestClient(create_app(settings)).get("/api/v1/radar").json()
    assert payload["status"] == "ok" and payload["markets"]


def test_watch_only_never_trades(tmp_path):
    radar, bot, _clock, _prices = _radar(tmp_path, trade=False)
    assert radar.run_once()["trade"] == "Nur Beobachtung."
    assert bot.session.open_position is None and not bot.state_path.exists()


def test_single_stocks_cannot_be_traded():
    settings = Settings(_env_file=None).model_copy(update={"radar_option_symbols": "SPY,AAPL"})
    with pytest.raises(ValueError, match="AAPL"):
        option_symbols(settings)
