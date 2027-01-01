"""Massive REST market-data adapter (früher Polygon.io) (point-in-time, injectable transport).

Selected as the single alpha data vendor because its v3 options-chain snapshot
(``/v3/snapshot/options``) delivers bid/ask, Greeks, IV, volume and open interest in one paginated endpoint,
plus a stock snapshot for the underlying and a VIX index snapshot.

Honest data boundaries:

* Massive does **not** supply a point-in-time ``iv_20d_hv_ratio``, a
  ``tail_risk_score`` or a forward earnings calendar.  Those fields are left
  ``None``/empty and the regime is marked ``INCOMPLETE``; built-in strategies
  and the risk gate therefore fail closed instead of trading on guessed values.
  Callers with an external deterministic regime source may pass a
  ``regime_provider`` callable.
* All timestamps are converted to timezone-aware UTC datetimes.  Any quote,
  underlying or VIX record newer than the requested ``as_of`` is skipped (never
  delivered).  The resulting snapshot is also routed through
  :class:`~app.data_layer.cache.PointInTimeCache` as a second lookahead guard.
* All money values are parsed as ``Decimal`` from strings/numbers without float
  arithmetic in the mapping step.
"""

from __future__ import annotations

import re
import time
import urllib.parse
from collections import Counter
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal, InvalidOperation
from typing import Any

from app.data_layer.cache import PointInTimeCache
from app.schemas import (
    DataQuality,
    EarningsEvent,
    MarketRegime,
    MarketSnapshot,
    OptionQuote,
    OptionRight,
    RegimeState,
)
from app.utils import utc_now
from app.vendor_transport import (
    HttpError,
    HttpRetryableError,
    HttpTransport,
    UrllibHttpTransport,
    request_with_retry,
)

OCC_PATTERN = re.compile(r"^([A-Z]{1,6})(\d{6})([CP])(\d{8})$")
SYMBOL_PATTERN = re.compile(r"^[A-Z][A-Z0-9.\-]{0,9}$")
DEFAULT_BASE_URL = "https://api.massive.com"
# api.polygon.io is the pre-rename host of the same API and stays accepted.
ALLOWED_HOSTS = frozenset({"api.massive.com", "api.polygon.io"})
MAX_PAGES = 20
PAGE_LIMIT = 250
VIX_SYMBOL = "VIX"


class MassiveDataError(RuntimeError):
    """Vendor response is malformed, inconsistent, or has no usable data.

    ``reason`` is a short machine-readable code (never vendor payload text) that
    is aggregated into ``MarketSnapshot.metadata['skipped_quote_reasons']``.
    """

    def __init__(self, message: str, reason: str | None = None) -> None:
        self.reason = reason
        super().__init__(message)


def _decimal(value: Any, field: str, *, minimum: Decimal | None = None) -> Decimal:
    if value is None or isinstance(value, bool):
        raise MassiveDataError(f"Massive field '{field}' is missing or invalid")
    try:
        number = Decimal(str(value))
    except (InvalidOperation, ValueError) as exc:
        raise MassiveDataError(f"Massive field '{field}' is not a decimal number") from exc
    if not number.is_finite():
        raise MassiveDataError(f"Massive field '{field}' is not finite")
    if minimum is not None and number < minimum:
        raise MassiveDataError(f"Massive field '{field}' is below {minimum}")
    return number


def _optional_decimal(value: Any, field: str, *, minimum: Decimal | None = None) -> Decimal | None:
    if value is None:
        return None
    return _decimal(value, field, minimum=minimum)


def _optional_int(value: Any, field: str) -> int | None:
    if value is None:
        return None
    if isinstance(value, bool):
        raise MassiveDataError(f"Massive field '{field}' is not an integer")
    try:
        number = Decimal(str(value))
    except (InvalidOperation, ValueError) as exc:
        raise MassiveDataError(f"Massive field '{field}' is not an integer") from exc
    if number != number.to_integral_value() or number < 0:
        raise MassiveDataError(f"Massive field '{field}' is negative or fractional")
    return int(number)


