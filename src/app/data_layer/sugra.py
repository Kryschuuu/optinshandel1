"""Sugra API fallback adapter (https://sugra.systems, API at https://sugra.ai).

Authentication: ``x-api-key`` header. Every data response is wrapped as ``{"data": ..., "meta": ...}``.

Verification status (read this before relying on the adapter):

* Taken from the vendor documentation (docs.sugra.ai) and the official ``Sugra-Systems``
  repositories: the quote, expirations and chain paths, ``regularMarketPrice`` /
  ``regularMarketTime``, the chain contract fields, the ``data`` + ``meta`` envelope,
  the ``x-api-key`` header and the ``/api/v1/cboe/volatility`` path.
* **Not documented**: the name of the value field inside ``/api/v1/cboe/volatility`` and
  whether the quote endpoint accepts the index symbol ``^VIX``. Both are tried; if neither
  works the VIX stays unknown and ``doctor`` prints the field names the vendor sent.
* Not yet verified against a live response. Any mismatch raises
  :class:`SourceUnavailableError` with reason ``sugra_*``, so the rotation moves on
  instead of trading on a guessed value.

Sugra's free tier allows 50 requests per day; the failover cooldown exists to protect it.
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

from app.data_layer.base import SourceUnavailableError
from app.data_layer.expirations import select_expirations
from app.data_layer.massive import OCC_PATTERN, SYMBOL_PATTERN, EndpointProbe
from app.data_layer.snapshot_builder import build_snapshot
from app.schemas import EarningsEvent, MarketSnapshot, OptionQuote, OptionRight
from app.utils import utc_now
from app.vendor_transport import (
    HttpError,
    HttpRetryableError,
    HttpTransport,
    UrllibHttpTransport,
    request_with_retry,
)

SOURCE = "sugra"
DEFAULT_BASE_URL = "https://sugra.ai"
ALLOWED_HOSTS = frozenset({"sugra.ai"})

PATH_QUOTE = "/api/v2/quotes/{symbol}/price"
PATH_EXPIRATIONS = "/api/v2/quotes/{symbol}/options"
PATH_CHAIN = "/api/v2/quotes/{symbol}/options/{date}"
# Latest values for all tracked volatility indices (VIX, RVX, VVIX, ...).
PATH_VOLATILITY = "/api/v1/cboe/volatility"

LIVE_TOLERANCE = timedelta(minutes=5)
MAX_EXPIRATIONS = 4  # bounded request count (free tier budget)

_FIELD_PRICE = ("regularMarketPrice",)
_FIELD_BID = ("bid",)
_FIELD_ASK = ("ask",)
_FIELD_IV = ("implied_volatility", "impliedVolatility")
_FIELD_OI = ("open_interest", "openInterest")
_FIELD_VOLUME = ("volume",)
_FIELD_CONTRACT = ("contract_symbol", "contractSymbol")
# Never "close"/"previous close": a prior-day value must not pass as the current level.
_FIELD_VIX_VALUE = ("current_price", "value", "last", "last_price", "price", "level")
_VIX_NAMES = frozenset({"VIX", "^VIX", "_VIX"})
_FIELD_NAME = re.compile(r"^[A-Za-z0-9_]{1,32}$")


def _first(mapping: Mapping[str, Any], names: tuple[str, ...]) -> Any:
    for name in names:
        if mapping.get(name) is not None:
            return mapping[name]
    return None


def _to_decimal(value: Any, field: str) -> Decimal:
    if value is None or isinstance(value, bool):
        raise SourceUnavailableError(f"Sugra field {field} missing", reason=f"sugra_schema_{field}")
    try:
        number = Decimal(str(value))
    except (InvalidOperation, ValueError) as exc:
        raise SourceUnavailableError(
            f"Sugra field {field} invalid", reason=f"sugra_schema_{field}"
        ) from exc
    if not number.is_finite():
        raise SourceUnavailableError(
            f"Sugra field {field} not finite", reason=f"sugra_schema_{field}"
        )
    return number


def _parse_time(value: Any) -> datetime:
    if not isinstance(value, str) or not value:
        raise SourceUnavailableError(
            "Sugra meta.data_time missing", reason="sugra_schema_data_time"
        )
    try:
        stamp = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError as exc:
        raise SourceUnavailableError(
            "Sugra meta.data_time invalid", reason="sugra_schema_data_time"
        ) from exc
    if stamp.tzinfo is None:
        stamp = stamp.replace(tzinfo=UTC)
    return stamp.astimezone(UTC)


class SugraMarketDataAdapter:
    """Live-only ``MarketDataAdapter`` over the Sugra API."""

    source = SOURCE

    def __init__(
        self,
        api_key: str,
        *,
        transport: HttpTransport | None = None,
        base_url: str = DEFAULT_BASE_URL,
        timeout: float = 5.0,
        max_retries: int = 2,
        backoff_seconds: float = 0.25,
        sleep: Callable[[float], None] | None = None,
        clock: Callable[[], datetime] = utc_now,
        earnings_events: list[EarningsEvent] | None = None,
    ) -> None:
        if not api_key or not api_key.strip():
            raise ValueError("Sugra API key is required (SUGRA_API_KEY)")
        parsed = urllib.parse.urlsplit(base_url)
        if parsed.scheme != "https" or parsed.hostname not in ALLOWED_HOSTS:
            raise ValueError("Sugra base URL must be https://sugra.ai")
        self._api_key = api_key.strip()
        self._transport = transport or UrllibHttpTransport()
        self._base_url = base_url.rstrip("/")
        self._timeout = timeout
        self._max_retries = max_retries
        self._backoff = backoff_seconds
        self._sleep = sleep or time.sleep
        self.target_dte: int | None = None
        self.required_expirations: set[str] = set()
        self._clock = clock
        self._earnings = list(earnings_events or [])
        self.last_diagnostics: dict[str, Any] = {}

    # ----------------------------------------------------------------- HTTP

    def _get(
        self, path: str, params: Mapping[str, str] | None = None
    ) -> tuple[Mapping[str, Any], Mapping[str, Any]]:
        try:
            response = request_with_retry(
                self._transport,
                "GET",
                self._base_url + path,
                params=dict(params or {}),
                headers={"Accept": "application/json", "x-api-key": self._api_key},
                timeout=self._timeout,
                max_retries=self._max_retries,
                backoff_seconds=self._backoff,
                sleep=self._sleep,
                # 429 means the daily quota is used up: retrying would only burn requests.
                retry_statuses=(500, 502, 503, 504),
            )
        except HttpError as exc:
            # Only the status is surfaced: vendor bodies and keys never enter errors or logs.
            raise SourceUnavailableError(
                f"Sugra {path.split('?')[0]} returned HTTP {exc.status_code}",
                reason=f"sugra_http_{exc.status_code}",
            ) from exc
        except HttpRetryableError as exc:
            raise SourceUnavailableError(
                "Sugra transport failure", reason="sugra_transport"
            ) from exc
        try:
            payload = response.json()
        except HttpError as exc:
            raise SourceUnavailableError(
                "Sugra returned invalid JSON", reason="sugra_schema_envelope"
            ) from exc
        if not isinstance(payload, Mapping):
            raise SourceUnavailableError(
                "Sugra response is not an object", reason="sugra_schema_envelope"
            )
        data = payload.get("data")
        meta = payload.get("meta") if isinstance(payload.get("meta"), Mapping) else {}
        if not isinstance(data, Mapping):
            raise SourceUnavailableError(
                "Sugra response has no data object", reason="sugra_schema_envelope"
            )
        if meta.get("stale") is True:
            raise SourceUnavailableError("Sugra serves a stale copy", reason="sugra_stale")
        return data, meta

    def _quote(self, symbol: str) -> tuple[Decimal, datetime]:
        data, meta = self._get(PATH_QUOTE.format(symbol=urllib.parse.quote(symbol, safe="")))
        price = _to_decimal(_first(data, _FIELD_PRICE), "price")
        if price <= 0:
            raise SourceUnavailableError("Sugra price not positive", reason="sugra_schema_price")
        market_time = data.get("regularMarketTime")
        if isinstance(market_time, (int, float)) and not isinstance(market_time, bool):
            return price, datetime.fromtimestamp(market_time, tz=UTC)
        return price, _parse_time(market_time or meta.get("data_time"))

    def _expirations(self, symbol: str) -> list[str]:
        data, _ = self._get(PATH_EXPIRATIONS.format(symbol=urllib.parse.quote(symbol, safe="")))
        raw = data.get("expirations")
        today = self._clock().date().isoformat()
        upcoming = sorted(str(item) for item in raw if str(item) >= today) if isinstance(raw, list) else []
        if not upcoming:
            raise SourceUnavailableError(
                "Sugra lists no expirations", reason="sugra_schema_expirations"
            )
        return upcoming

    def _chain(
        self, symbol: str, expiration: str
    ) -> list[tuple[Any, OptionRight]]:
        chain, _ = self._get(
            PATH_CHAIN.format(
                symbol=urllib.parse.quote(symbol, safe=""),
                date=urllib.parse.quote(expiration, safe=""),
            )
        )
        rows: list[tuple[Any, OptionRight]] = []
        for key, right in (("calls", OptionRight.CALL), ("puts", OptionRight.PUT)):
            side = chain.get(key)
            if not isinstance(side, list):
                raise SourceUnavailableError(f"Sugra chain has no {key}", reason="sugra_schema_chain")
            rows.extend((row, right) for row in side)
        return rows

    # ------------------------------------------------------------ snapshot

    def get_snapshot(self, symbol: str, as_of: datetime) -> MarketSnapshot | None:
        if as_of.tzinfo is None:
            raise ValueError("as_of must be timezone-aware")
        normalized = symbol.strip().upper()
        if not SYMBOL_PATTERN.match(normalized):
            raise ValueError(f"Invalid underlying symbol: {symbol!r}")

        if self._clock() - as_of > LIVE_TOLERANCE:
            raise SourceUnavailableError(
                "Sugra serves live data only; a historical as_of is not available",
                reason="sugra_live_only",
            )

        price, underlying_ts = self._quote(normalized)
        vix_level, vix_ts, vix_reason, vix_source = self._vix()

        quotes: list[OptionQuote] = []
        issues: Counter[str] = Counter()
        for expiration in select_expirations(
            self._expirations(normalized),
            today=self._clock().date(),
            limit=MAX_EXPIRATIONS,
            target_dte=self.target_dte,
            required=self.required_expirations,
        ):
            for row, right in self._chain(normalized, expiration):
                try:
                    quotes.append(self._map_row(row, normalized, right, price, underlying_ts))
                except SourceUnavailableError as exc:
                    issues[exc.reason] += 1
                except ValueError:  # e.g. impossible date or value outside the schema
                    issues["invalid_contract"] += 1

        self.last_diagnostics = {
            "underlying_price": str(price),
            "underlying_as_of": underlying_ts.isoformat(),
            "skipped_quote_reasons": dict(issues),
            "earnings_calendar": "operator_provided" if self._earnings else "NOT_PROVIDED_BY_SUGRA",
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
            vix_source=vix_source,
            earnings_events=self._earnings,
        )

    def _vix(self) -> tuple[Decimal | None, datetime | None, str | None, str | None]:
        """Best-effort VIX as ``(level, timestamp, reason, source)``.

        A missing index never aborts the snapshot. The index quote is tried first because
        its fields are documented; the volatility overview is the fallback.
        """
        self._vix_fields: list[str] = []
        try:
            level, stamp = self._quote("^VIX")
            return level, stamp, None, "sugra:/api/v2/quotes/^VIX/price"
        except SourceUnavailableError:
            pass
        try:
            data, meta = self._get(PATH_VOLATILITY)
        except SourceUnavailableError as exc:
            return None, None, exc.reason, None
        indices = data.get("indices")
        if not isinstance(indices, list):
            return None, None, "sugra_schema_indices", None
        for item in indices:
            if isinstance(item, Mapping) and item.get("symbol") in _VIX_NAMES:
                try:
                    level = _to_decimal(_first(item, _FIELD_VIX_VALUE), "vix_value")
                    stamp = _parse_time(meta.get("data_time"))
                except SourceUnavailableError as exc:
                    # Field *names* only, so an operator can report the real schema.
                    self._vix_fields = sorted(str(k) for k in item if _FIELD_NAME.match(str(k)))
                    return None, None, exc.reason, None
                if level <= 0:
                    return None, None, "sugra_vix_not_positive", None
                return level, stamp, None, "sugra:/api/v1/cboe/volatility"
        return None, None, "sugra_vix_missing", None

    def _map_row(
        self,
        row: Any,
        symbol: str,
        right: OptionRight,
        underlying_price: Decimal,
        underlying_ts: datetime,
    ) -> OptionQuote:
        if not isinstance(row, Mapping):
            raise SourceUnavailableError("row not an object", reason="sugra_schema_row")
        contract = str(_first(row, _FIELD_CONTRACT) or "")
        if contract.startswith("O:"):
            contract = contract[2:]
        match = OCC_PATTERN.match(contract)
        if match is None or match.group(1) != symbol:
            raise SourceUnavailableError("contract symbol invalid", reason="contract_symbol")
        if (match.group(3) == "C") != (right == OptionRight.CALL):
            raise SourceUnavailableError("right mismatch", reason="right_mismatch")
        expiration = date(
            2000 + int(match.group(2)[:2]), int(match.group(2)[2:4]), int(match.group(2)[4:6])
        )
        strike = Decimal(match.group(4)) / Decimal("1000")
        bid = _to_decimal(_first(row, _FIELD_BID), "bid")
        ask = _to_decimal(_first(row, _FIELD_ASK), "ask")
        if bid < 0 or ask <= 0 or ask < bid:
            raise SourceUnavailableError("bid/ask invalid", reason="bid_ask")
        iv_raw = _first(row, _FIELD_IV)
        iv = _to_decimal(iv_raw, "iv") if iv_raw is not None else None
        return OptionQuote(
            option_symbol=contract,
            underlying_symbol=symbol,
            expiration=expiration,
            strike=strike,
            right=right,
            bid=bid,
            ask=ask,
            delta=None,
            iv=iv,
            volume=_count(_first(row, _FIELD_VOLUME)),
            open_interest=_count(_first(row, _FIELD_OI)),
            underlying_price=underlying_price,
            as_of=underlying_ts,
            source=SOURCE,
            metadata={"provider": "sugra:options-chain"},
        )

    def probe(self, symbol: str) -> list[EndpointProbe]:
        """Read-only checks for ``doctor``. Never includes the key."""
        normalized = symbol.strip().upper()
        results: list[EndpointProbe] = []
        expirations: list[str] = []

        def quote() -> str:
            price, stamp = self._quote(normalized)
            return f"{normalized} {price} (Stand {stamp.isoformat()})"

        def listing() -> str:
            expirations.extend(self._expirations(normalized))
            return f"{len(expirations)} expirations"

        def chain() -> str:
            if not expirations:
                raise SourceUnavailableError("no expirations", reason="sugra_schema_expirations")
            price, stamp = Decimal("1"), self._clock()
            rows = self._chain(normalized, expirations[0])
            usable = 0
            for row, right in rows:
                try:
                    self._map_row(row, normalized, right, price, stamp)
                    usable += 1
                except (SourceUnavailableError, ValueError):
                    pass
            if not usable:
                raise SourceUnavailableError(
                    "no usable contracts", reason="no_usable_option_quotes"
                )
            return f"{usable}/{len(rows)} Kontrakte mit bid/ask ({expirations[0]})"

        def vix() -> str:
            level, _ts, reason, _source = self._vix()
            if level is None:
                detail = reason or "vix"
                if self._vix_fields:
                    detail += f" (Felder der Antwort: {', '.join(self._vix_fields)})"
                raise SourceUnavailableError("VIX unavailable", reason=detail)
            return f"VIX {level}"

        for name, check in (
            ("quote", quote),
            ("options expirations", listing),
            ("options chain", chain),
            ("volatility index (VIX)", vix),
        ):
            try:
                results.append(EndpointProbe(name, True, check()))
            except SourceUnavailableError as exc:
                results.append(EndpointProbe(name, False, exc.reason))
        return results


def _count(value: Any) -> int:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return 0
    if number != number or number < 0:
        return 0
    return int(number)
