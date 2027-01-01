"""Yahoo Finance fallback adapter (live only, delayed, no Greeks).

Uses the optional ``yfinance`` package (``pip install -e .[yahoo]``). Yahoo has no contract,
no SLA and no stable public API, so this source is the last rotation step: it is used only
when the primary sources cannot serve a request, and every snapshot it produces says so
in its metadata.

Honest boundaries:

* Live only. Yahoo cannot serve a historical ``as_of``; such requests raise
  :class:`SourceUnavailableError` so the rotation reports them instead of back-dating.
* Quotes are typically 15-20 minutes delayed; delta and IV/HV stay ``None`` unless Yahoo
  supplies the implied volatility of a contract.
* Only the ``expirations_limit`` nearest expirations are fetched, to bound the request count.
"""

from __future__ import annotations

import sys
import warnings
from collections import Counter
from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal, InvalidOperation
from typing import Any, Protocol

from app.data_layer.base import SourceUnavailableError
from app.data_layer.expirations import select_expirations
from app.data_layer.massive import OCC_PATTERN, SYMBOL_PATTERN, EndpointProbe
from app.data_layer.snapshot_builder import build_snapshot
from app.schemas import EarningsEvent, MarketSnapshot, OptionQuote, OptionRight
from app.utils import utc_now

SOURCE = "yahoo"
DEFAULT_EXPIRATIONS_LIMIT = 4
LIVE_TOLERANCE = timedelta(minutes=5)


class YahooClient(Protocol):
    """Thin seam over yfinance so tests can inject recorded data."""

    def last_price(self, symbol: str) -> tuple[Decimal, datetime] | None: ...

    def expirations(self, symbol: str) -> list[str]: ...

    def chain(
        self, symbol: str, expiration: str
    ) -> tuple[list[Mapping[str, Any]], list[Mapping[str, Any]]]: ...


@contextmanager
def _quiet_yfinance() -> Iterator[None]:
    """Hide deprecation noise raised inside yfinance (pandas 3/4); our own stays visible."""
    with warnings.catch_warnings():
        for category in (DeprecationWarning, FutureWarning):
            warnings.filterwarnings("ignore", category=category, module=r"yfinance(\.|$)")
        yield


def yahoo_daily_closes(symbol: str) -> list[float]:
    """Completed daily closes (oldest first) for the realised-volatility estimate."""
    try:
        import yfinance
    except ImportError as exc:
        raise SourceUnavailableError(
            "yfinance fehlt für die Kurshistorie", reason="yahoo_not_installed"
        ) from exc
    try:
        with _quiet_yfinance():
            frame = yfinance.Ticker(symbol).history(period="3mo", interval="1d")
    except Exception as exc:  # noqa: BLE001 - third-party transport errors vary
        raise SourceUnavailableError(
            "Yahoo-Kurshistorie nicht abrufbar", reason=f"yahoo_history_{type(exc).__name__}"
        ) from exc
    if frame is None or frame.empty:
        return []
    closes = frame["Close"].dropna()
    today = datetime.now(UTC).date()
    return [float(v) for stamp, v in closes.items() if stamp.date() < today]


class YfinanceClient:
    """Live client. Imported lazily so the base install does not need yfinance."""

    def __init__(self) -> None:
        try:
            import yfinance  # noqa: F401
        except ImportError as exc:
            # Name the interpreter: a second venv is the usual reason for this message.
            raise SourceUnavailableError(
                f'yfinance is not installed for {sys.executable} '
                f'({sys.executable} -m pip install -e ".[yahoo]")',
                reason="yahoo_not_installed",
            ) from exc

    def last_price(self, symbol: str) -> tuple[Decimal, datetime] | None:
        import yfinance

        with _quiet_yfinance():
            ticker = yfinance.Ticker(symbol)
            # Minute bars carry the time of the last trade; a daily bar is stamped at
            # midnight, which makes every live quote look hours old.
            frame = ticker.history(period="5d", interval="1m")
            if frame is None or frame.empty:
                frame = ticker.history(period="5d", interval="1d")
        if frame is None or frame.empty:
            return None
        closes = frame["Close"].dropna()
        if closes.empty:
            return None
        close = Decimal(str(float(closes.iloc[-1])))
        stamp = closes.index[-1].to_pydatetime()
        if stamp.tzinfo is None:
            stamp = stamp.replace(tzinfo=UTC)
        return close, stamp.astimezone(UTC)

    def expirations(self, symbol: str) -> list[str]:
        import yfinance

        with _quiet_yfinance():
            return list(yfinance.Ticker(symbol).options or [])

    def chain(
        self, symbol: str, expiration: str
    ) -> tuple[list[Mapping[str, Any]], list[Mapping[str, Any]]]:
        import yfinance

        with _quiet_yfinance():
            bundle = yfinance.Ticker(symbol).option_chain(expiration)
        calls = bundle.calls.to_dict(orient="records")
        puts = bundle.puts.to_dict(orient="records")
        return calls, puts