def _timestamp(value: Any, field: str, *, unit: str) -> datetime:
    if value is None or isinstance(value, bool):
        raise MassiveDataError(f"Massive timestamp '{field}' is missing")
    divisor = Decimal("1_000_000_000") if unit == "ns" else Decimal("1_000")
    try:
        raw = Decimal(str(value))
    except (InvalidOperation, ValueError) as exc:
        raise MassiveDataError(f"Massive timestamp '{field}' is invalid") from exc
    if raw <= 0 or not raw.is_finite():
        raise MassiveDataError(f"Massive timestamp '{field}' is not positive")
    seconds = raw / divisor
    if seconds > Decimal("4102444800"):  # year 2100 guard against wrong units
        raise MassiveDataError(f"Massive timestamp '{field}' has an unsupported scale")
    # Integer arithmetic only: nanosecond timestamps lose sub-microsecond digits to
    # rounding, but never gain float rounding errors on the microsecond boundary.
    whole_seconds, remainder = divmod(raw, divisor)
    micros = int(remainder * Decimal("1_000_000") // divisor)
    return datetime(1970, 1, 1, tzinfo=UTC) + timedelta(
        seconds=int(whole_seconds), microseconds=micros
    )


def _optional_timestamp(value: Any, field: str, *, unit: str) -> datetime | None:
    if value is None:
        return None
    return _timestamp(value, field, unit=unit)


def _as_mapping(value: Any, field: str) -> Mapping[str, Any]:
    if not isinstance(value, Mapping):
        raise MassiveDataError(f"Massive field '{field}' must be an object")
    return value


def _parse_occ(symbol: str) -> tuple[str, date, Decimal, OptionRight]:
    match = OCC_PATTERN.match(symbol)
    if match is None:
        raise MassiveDataError(f"Unsupported OCC option symbol: {symbol!r}")
    underlying, yy_mm_dd, right_code, strike_digits = match.groups()
    try:
        expiration = date(2000 + int(yy_mm_dd[:2]), int(yy_mm_dd[2:4]), int(yy_mm_dd[4:6]))
    except ValueError as exc:
        raise MassiveDataError(f"Invalid expiry in OCC option symbol: {symbol!r}") from exc
    strike = Decimal(strike_digits) / Decimal("1000")
    right = OptionRight.CALL if right_code == "C" else OptionRight.PUT
    return underlying, expiration, strike, right


def _classify_vix(vix_level: Decimal) -> RegimeState:
    """Deterministic VIX-only classification; IV/HV and tail risk stay unknown."""
    if vix_level >= Decimal("40"):
        return RegimeState.CRASH
    if vix_level >= Decimal("30"):
        return RegimeState.STRESS
    if vix_level >= Decimal("20"):
        return RegimeState.ELEVATED
    return RegimeState.NEUTRAL


_HTTP_HINTS = {
    401: "Der API-Key wurde abgelehnt: MASSIVE_API_KEY in .env prüfen (kein Leerzeichen, neuer Key nach Umbenennung).",
    403: "Der Plan dieses Keys enthält diesen Endpunkt nicht. Im Massive-Dashboard den Plan für Stocks/Indices/Options prüfen; `python -m app doctor` zeigt je Endpunkt, was freigeschaltet ist.",
    429: "Rate-Limit des Plans erreicht (Retries sind bereits gelaufen).",
}
_SAFE_STATUS = re.compile(r"^[A-Z][A-Z_]{2,40}$")


def _endpoint_label(path: str) -> str:
    return path.split("?", 1)[0]

LIVE_REQUEST_WINDOW = timedelta(seconds=30)  # as_of this recent means "now"
LIVE_FETCH_TOLERANCE = timedelta(minutes=2)  # upper bound for one paged fetch

# Massive grants entitlements per product (Stocks, Options, Indices), not per account.
# Each endpoint belongs to exactly one product; the tiers below are the minimum that
# returns the fields this adapter needs (see docs/ANLEITUNG.md, Abschnitt 3.2).
_PRODUCT_BY_PATH = (
    (
        "/v2/snapshot/locale/us/markets/stocks",
        "Stocks",
        "Snapshot ab Stocks Starter; das Feld lastTrade (Underlying-Preis) ab Stocks Developer",
    ),
    (
        "/v3/snapshot/options",
        "Options",
        "Chain-Snapshot ab Options Starter (15 Min. verzögert); bid/ask (last_quote) erst ab Options Advanced (Echtzeit)",
    ),
    (
        "/v3/snapshot/indices",
        "Indices",
        "Index-Snapshot inkl. VIX ab Indices Starter",
    ),
)


def _entitlement_hint(path: str) -> str:
    for prefix, product, tiers in _PRODUCT_BY_PATH:
        if path.startswith(prefix):
            return (
                f" Plan für Produkt {product} fehlt oder ist zu niedrig: {tiers}. "
                "Massive vergibt Rechte pro Produkt (nicht pro Konto); `python -m app doctor` zeigt je Endpunkt, was fehlt."
            )
    return _HTTP_HINTS[403]


def _vendor_failure(exc: HttpError, path: str) -> MassiveDataError:
    """Turn a vendor HTTP error into an actionable, secret-free message.

    Only the HTTP status and the vendor's machine ``status`` token (e.g.
    ``NOT_AUTHORIZED``) are surfaced; free-text vendor messages are never copied.
    """
    status = (
        exc.vendor_status if exc.vendor_status and _SAFE_STATUS.match(exc.vendor_status) else None
    )
    reason = f"MASSIVE_HTTP_{exc.status_code}" + (f"_{status}" if status else "")
    detail = f" {status}" if status else ""
    if exc.status_code == 403:
        hint = _entitlement_hint(_endpoint_label(path))
    else:
        hint = _HTTP_HINTS.get(
            exc.status_code, "Details in der Massive-Dokumentation nachschlagen."
        )
    return MassiveDataError(
        f"Massive {_endpoint_label(path)} rejected the request: HTTP {exc.status_code}{detail}. {hint}",
        reason=reason,
    )


@dataclass(frozen=True)
class EndpointProbe:
    """Result of one read-only endpoint check (``python -m app doctor``)."""

    name: str
    ok: bool
    detail: str


class MassiveMarketDataAdapter:
    """Read-only Massive REST adapter implementing ``MarketDataAdapter``."""

    source = "massive"

    def __init__(
        self,
        api_key: str,
        *,
        transport: HttpTransport | None = None,
        base_url: str = DEFAULT_BASE_URL,
        timeout: float = 5.0,
        max_retries: int = 3,
        backoff_seconds: float = 0.25,
        sleep: Callable[[float], None] | None = None,
        clock: Callable[[], datetime] = utc_now,
        earnings_events: list[EarningsEvent] | None = None,
        regime_provider: Callable[[MarketSnapshot], MarketRegime] | None = None,
        max_pages: int = MAX_PAGES,
    ) -> None:
        if not api_key or not api_key.strip():
            raise ValueError("Massive API key is required (MASSIVE_API_KEY)")
        parsed = urllib.parse.urlsplit(base_url)
        if parsed.scheme != "https" or parsed.hostname not in ALLOWED_HOSTS:
            raise ValueError("Massive base URL must be https://api.massive.com")
        self._api_key = api_key.strip()
        self._transport = transport or UrllibHttpTransport()
        self._base_url = base_url.rstrip("/")
        self._host = parsed.hostname
        self._timeout = timeout
        self._max_retries = max_retries
        self._backoff_seconds = backoff_seconds
        self._sleep = sleep or time.sleep
        self._clock = clock
        self._earnings_events = list(earnings_events or [])
        self._regime_provider = regime_provider
        self._max_pages = max_pages
        self._cache = PointInTimeCache()
        self.last_diagnostics: dict[str, Any] = {}

    def _get_json(self, path: str, params: dict[str, str] | None = None) -> Any:
        query = dict(params or {})
        query["apiKey"] = self._api_key
        try:
            response = request_with_retry(
                self._transport,
                "GET",
                self._base_url + path,
                params=query,
                headers={"Accept": "application/json"},
                timeout=self._timeout,
                max_retries=self._max_retries,
                backoff_seconds=self._backoff_seconds,
                sleep=self._sleep,
            )
        except HttpError as exc:
            if exc.status_code == 404:
                raise  # callers treat 404 as "no such ticker", not as a failure
            raise _vendor_failure(exc, path) from exc
        payload = response.json()
        if not isinstance(payload, Mapping):
            raise MassiveDataError("Massive response must be a JSON object")
        return payload

    def _follow_next_url(self, next_url: Any) -> Any:
        if not isinstance(next_url, str) or not next_url:
            return None
        parsed = urllib.parse.urlsplit(next_url)
        if parsed.scheme != "https" or parsed.hostname != self._host:
            raise MassiveDataError("Massive pagination URL points to an untrusted host")
        query = dict(urllib.parse.parse_qsl(parsed.query, keep_blank_values=True))
        query["apiKey"] = self._api_key
        path = parsed.path
        try:
            response = request_with_retry(
                self._transport,
                "GET",
                f"https://{parsed.hostname}{parsed.path}",
                params=query,
                headers={"Accept": "application/json"},
                timeout=self._timeout,
                max_retries=self._max_retries,
                backoff_seconds=self._backoff_seconds,
                sleep=self._sleep,
            )
        except HttpError as exc:
            raise _vendor_failure(exc, path) from exc
        payload = response.json()
        if not isinstance(payload, Mapping):
            raise MassiveDataError("Massive response must be a JSON object")
        return payload

    def _underlying(self, symbol: str, as_of: datetime) -> tuple[Decimal, datetime] | None:
        """Last trade of the underlying from ``/v2/snapshot/.../tickers/{symbol}``.

        Documented shape: ``{"status": "OK", "ticker": {"lastTrade": {"p", "t"(ns)},
        "updated"(ns), ...}}``. Snapshot data is cleared before the overnight session,
        so a missing last trade fails closed instead of falling back to a guess.
        """
        payload = self._get_json(
            f"/v2/snapshot/locale/us/markets/stocks/tickers/{urllib.parse.quote(symbol)}"
        )
        if payload.get("status") not in {None, "OK"}:
            raise MassiveDataError(
                f"Massive stock snapshot returned status {payload.get('status')!r} for {symbol}",
                reason="underlying_status",
            )
        ticker = _as_mapping(payload.get("ticker"), "ticker")
        last_trade = ticker.get("lastTrade")
        if not isinstance(last_trade, Mapping):
            raise MassiveDataError(
                f"Massive snapshot for {symbol} has no lastTrade: entweder der Plan enthält keine Stocks-Trades "
                "(Stocks Developer oder höher) oder der Markt hat keinen Last Trade (Overnight/Wochenende).",
                reason="underlying_no_last_trade",
            )
        price = _optional_decimal(last_trade.get("p"), "ticker.lastTrade.p", minimum=Decimal("0"))
        if price is None or price <= 0:
            raise MassiveDataError(
                f"Massive returned no positive last trade price for {symbol}",
                reason="underlying_price_missing",
            )
        timestamp = _optional_timestamp(last_trade.get("t"), "ticker.lastTrade.t", unit="ns")
        if timestamp is None:
            timestamp = _optional_timestamp(ticker.get("updated"), "ticker.updated", unit="ns")
        if timestamp is None:
            raise MassiveDataError(
                f"Massive returned no timestamp for {symbol}", reason="underlying_timestamp_missing"
            )
        if timestamp > as_of:
            # Live REST snapshots cannot serve a historical as_of; never back-date them.
            return None
        return price, timestamp

    def _vix(self, as_of: datetime) -> tuple[Decimal | None, datetime | None, str | None]:
        """Best-effort VIX via ``/v3/snapshot/indices?ticker=I:VIX``.

        Returns ``(level, timestamp, unavailable_reason)``. A missing or unentitled
        index never fabricates a value and never aborts the snapshot.
        """
        try:
            payload = self._get_json("/v3/snapshot/indices", {"ticker": "I:VIX", "limit": "1"})
        except MassiveDataError as exc:
            return None, None, exc.reason or "vix_request_failed"
        except HttpError as exc:
            # 404 from the indices endpoint means "no such index", not "no such underlying".
            # get_snapshot() treats a 404 as ticker-not-found, so it must not leak from here.
            if exc.status_code == 404:
                return None, None, "vix_not_found"
            return None, None, "vix_request_failed"
        if payload.get("status") not in {None, "OK"}:
            return None, None, "vix_status"
        results = payload.get("results")
        if not isinstance(results, list) or not results or not isinstance(results[0], Mapping):
            return None, None, "vix_no_result"
        item = results[0]
        if item.get("error"):
            token = str(item.get("error"))
            return None, None, f"vix_{token}" if _SAFE_STATUS.match(token) else "vix_error"
        try:
            level = _decimal(item.get("value"), "VIX value", minimum=Decimal("0"))
            timestamp = _timestamp(item.get("last_updated"), "VIX last_updated", unit="ns")
        except MassiveDataError:
            return None, None, "vix_malformed"
        if timestamp > as_of:
            return None, None, "vix_after_as_of"
        return level, timestamp, None

    def _option_chain_pages(self, symbol: str) -> list[Mapping[str, Any]]:
        items: list[Mapping[str, Any]] = []
        payload = self._get_json(
            f"/v3/snapshot/options/{urllib.parse.quote(symbol)}",
            {"limit": str(PAGE_LIMIT), "sort": "ticker", "order": "asc"},
        )
        for _page in range(self._max_pages):
            results = payload.get("results")
            if results is not None and not isinstance(results, list):
                raise MassiveDataError("Massive option chain results must be a list")
            for entry in results or []:
                if isinstance(entry, Mapping):
                    items.append(entry)
            next_url = payload.get("next_url")
            if not next_url:
                return items
            payload = self._follow_next_url(next_url)
            if payload is None:
                return items
        raise MassiveDataError(f"Massive option chain exceeded {self._max_pages} pages")

    @staticmethod
    def _quote_timestamp(item: Mapping[str, Any]) -> datetime | None:
        timestamps: list[datetime] = []
        for section, field, unit in (
            ("last_quote", "last_updated", "ns"),
            ("day", "last_updated", "ns"),
            ("underlying_asset", "last_updated", "ns"),
        ):
            nested = item.get(section)
            if isinstance(nested, Mapping) and nested.get(field) is not None:
                timestamps.append(_timestamp(nested[field], f"{section}.{field}", unit=unit))
        if item.get("last_updated") is not None:
            timestamps.append(_timestamp(item["last_updated"], "last_updated", unit="ns"))
        return max(timestamps) if timestamps else None

    def _map_option(
        self,
        item: Mapping[str, Any],
        symbol: str,
        as_of: datetime,
        fallback_underlying_price: Decimal,
    ) -> OptionQuote:
        details = _as_mapping(item.get("details"), "details")
        raw_symbol = str(details.get("ticker") or item.get("ticker") or "")
        if raw_symbol.startswith("O:"):
            raw_symbol = raw_symbol[2:]
        underlying, expiration, strike, right = _parse_occ(raw_symbol)
        if underlying.upper() != symbol.upper():
            raise MassiveDataError(f"Option contract {raw_symbol} does not match {symbol}")
        if details.get("contract_type") is not None:
            contract_type = str(details["contract_type"]).lower()
            if contract_type not in {"call", "put"} or OptionRight(contract_type.upper()) != right:
                raise MassiveDataError(
                    f"Option contract_type conflicts with OCC symbol {raw_symbol}"
                )
        if details.get("strike_price") is not None:
            detail_strike = _decimal(
                details["strike_price"], "details.strike_price", minimum=Decimal("0.0001")
            )
            if detail_strike != strike:
                raise MassiveDataError(f"Option strike conflicts with OCC symbol {raw_symbol}")
        if details.get("expiration_date") is not None:
            try:
                detail_expiration = date.fromisoformat(str(details["expiration_date"]))
            except ValueError as exc:
                raise MassiveDataError("details.expiration_date is not an ISO date") from exc
            if detail_expiration != expiration:
                raise MassiveDataError(f"Option expiration conflicts with OCC symbol {raw_symbol}")

        quote_ts = self._quote_timestamp(item)
        if quote_ts is None or quote_ts > as_of:
            raise MassiveDataError(
                "Option quote timestamp is missing or newer than as_of",
                reason="quote_missing_or_after_as_of",
            )

        last_quote = _as_mapping(item.get("last_quote"), "last_quote")
        bid = _decimal(last_quote.get("bid"), "last_quote.bid", minimum=Decimal("0"))
        ask = _decimal(last_quote.get("ask"), "last_quote.ask", minimum=Decimal("0"))
        if ask <= 0 or ask < bid:
            raise MassiveDataError(f"Invalid bid/ask for {raw_symbol}")

        greeks = item.get("greeks") or {}
        if not isinstance(greeks, Mapping):
            raise MassiveDataError(f"Invalid greeks object for {raw_symbol}")
        delta = _optional_decimal(greeks.get("delta"), "greeks.delta")
        if delta is not None and not (Decimal("-1") <= delta <= Decimal("1")):
            raise MassiveDataError(f"Delta out of bounds for {raw_symbol}")
        iv = _optional_decimal(
            item.get("implied_volatility"), "implied_volatility", minimum=Decimal("0")
        )
        day = item.get("day") or {}
        if not isinstance(day, Mapping):
            raise MassiveDataError(f"Invalid day object for {raw_symbol}")
        volume = _optional_int(day.get("volume"), "day.volume") or 0
        open_interest = _optional_int(item.get("open_interest"), "open_interest") or 0

        underlying_asset = item.get("underlying_asset") or {}
        underlying_price = fallback_underlying_price
        if isinstance(underlying_asset, Mapping) and underlying_asset.get("price") is not None:
            asset_ts = _optional_timestamp(
                underlying_asset.get("last_updated"), "underlying_asset.last_updated", unit="ns"
            )
            if asset_ts is None or asset_ts <= as_of:
                underlying_price = _decimal(
                    underlying_asset["price"], "underlying_asset.price", minimum=Decimal("0")
                )

        return OptionQuote(
            option_symbol=raw_symbol,
            underlying_symbol=symbol.upper(),
            expiration=expiration,
            strike=strike,
            right=right,
            bid=bid,
            ask=ask,
            delta=delta,
            iv=iv,
            volume=volume,
            open_interest=open_interest,
            underlying_price=underlying_price,
            as_of=quote_ts,
            source=self.source,
            metadata={"provider": "massive:v3/snapshot/options"},
        )

    def daily_bars(self, ticker: str, start: date, end: date) -> list[tuple[date, float]]:
        """Daily closes of one ticker, oldest first (used by the market radar)."""
        payload = self._get_json(
            f"/v2/aggs/ticker/{ticker}/range/1/day/{start.isoformat()}/{end.isoformat()}",
            {"sort": "asc", "limit": "5000"},
        )
        bars = [
            (datetime.fromtimestamp(row["t"] / 1000, tz=UTC).date(), float(row["c"]))
            for row in payload.get("results") or []
        ]
        if not bars:
            raise MassiveDataError(f"Massive has no daily bars for {ticker}")
        return bars

    def market_access(self) -> list[tuple[str, str]]:
        """Per market ``open``, ``plan`` (403) or an error token.

        Uses the previous-day bar, which every plan level includes for its own markets.
        Options have no fixed ticker to ask for; their chain probe covers them.
        """
        results: list[tuple[str, str]] = []
        for market, ticker in (
            ("Crypto", "X:BTCUSD"),
            ("Currencies", "C:EURUSD"),
            ("Stocks", "SPY"),
            ("Indices", "I:NDX"),
        ):
            try:
                self._get_json(f"/v2/aggs/ticker/{ticker}/prev")
                state = "open"
            except MassiveDataError as exc:
                reason = exc.reason or "error"
                state = "plan" if "HTTP_403" in reason else reason
            except HttpError as exc:
                state = f"http_{getattr(exc, 'status_code', None) or 'error'}"
            results.append((market, state))
        return results

    def probe(self, symbol: str) -> list[EndpointProbe]:
        """Read-only check of the three endpoints the paper feed needs.

        Each endpoint is called once and reported separately, so a plan that
        lacks e.g. the Indices product shows up as one failing line instead of
        an opaque run failure. Never returns or prints the API key.
        """
        normalized = symbol.strip().upper()
        now = self._clock()
        probes: list[EndpointProbe] = []

        def run(name: str, check: Callable[[], str]) -> None:
            try:
                probes.append(EndpointProbe(name, True, check()))
            except MassiveDataError as exc:
                probes.append(EndpointProbe(name, False, str(exc)))
            except HttpError as exc:
                probes.append(EndpointProbe(name, False, f"HTTP {exc.status_code}: not found"))
            except HttpRetryableError as exc:  # network/transport failure, retries exhausted
                probes.append(EndpointProbe(name, False, str(exc)))

        def stocks() -> str:
            payload = self._get_json(
                f"/v2/snapshot/locale/us/markets/stocks/tickers/{urllib.parse.quote(normalized)}"
            )
            ticker = _as_mapping(payload.get("ticker"), "ticker")
            last_trade = ticker.get("lastTrade")
            if not isinstance(last_trade, Mapping) or last_trade.get("p") is None:
                raise MassiveDataError(
                    f"no lastTrade for {normalized}: Plan ohne Stocks-Trades (Developer+) oder Markt ohne Last Trade",
                    reason="underlying_no_last_trade",
                )
            return f"{normalized} last trade {last_trade['p']}"

        def vix() -> str:
            level, _ts, reason = self._vix(now)
            if level is None:
                raise MassiveDataError(f"I:VIX unavailable ({reason})", reason=reason)
            return f"I:VIX value {level}"

        def options() -> str:
            payload = self._get_json(
                f"/v3/snapshot/options/{urllib.parse.quote(normalized)}",
                {"limit": "1", "sort": "ticker", "order": "asc"},
            )
            results = payload.get("results")
            count = len(results) if isinstance(results, list) else 0
            if count == 0:
                raise MassiveDataError(
                    f"no option contracts for {normalized}", reason="no_contracts"
                )
            if all(
                not isinstance(item, Mapping) or not isinstance(item.get("last_quote"), Mapping)
                for item in results
            ):
                raise MassiveDataError(
                    "Plan liefert keine Quotes (last_quote fehlt bei allen Kontrakten): bid/ask für Paper-Preise "
                    "brauchen Options Advanced (Echtzeit)",
                    reason="options_no_last_quote",
                )
            return f"{count} contract(s) on first page for {normalized}"

        run("stocks snapshot", stocks)
        run("indices snapshot (VIX)", vix)
        run("options chain snapshot", options)
        return probes

    def get_snapshot(self, symbol: str, as_of: datetime) -> MarketSnapshot | None:
        """Return a point-in-time snapshot at/before ``as_of``, or ``None``.

        Raises :class:`MassiveDataError` on malformed/inconsistent vendor data
        instead of silently substituting defaults.
        """
        if as_of.tzinfo is None:
            raise ValueError("as_of must be timezone-aware")
        normalized = symbol.strip().upper()
        if not SYMBOL_PATTERN.match(normalized):
            raise ValueError(f"Invalid underlying symbol: {symbol!r}")

        # "Now" requests: data stamped while we are fetching is not lookahead.
        if timedelta(0) <= self._clock() - as_of <= LIVE_REQUEST_WINDOW:
            as_of = as_of + LIVE_FETCH_TOLERANCE
        try:
            underlying = self._underlying(normalized, as_of)
            if underlying is None:
                return None
            underlying_price, underlying_ts = underlying
            vix_level, vix_ts, vix_reason = self._vix(as_of)
        except HttpError as exc:
            if exc.status_code == 404:
                return None
            raise

        quotes: list[OptionQuote] = []
        issues: Counter[str] = Counter()
        for item in self._option_chain_pages(normalized):
            try:
                quotes.append(self._map_option(item, normalized, as_of, underlying_price))
            except MassiveDataError as exc:
                field_match = re.search(r"'([^']+)'", str(exc))
                key = exc.reason or (field_match.group(1) if field_match else "invalid_contract")
                issues[key] += 1
        if not quotes:
            top = ", ".join(f"{key}={count}" for key, count in issues.most_common(3)) or "none"
            plan_hint = (
                " Ursache laut Antwort: last_quote fehlt – der Plan enthält keine Options-Quotes (Options Advanced)."
                if issues.get("last_quote")
                else ""
            )
            raise MassiveDataError(
                f"Massive returned no usable option quotes for {normalized} at {as_of.isoformat()} "
                f"(skipped reasons: {top}).{plan_hint}",
                reason="no_usable_option_quotes",
            )

        bundle_time = max(
            [underlying_ts, *(quote.as_of for quote in quotes)], default=underlying_ts
        )
        if vix_ts is not None:
            bundle_time = max(bundle_time, vix_ts)
            volatility = _classify_vix(vix_level) if vix_level is not None else RegimeState.UNKNOWN
        else:
            volatility = RegimeState.UNKNOWN

        regime = MarketRegime(
            symbol=normalized,
            as_of=vix_ts or underlying_ts,
            source=self.source,
            data_quality=DataQuality.INCOMPLETE,
            regime=volatility,
            vix_level=vix_level,
            iv_20d_hv_ratio=None,
            tail_risk_score=None,
            red_day=False,
            gex_state="unknown",
            dex_state="unknown",
            vex_state="unknown",
            metadata={
                "vix_source": "massive:v3/snapshot/indices?ticker=I:VIX"
                if vix_level is not None
                else None,
                "vix_unavailable_reason": vix_reason if vix_level is None else None,
                "missing_fields": ["iv_20d_hv_ratio", "tail_risk_score"],
                "reason": "Massive does not provide IV/HV ratio or tail-risk score",
            },
        )
        snapshot = MarketSnapshot(
            symbol=normalized,
            as_of=bundle_time,
            regime=regime,
            quotes=quotes,
            earnings_events=list(self._earnings_events),
            source=self.source,
            data_quality=DataQuality.INCOMPLETE if issues else DataQuality.COMPLETE,
        )
        # Adapter diagnostics live beside (not inside) the schema-frozen snapshot.
        self.last_diagnostics = {
            "underlying_price": str(underlying_price),
            "underlying_as_of": underlying_ts.isoformat(),
            "skipped_quote_reasons": dict(issues),
            "earnings_calendar": (
                "operator_provided" if self._earnings_events else "NOT_PROVIDED_BY_MASSIVE"
            ),
            "fetched_at": self._clock().isoformat(),
        }
        if self._regime_provider is not None:
            snapshot.regime = self._regime_provider(snapshot)
        # Second lookahead guard: reuse the exact point-in-time cache semantics.
        self._cache.put(snapshot)
        return self._cache.get(normalized, as_of, required=False)
