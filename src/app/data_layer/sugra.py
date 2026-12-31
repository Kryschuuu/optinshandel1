"""Sugra API fallback adapter (https://sugra.systems, API at https://sugra.ai).

Authentication: ``x-api-key`` header. Every data response is wrapped as ``{"data": ..., "meta": ...}``.

Verification status (read this before relying on the adapter):

* Documented and used here: the ``data`` + ``meta`` envelope, ``meta.data_time`` as the source
  timestamp, the ``x-api-key`` header, the ``/api/v1/cboe/volatility`` endpoint (volatility
  index values), and the ``expiry`` query parameter of the Cboe option chain.
* **Not verified against a live response**: the exact paths of the stock quote, the option
  expirations and the stock option chain, and their field names. They are isolated in the
  ``PATH_*`` constants and in the ``_FIELD_*`` aliases below. Any mismatch raises
  :class:`SourceUnavailableError` with reason ``sugra_schema_*``, so the rotation moves on to
  the next source instead of trading on a guessed value.

Sugra's free tier allows 50 requests per day; the failover cooldown exists to protect it.
"""

from __future__ import annotations

import urllib.parse
from collections import Counter
from collections.abc import Callable, Mapping
from datetime import UTC, date, datetime
from decimal import Decimal, InvalidOperation
from typing import Any

from app.data_layer.base import SourceUnavailableError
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

# UNVERIFIED stock-side paths (see module docstring). Change here only after a live check.
PATH_QUOTE = "/api/v2/quotes/{symbol}"
PATH_EXPIRATIONS = "/api/v1/options/{symbol}/expirations"
PATH_CHAIN = "/api/v1/options/{symbol}/chain"
# Documented: latest values for all tracked volatility indices (VIX, RVX, VVIX, ...).
PATH_VOLATILITY = "/api/v1/cboe/volatility"

_FIELD_PRICE = ("price", "last", "last_price")
_FIELD_BID = ("bid",)
_FIELD_ASK = ("ask",)
_FIELD_IV = ("impliedVolatility", "implied_volatility", "iv")
_FIELD_OI = ("openInterest", "open_interest")
_FIELD_VOLUME = ("volume",)
_FIELD_CONTRACT = ("contractSymbol", "contract_symbol", "symbol")
_FIELD_STRIKE = ("strike", "strike_price")
_FIELD_VIX_VALUE = ("value", "last", "price", "level")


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
        self._sleep = sleep or (lambda _s: None)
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
        payload = response.json()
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
        return data, meta

    # ------------------------------------------------------------ snapshot

    def get_snapshot(self, symbol: str, as_of: datetime) -> MarketSnapshot | None:
        if as_of.tzinfo is None:
            raise ValueError("as_of must be timezone-aware")
        normalized = symbol.strip().upper()
        if not SYMBOL_PATTERN.match(normalized):
            raise ValueError(f"Invalid underlying symbol: {symbol!r}")

        quote_data, quote_meta = self._get(PATH_QUOTE.format(symbol=urllib.parse.quote(normalized)))
        price = _to_decimal(_first(quote_data, _FIELD_PRICE), "price")
        if price <= 0:
            raise SourceUnavailableError("Sugra price not positive", reason="sugra_schema_price")
        underlying_ts = _parse_time(quote_meta.get("data_time"))

        vix_level, vix_ts, vix_reason = self._vix()

        exp_data, _ = self._get(PATH_EXPIRATIONS.format(symbol=urllib.parse.quote(normalized)))
        expirations_raw = exp_data.get("expirations")
        if not isinstance(expirations_raw, list) or not expirations_raw:
            raise SourceUnavailableError(
                "Sugra lists no expirations", reason="sugra_schema_expirations"
            )

        quotes: list[OptionQuote] = []
        issues: Counter[str] = Counter()
        for expiration in expirations_raw[:4]:  # bounded request count (free tier budget)
            chain, _ = self._get(
                PATH_CHAIN.format(symbol=urllib.parse.quote(normalized)),
                {"expiry": str(expiration)},
            )
            for key, right in (("calls", OptionRight.CALL), ("puts", OptionRight.PUT)):
                rows = chain.get(key)
                if not isinstance(rows, list):
                    raise SourceUnavailableError(
                        f"Sugra chain has no {key}", reason="sugra_schema_chain"
                    )
                for row in rows:
                    try:
                        quotes.append(self._map_row(row, normalized, right, price, underlying_ts))
                    except SourceUnavailableError as exc:
                        issues[exc.reason] += 1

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
            vix_source="sugra:/api/v1/cboe/volatility" if vix_level is not None else None,
            earnings_events=self._earnings,
        )

    def _vix(self) -> tuple[Decimal | None, datetime | None, str | None]:
        """Best-effort VIX. A missing index never aborts the snapshot; the reason is recorded."""
        try:
            data, meta = self._get(PATH_VOLATILITY)
        except SourceUnavailableError as exc:
            return None, None, exc.reason
        indices = data.get("indices")
        if not isinstance(indices, list):
            return None, None, "sugra_schema_indices"
        for item in indices:
            if isinstance(item, Mapping) and item.get("symbol") == "VIX":
                try:
                    level = _to_decimal(_first(item, _FIELD_VIX_VALUE), "vix_value")
                    stamp = _parse_time(meta.get("data_time"))
                except SourceUnavailableError as exc:
                    return None, None, exc.reason
                if level <= 0:
                    return None, None, "sugra_vix_not_positive"
                return level, stamp, None
        return None, None, "sugra_vix_missing"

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
        checks: list[tuple[str, Callable[[], str]]] = [
            ("quote", lambda: self._probe_quote(normalized)),
            ("options expirations", lambda: self._probe_expirations(normalized)),
            ("volatility index (VIX)", self._probe_vix),
        ]
        for name, check in checks:
            try:
                results.append(EndpointProbe(name, True, check()))
            except SourceUnavailableError as exc:
                results.append(EndpointProbe(name, False, exc.reason))
        return results

    def _probe_quote(self, symbol: str) -> str:
        data, meta = self._get(PATH_QUOTE.format(symbol=urllib.parse.quote(symbol)))
        price = _to_decimal(_first(data, _FIELD_PRICE), "price")
        return f"{symbol} {price} (data_time {_parse_time(meta.get('data_time')).isoformat()})"

    def _probe_expirations(self, symbol: str) -> str:
        data, _ = self._get(PATH_EXPIRATIONS.format(symbol=urllib.parse.quote(symbol)))
        expirations = data.get("expirations")
        if not isinstance(expirations, list) or not expirations:
            raise SourceUnavailableError("no expirations", reason="sugra_schema_expirations")
        return f"{len(expirations)} expirations"

    def _probe_vix(self) -> str:
        level, _ts, reason = self._vix()
        if level is None:
            raise SourceUnavailableError(f"VIX unavailable ({reason})", reason=reason or "vix")
        return f"VIX {level}"


def _count(value: Any) -> int:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return 0
    if number != number or number < 0:
        return 0
    return int(number)