def _count(value: Any) -> int:
    """Volume / open interest: missing or NaN counts as zero (Yahoo leaves them empty)."""
    try:
        number = float(value)
    except (TypeError, ValueError):
        return 0
    if number != number or number < 0:  # NaN or negative
        return 0
    return int(number)


def _decimal(value: Any, field: str) -> Decimal:
    if value is None:
        raise ValueError(f"missing {field}")
    try:
        number = Decimal(str(value))
    except (InvalidOperation, ValueError) as exc:
        raise ValueError(f"invalid {field}") from exc
    if not number.is_finite():
        raise ValueError(f"non-finite {field}")
    return number


class YahooFinanceAdapter:
    """``MarketDataAdapter`` over Yahoo Finance (live snapshots only)."""

    source = SOURCE

    def __init__(
        self,
        *,
        client: YahooClient | None = None,
        clock: Callable[[], datetime] = utc_now,
        expirations_limit: int = DEFAULT_EXPIRATIONS_LIMIT,
        earnings_events: list[EarningsEvent] | None = None,
    ) -> None:
        self._client = client or YfinanceClient()
        self._clock = clock
        self.target_dte: int | None = None
        self.required_expirations: set[str] = set()
        self._expirations_limit = expirations_limit
        self._earnings = list(earnings_events or [])
        self.last_diagnostics: dict[str, Any] = {}

    def get_snapshot(self, symbol: str, as_of: datetime) -> MarketSnapshot | None:
        if as_of.tzinfo is None:
            raise ValueError("as_of must be timezone-aware")
        normalized = symbol.strip().upper()
        if not SYMBOL_PATTERN.match(normalized):
            raise ValueError(f"Invalid underlying symbol: {symbol!r}")
        if self._clock() - as_of > LIVE_TOLERANCE:
            raise SourceUnavailableError(
                "Yahoo Finance serves live data only; a historical as_of is not available",
                reason="yahoo_live_only",
            )
        underlying = self._client.last_price(normalized)
        if underlying is None:
            raise SourceUnavailableError(
                f"Yahoo has no price for {normalized}", reason="yahoo_no_price"
            )
        price, underlying_ts = underlying
        if price <= 0:
            raise SourceUnavailableError(
                f"Yahoo price for {normalized} is not positive", reason="yahoo_price"
            )

        vix_level, vix_ts, vix_reason = self._vix()

        expirations = select_expirations(
            self._client.expirations(normalized),
            today=self._clock().date(),
            limit=self._expirations_limit,
            target_dte=self.target_dte,
            required=self.required_expirations,
        )
        if not expirations:
            raise SourceUnavailableError(
                f"Yahoo lists no expirations for {normalized}", reason="yahoo_no_expirations"
            )

        quotes: list[OptionQuote] = []
        issues: Counter[str] = Counter()
        for expiration in expirations:
            calls, puts = self._client.chain(normalized, expiration)
            for row, right in [(r, OptionRight.CALL) for r in calls] + [
                (r, OptionRight.PUT) for r in puts
            ]:
                try:
                    quotes.append(self._map_row(row, normalized, right, price, underlying_ts))
                except ValueError as exc:
                    issues[str(exc).split(" ")[0]] += 1

        self.last_diagnostics = {
            "underlying_price": str(price),
            "underlying_as_of": underlying_ts.isoformat(),
            "delay": "typically 15-20 minutes",
            "skipped_quote_reasons": dict(issues),
            "earnings_calendar": "operator_provided" if self._earnings else "NOT_PROVIDED_BY_YAHOO",
            "fetched_at": self._clock().isoformat(),
        }
        return build_snapshot(
            source=SOURCE,
            symbol=normalized,
            underlying_ts=underlying_ts,
            quotes=quotes,
            issues=issues,
            vix_level=vix_level,
            vix_ts=vix_ts,
            vix_reason=vix_reason,
            vix_source="yahoo:^VIX" if vix_level is not None else None,
            earnings_events=self._earnings,
        )

    def _vix(self) -> tuple[Decimal | None, datetime | None, str | None]:
        try:
            level = self._client.last_price("^VIX")
        except SourceUnavailableError as exc:
            return None, None, exc.reason
        except Exception as exc:  # noqa: BLE001 - VIX is best effort
            return None, None, f"yahoo_vix_{type(exc).__name__}"
        if level is None:
            return None, None, "yahoo_vix_no_price"
        value, stamp = level
        if value <= 0:
            return None, None, "yahoo_vix_not_positive"
        return value, stamp, None

    def _map_row(
        self,
        row: Mapping[str, Any],
        symbol: str,
        right: OptionRight,
        underlying_price: Decimal,
        underlying_ts: datetime,
    ) -> OptionQuote:
        occ = str(row.get("contractSymbol") or "")
        if occ.startswith("O:"):  # prefix form only; never strip characters from the root
            occ = occ[2:]
        match = OCC_PATTERN.match(occ)
        if match is None or match.group(1) != symbol:
            raise ValueError("contract_symbol invalid")
        expiration = date(
            2000 + int(match.group(2)[:2]), int(match.group(2)[2:4]), int(match.group(2)[4:6])
        )
        strike = Decimal(match.group(4)) / Decimal("1000")
        if (match.group(3) == "C") != (right == OptionRight.CALL):
            raise ValueError("right_mismatch")
        bid = _decimal(row.get("bid"), "bid")
        ask = _decimal(row.get("ask"), "ask")
        if bid < 0 or ask <= 0 or ask < bid:
            raise ValueError("bid_ask invalid")
        iv_raw = row.get("impliedVolatility")
        iv = (
            _decimal(iv_raw, "iv")
            if iv_raw is not None and str(iv_raw) not in {"", "nan"}
            else None
        )
        if iv is not None and iv < 0:
            raise ValueError("iv negative")
        volume = _count(row.get("volume"))
        open_interest = _count(row.get("openInterest"))
        return OptionQuote(
            option_symbol=occ,
            underlying_symbol=symbol,
            expiration=expiration,
            strike=strike,
            right=right,
            bid=bid,
            ask=ask,
            delta=None,
            iv=iv,
            volume=volume,
            open_interest=open_interest,
            underlying_price=underlying_price,
            as_of=underlying_ts,
            source=SOURCE,
            metadata={"provider": "yahoo:options", "delayed": "typically 15-20 min"},
        )

    def probe(self, symbol: str) -> list[EndpointProbe]:
        """Read-only check used by ``doctor``. Never returns secrets (Yahoo needs none)."""
        normalized = symbol.strip().upper()
        results: list[EndpointProbe] = []
        try:
            price = self._client.last_price(normalized)
            results.append(
                EndpointProbe(
                    "price", price is not None, f"{normalized} {price[0]}" if price else "no price"
                )
            )
        except SourceUnavailableError as exc:
            results.append(EndpointProbe("price", False, exc.reason))
        except Exception as exc:  # noqa: BLE001 - report vendor/network failures as one line
            results.append(EndpointProbe("price", False, type(exc).__name__))
        expirations: list[str] = []
        try:
            expirations = self._client.expirations(normalized)
            results.append(
                EndpointProbe(
                    "options expirations", bool(expirations), f"{len(expirations)} listed"
                )
            )
        except Exception as exc:  # noqa: BLE001
            results.append(EndpointProbe("options expirations", False, type(exc).__name__))
        if expirations:
            try:
                calls, puts = self._client.chain(normalized, expirations[0])
                usable = 0
                for row, right in [(r, OptionRight.CALL) for r in calls] + [
                    (r, OptionRight.PUT) for r in puts
                ]:
                    try:
                        self._map_row(row, normalized, right, Decimal("1"), self._clock())
                        usable += 1
                    except ValueError:
                        pass
                detail = f"{usable}/{len(calls) + len(puts)} Kontrakte mit bid/ask ({expirations[0]})"
                if not usable:
                    detail += " - Markt geschlossen?"
                results.append(EndpointProbe("options chain", usable > 0, detail))
            except Exception as exc:  # noqa: BLE001
                results.append(EndpointProbe("options chain", False, type(exc).__name__))
        level, _stamp, reason = self._vix()
        results.append(
            EndpointProbe(
                "volatility index (VIX)",
                level is not None,
                f"VIX {level}" if level is not None else str(reason),
            )
        )
        return results
