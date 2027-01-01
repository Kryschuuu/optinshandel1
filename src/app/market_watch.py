"""Watch many markets: daily closes in, plain deterministic observations out.

Signals are observations about past prices, not trade recommendations. Forex, crypto,
indices and single stocks are watch-only: this project can only trade options.
"""

from __future__ import annotations

import time
from collections.abc import Callable, Sequence
from datetime import UTC, date, datetime, timedelta
from typing import Any

from app.data_layer.base import SourceUnavailableError
from app.data_layer.enrich import realized_volatility

Bars = list[tuple[date, float]]

FOREX, CRYPTO, STOCKS, INDICES = "Forex", "Krypto", "Aktien", "Indizes & Rohstoffe"


def yahoo_ticker(group: str, symbol: str) -> str:
    if group == FOREX:
        return f"{symbol}=X"
    if group == CRYPTO:
        return f"{symbol}-USD"
    return symbol


def massive_ticker(group: str, symbol: str) -> str | None:
    """Only Forex and crypto: they are what the free Massive plan covers."""
    if group == FOREX:
        return f"C:{symbol}"
    if group == CRYPTO:
        return f"X:{symbol}USD"
    return None


def yahoo_daily_bars(ticker: str) -> Bars:
    """One year of daily closes including the running day (the latest price)."""
    from app.data_layer.yahoo import _quiet_yfinance

    try:
        import yfinance
    except ImportError as exc:
        raise SourceUnavailableError("yfinance fehlt", reason="yahoo_not_installed") from exc
    try:
        with _quiet_yfinance():
            frame = yfinance.Ticker(ticker).history(period="1y", interval="1d")
    except Exception as exc:  # noqa: BLE001 - third-party transport errors vary
        raise SourceUnavailableError(
            "Yahoo nicht abrufbar", reason=f"yahoo_{type(exc).__name__}"
        ) from exc
    if frame is None or frame.empty:
        raise SourceUnavailableError(f"Yahoo kennt {ticker} nicht", reason="yahoo_no_history")
    return [(stamp.date(), float(value)) for stamp, value in frame["Close"].dropna().items()]


class BarSource:
    """Yahoo first; Massive (rate limited) as fallback for forex and crypto."""

    MASSIVE_PAUSE_SECONDS = 12.5  # free plan: 5 requests per minute

    def __init__(
        self,
        yahoo: Callable[[str], Bars] = yahoo_daily_bars,
        massive: Callable[[str, date, date], Bars] | None = None,
        *,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self._yahoo = yahoo
        self._massive = massive
        self._sleep = sleep
        self._massive_used = False

    def __call__(self, group: str, symbol: str) -> tuple[Bars, str]:
        try:
            return self._yahoo(yahoo_ticker(group, symbol)), "yahoo"
        except SourceUnavailableError:
            ticker = massive_ticker(group, symbol)
            if self._massive is None or ticker is None:
                raise
        if self._massive_used:
            self._sleep(self.MASSIVE_PAUSE_SECONDS)
        self._massive_used = True
        today = datetime.now(UTC).date()
        return self._massive(ticker, today - timedelta(days=365), today), "massive"


def _mean(values: Sequence[float]) -> float:
    return sum(values) / len(values)


def _rsi(closes: Sequence[float], length: int = 14) -> float:
    changes = [b - a for a, b in zip(closes[-length - 1 :], closes[-length:], strict=False)]
    gains = sum(c for c in changes if c > 0)
    losses = -sum(c for c in changes if c < 0)
    return 50.0 if gains + losses == 0 else 100 * gains / (gains + losses)


def analyse(bars: Bars) -> dict[str, Any]:
    closes = [close for _, close in bars if close > 0]
    if len(closes) < 52:
        raise SourceUnavailableError("Zu wenig Kurshistorie", reason="short_history")
    price = closes[-1]
    sma20, sma50 = _mean(closes[-20:]), _mean(closes[-50:])
    trend = "seitwärts"
    if price > sma20 > sma50:
        trend = "aufwärts"
    elif price < sma20 < sma50:
        trend = "abwärts"
    returns = [b / a - 1 for a, b in zip(closes[-22:], closes[-21:], strict=False)]
    last, before = returns[-1], returns[:-1]
    deviation = (sum((r - _mean(before)) ** 2 for r in before) / (len(before) - 1)) ** 0.5
    rsi = _rsi(closes)

    signals: list[str] = []
    if price > max(closes[-21:-1]):
        signals.append("Ausbruch 20-Tage-Hoch")
    if price < min(closes[-21:-1]):
        signals.append("Ausbruch 20-Tage-Tief")
    if rsi >= 70:
        signals.append("überkauft (RSI)")
    if rsi <= 30:
        signals.append("überverkauft (RSI)")
    previous20, previous50 = _mean(closes[-21:-1]), _mean(closes[-51:-1])
    if previous20 <= previous50 and sma20 > sma50:
        signals.append("SMA20 kreuzt SMA50 aufwärts")
    if previous20 >= previous50 and sma20 < sma50:
        signals.append("SMA20 kreuzt SMA50 abwärts")
    if deviation > 0 and abs(last) > 2 * deviation:
        signals.append("ungewöhnliche Tagesbewegung")

    hv = realized_volatility(closes)
    return {
        "price": round(price, 5),
        "change_1d_pct": round(last * 100, 2),
        "change_20d_pct": round((price / closes[-21] - 1) * 100, 2),
        "rsi": round(rsi),
        "trend": trend,
        "hv20_pct": round(hv * 100, 1) if hv is not None else None,
        "signals": signals,
        "as_of": bars[-1][0].isoformat(),
    }


def watch(
    watchlist: dict[str, list[str]], source: BarSource
) -> tuple[list[dict[str, Any]], list[str]]:
    """Analyse every symbol; one broken symbol never stops the others."""
    rows: list[dict[str, Any]] = []
    errors: list[str] = []
    for group, symbols in watchlist.items():
        for symbol in symbols:
            try:
                bars, provider = source(group, symbol)
                row = analyse(bars)
            except Exception as exc:  # noqa: BLE001 - report and carry on
                errors.append(f"{symbol}: {getattr(exc, 'reason', None) or type(exc).__name__}")
                continue
            rows.append({"group": group, "symbol": symbol, "source": provider, **row})
    rows.sort(key=lambda r: (-len(r["signals"]), -abs(r["change_1d_pct"])))
    return rows, errors
