"""Polygon.io REST market-data adapter (point-in-time, injectable transport).

Selected as the single alpha data vendor because its v3 options-chain snapshot
delivers bid/ask, Greeks, IV, volume and open interest in one paginated endpoint,
plus a stock snapshot for the underlying and a VIX index snapshot.

Honest data boundaries:

* Polygon does **not** supply a point-in-time ``iv_20d_hv_ratio``, a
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
    HttpTransport,
    UrllibHttpTransport,
    request_with_retry,
)

OCC_PATTERN = re.compile(r"^([A-Z]{1,6})(\d{6})([CP])(\d{8})$")
SYMBOL_PATTERN = re.compile(r"^[A-Z][A-Z0-9.\-]{0,9}$")
DEFAULT_BASE_URL = "https://api.polygon.io"
MAX_PAGES = 20
PAGE_LIMIT = 250
VIX_SYMBOL = "VIX"


class PolygonDataError(RuntimeError):
    """Vendor response is malformed, inconsistent, or has no usable data.

    ``reason`` is a short machine-readable code (never vendor payload text) that
    is aggregated into ``MarketSnapshot.metadata['skipped_quote_reasons']``.
    """

    def __init__(self, message: str, reason: str | None = None) -> None:
        self.reason = reason
        super().__init__(message)


def _decimal(value: Any, field: str, *, minimum: Decimal | None = None) -> Decimal:
    if value is None or isinstance(value, bool):
        raise PolygonDataError(f"Polygon field '{field}' is missing or invalid")
    try:
        number = Decimal(str(value))
    except (InvalidOperation, ValueError) as exc:
        raise PolygonDataError(f"Polygon field '{field}' is not a decimal number") from exc
    if not number.is_finite():
        raise PolygonDataError(f"Polygon field '{field}' is not finite")
    if minimum is not None and number < minimum:
        raise PolygonDataError(f"Polygon field '{field}' is below {minimum}")
    return number


def _optional_decimal(value: Any, field: str, *, minimum: Decimal | None = None) -> Decimal | None:
    if value is None:
        return None
    return _decimal(value, field, minimum=minimum)


def _optional_int(value: Any, field: str) -> int | None:
    if value is None:
        return None
    if isinstance(value, bool):
        raise PolygonDataError(f"Polygon field '{field}' is not an integer")
    try:
        number = Decimal(str(value))
    except (InvalidOperation, ValueError) as exc:
        raise PolygonDataError(f"Polygon field '{field}' is not an integer") from exc
    if number != number.to_integral_value() or number < 0:
        raise PolygonDataError(f"Polygon field '{field}' is negative or fractional")
    return int(number)


def _timestamp(value: Any, field: str, *, unit: str) -> datetime:
    if value is None or isinstance(value, bool):
        raise PolygonDataError(f"Polygon timestamp '{field}' is missing")
    divisor = Decimal("1_000_000_000") if unit == "ns" else Decimal("1_000")
    try:
        raw = Decimal(str(value))
    except (InvalidOperation, ValueError) as exc:
        raise PolygonDataError(f"Polygon timestamp '{field}' is invalid") from exc
    if raw <= 0 or not raw.is_finite():
        raise PolygonDataError(f"Polygon timestamp '{field}' is not positive")
    seconds = raw / divisor
    if seconds > Decimal("4102444800"):  # year 2100 guard against wrong units
        raise PolygonDataError(f"Polygon timestamp '{field}' has an unsupported scale")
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
        raise PolygonDataError(f"Polygon field '{field}' must be an object")
    return value


def _parse_occ(symbol: str) -> tuple[str, date, Decimal, OptionRight]:
    match = OCC_PATTERN.match(symbol)
    if match is None:
        raise PolygonDataError(f"Unsupported OCC option symbol: {symbol!r}")
    underlying, yy_mm_dd, right_code, strike_digits = match.groups()
    expiration = date(2000 + int(yy_mm_dd[:2]), int(yy_mm_dd[2:4]), int(yy_mm_dd[4:6]))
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


class PolygonMarketDataAdapter:
    """Read-only Polygon REST adapter implementing ``MarketDataAdapter``."""

    source = "polygon"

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
            raise ValueError("Polygon API key is required (POLYGON_API_KEY)")
        parsed = urllib.parse.urlsplit(base_url)
        if parsed.scheme != "https" or parsed.hostname not in {
            "api.polygon.io",
            "api.massive.com",
        }:
            raise ValueError("Polygon base URL must be https://api.polygon.io")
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
        if response.status_code == 404:
            raise HttpError(404, "Polygon resource not found")
        payload = response.json()
        if not isinstance(payload, Mapping):
            raise PolygonDataError("Polygon response must be a JSON object")
        return payload

    def _follow_next_url(self, next_url: Any) -> Any:
        if not isinstance(next_url, str) or not next_url:
            return None
        parsed = urllib.parse.urlsplit(next_url)
        if parsed.scheme != "https" or parsed.hostname != self._host:
            raise PolygonDataError("Polygon pagination URL points to an untrusted host")
        query = dict(urllib.parse.parse_qsl(parsed.query, keep_blank_values=True))
        query["apiKey"] = self._api_key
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
        payload = response.json()
        if not isinstance(payload, Mapping):
            raise PolygonDataError("Polygon response must be a JSON object")
        return payload

    def _underlying(self, symbol: str, as_of: datetime) -> tuple[Decimal, datetime] | None:
        payload = self._get_json(
            f"/v2/snapshot/locale/us/markets/stocks/tickers/{urllib.parse.quote(symbol)}"
        )
        if payload.get("status") not in {None, "OK"}:
            raise PolygonDataError(f"Polygon returned status {payload.get('status')!r}")
        result = _as_mapping(payload.get("results"), "results")
        last = _as_mapping(result.get("last"), "results.last") if "last" in result else {}
        price = _optional_decimal(last.get("price"), "results.last.price", minimum=Decimal("0"))
        if price is None or price <= 0:
            raise PolygonDataError(f"Polygon returned no positive last price for {symbol}")
        timestamp = _optional_timestamp(
            last.get("timestamp"), "results.last.timestamp", unit="ms"
        ) or _optional_timestamp(result.get("updated"), "results.updated", unit="ms")
        if timestamp is None:
            raise PolygonDataError(f"Polygon returned no timestamp for {symbol}")
        if timestamp > as_of:
            # Live REST snapshots cannot serve a historical as_of; never back-date them.
            return None
        return price, timestamp

    def _vix(self, as_of: datetime) -> tuple[Decimal | None, datetime | None]:
        """Best-effort VIX level; a missing/unentitled index never fabricates a value."""
        try:
            payload = self._get_json("/v2/snapshot/locale/us/markets/indices/tickers/VIX")
        except HttpError as exc:
            if exc.status_code == 404:
                return None, None
            raise
        if payload.get("status") not in {None, "OK"}:
            return None, None
        result = payload.get("results")
        if not isinstance(result, Mapping):
            return None, None
        last = result.get("last")
        if not isinstance(last, Mapping):
            return None, None
        try:
            level = _decimal(last.get("price"), "VIX price", minimum=Decimal("0"))
            timestamp = _timestamp(last.get("timestamp"), "VIX timestamp", unit="ms")
        except PolygonDataError:
            return None, None
        if timestamp > as_of:
            return None, None
        return level, timestamp

    def _option_chain_pages(self, symbol: str) -> list[Mapping[str, Any]]:
        items: list[Mapping[str, Any]] = []
        payload = self._get_json(
            f"/v3/snapshot/options/{urllib.parse.quote(symbol)}",
            {"limit": str(PAGE_LIMIT), "sort": "ticker", "order": "asc"},
        )
        for _page in range(self._max_pages):
            results = payload.get("results")
            if results is not None and not isinstance(results, list):
                raise PolygonDataError("Polygon option chain results must be a list")
            for entry in results or []:
                if isinstance(entry, Mapping):
                    items.append(entry)
            next_url = payload.get("next_url")
            if not next_url:
                return items
            payload = self._follow_next_url(next_url)
            if payload is None:
                return items
        raise PolygonDataError(f"Polygon option chain exceeded {self._max_pages} pages")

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
            raise PolygonDataError(f"Option contract {raw_symbol} does not match {symbol}")
        if details.get("contract_type") is not None:
            contract_type = str(details["contract_type"]).lower()
            if contract_type not in {"call", "put"} or OptionRight(contract_type.upper()) != right:
                raise PolygonDataError(f"Option contract_type conflicts with OCC symbol {raw_symbol}")
        if details.get("strike_price") is not None:
            detail_strike = _decimal(
                details["strike_price"], "details.strike_price", minimum=Decimal("0.0001")
            )
            if detail_strike != strike:
                raise PolygonDataError(f"Option strike conflicts with OCC symbol {raw_symbol}")
        if details.get("expiration_date") is not None:
            try:
                detail_expiration = date.fromisoformat(str(details["expiration_date"]))
            except ValueError as exc:
                raise PolygonDataError("details.expiration_date is not an ISO date") from exc
            if detail_expiration != expiration:
                raise PolygonDataError(f"Option expiration conflicts with OCC symbol {raw_symbol}")

        quote_ts = self._quote_timestamp(item)
        if quote_ts is None or quote_ts > as_of:
            raise PolygonDataError(
                "Option quote timestamp is missing or newer than as_of",
                reason="quote_missing_or_after_as_of",
            )

        last_quote = _as_mapping(item.get("last_quote"), "last_quote")
        bid = _decimal(last_quote.get("bid"), "last_quote.bid", minimum=Decimal("0"))
        ask = _decimal(last_quote.get("ask"), "last_quote.ask", minimum=Decimal("0"))
        if ask <= 0 or ask < bid:
            raise PolygonDataError(f"Invalid bid/ask for {raw_symbol}")

        greeks = item.get("greeks") or {}
        if not isinstance(greeks, Mapping):
            raise PolygonDataError(f"Invalid greeks object for {raw_symbol}")
        delta = _optional_decimal(greeks.get("delta"), "greeks.delta")
        if delta is not None and not (Decimal("-1") <= delta <= Decimal("1")):
            raise PolygonDataError(f"Delta out of bounds for {raw_symbol}")
        iv = _optional_decimal(item.get("implied_volatility"), "implied_volatility", minimum=Decimal("0"))
        day = item.get("day") or {}
        if not isinstance(day, Mapping):
            raise PolygonDataError(f"Invalid day object for {raw_symbol}")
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
            metadata={"provider": "polygon:v3/snapshot/options"},
        )

    def get_snapshot(self, symbol: str, as_of: datetime) -> MarketSnapshot | None:
        """Return a point-in-time snapshot at/before ``as_of``, or ``None``.

        Raises :class:`PolygonDataError` on malformed/inconsistent vendor data
        instead of silently substituting defaults.
        """
        if as_of.tzinfo is None:
            raise ValueError("as_of must be timezone-aware")
        normalized = symbol.strip().upper()
        if not SYMBOL_PATTERN.match(normalized):
            raise ValueError(f"Invalid underlying symbol: {symbol!r}")

        try:
            underlying = self._underlying(normalized, as_of)
            if underlying is None:
                return None
            underlying_price, underlying_ts = underlying
            vix_level, vix_ts = self._vix(as_of)
        except HttpError as exc:
            if exc.status_code == 404:
                return None
            raise

        quotes: list[OptionQuote] = []
        issues: Counter[str] = Counter()
        for item in self._option_chain_pages(normalized):
            try:
                quotes.append(self._map_option(item, normalized, as_of, underlying_price))
            except PolygonDataError as exc:
                field_match = re.search(r"'([^']+)'", str(exc))
                key = exc.reason or (field_match.group(1) if field_match else "invalid_contract")
                issues[key] += 1
        if not quotes:
            raise PolygonDataError(
                f"Polygon returned no usable option quotes for {normalized} at {as_of.isoformat()}"
            )

        bundle_time = max([underlying_ts, *(quote.as_of for quote in quotes)], default=underlying_ts)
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
                "vix_source": "polygon:v2/snapshot/indices/VIX" if vix_level is not None else None,
                "missing_fields": ["iv_20d_hv_ratio", "tail_risk_score"],
                "reason": "Polygon does not provide IV/HV ratio or tail-risk score",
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
                "operator_provided" if self._earnings_events else "NOT_PROVIDED_BY_POLYGON"
            ),
            "fetched_at": self._clock().isoformat(),
        }
        if self._regime_provider is not None:
            snapshot.regime = self._regime_provider(snapshot)
        # Second lookahead guard: reuse the exact point-in-time cache semantics.
        self._cache.put(snapshot)
        return self._cache.get(normalized, as_of, required=False)
