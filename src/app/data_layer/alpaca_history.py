"""Import real historical option chains from Alpaca into `MarketSnapshot` JSON.

This is the bridge between real market data and the backtester: it downloads
daily option bars, contracts and underlying bars from Alpaca's Market Data API
and writes exactly the ``{"snapshots": [...]}`` format that
``python -m app backtest --data`` and ``scripts/backtest_2y.py --data-dir``
already read. No strategy code changes.

What is real, what is modelled
------------------------------
The free "Basic" plan delivers **daily bars** for options and stocks, not
historical NBBO quotes. Everything below is therefore either measured or
explicitly modelled, and the manifest records which is which:

============================  ===============================================
Field                         Origin
============================  ===============================================
underlying close, spot        real (``/v2/stocks/{symbol}/bars``)
strike, expiry, right, style  real (``/v1beta1/options/contracts``)
option close, volume          real (``/v1beta1/options/bars``)
bid/ask                       **modelled** spread around the close
implied volatility            **derived**: inverted from the close (bisection)
delta                         **derived**: Black-Scholes from that IV
open interest                 0 (``none``) or the *current* snapshot
                              (``current``), never point-in-time
VIX level                     **proxy**: at-the-money IV x 100
tail risk score               operator setting (see ``enrich.py``)
============================  ===============================================

Consequences, stated plainly:

* Costs are modelled. A profit that only exists as the mid price is not a
  profit; the backtest charges the modelled spread on both sides.
* Without point-in-time open interest the production risk gate would block
  every trade (``min_open_interest=20``). Use ``--open-interest current`` as a
  liquidity proxy, or run the backtest with the ``no_open_interest`` risk
  profile, which relaxes **only** that single check and says so in the report.
* The free feed is limited to data older than 15 minutes, which is irrelevant
  for a two-year backtest but rules out intraday simulation.

Everything is injectable: credentials go into headers only, never into logs or
error messages, and the HTTP transport can be replaced by fixtures in tests.
"""

from __future__ import annotations

import json
import math
import time
import urllib.parse
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from datetime import time as dtime
from decimal import Decimal
from pathlib import Path
from typing import Any

from app.data_layer.enrich import black_scholes_delta, realized_volatility
from app.data_layer.regime import RegimeClassifier
from app.schemas import (
    DataQuality,
    MarketSnapshot,
    OptionQuote,
    OptionRight,
)
from app.vendor_transport import (
    HttpError,
    HttpRetryableError,
    HttpTransport,
    UrllibHttpTransport,
    request_with_retry,
)

#: Only these hosts may be contacted; a wrong base URL fails before any I/O.
ALLOWED_HOSTS = ("data.alpaca.markets", "paper-api.alpaca.markets")

DATA_BASE_URL = "https://data.alpaca.markets"
TRADING_BASE_URL = "https://paper-api.alpaca.markets"

#: Options quote/trade aggregation feed. ``indicative`` works on the free plan.
FEEDS = ("indicative", "opra")
#: Contract statuses of ``/v2/options/contracts``. ``active`` alone answers
#: empty for any expiration window already in the past (those contracts are
#: ``inactive``), so history imports must query both and merge.
CONTRACT_STATUSES = ("active", "inactive")
#: Alpaca returns bars sorted by symbol, so a page may contain one symbol only.
MAX_SYMBOLS_PER_REQUEST = 100
#: Alpaca's own limit for these endpoints.
MAX_PAGE_LIMIT = 10_000

SOURCE = "alpaca-history"
_MARKET_CLOSE = dtime(21, 0, tzinfo=UTC)
_TICK = Decimal("0.01")


class AlpacaHistoryError(RuntimeError):
    """A history import failed with a short, secret-free machine reason."""

    def __init__(self, message: str, reason: str) -> None:
        self.reason = reason
        super().__init__(message)


#: Accepted variable names for the API key, in priority order. Alpaca's own names
#: win; the repo also stores paper keys as ``ALPACA_PAPER_API_KEY`` in ``.env``.
KEY_ENV_NAMES = (
    "APCA_API_KEY_ID",
    "ALPACA_PAPER_API_KEY",
    "OPTINSHANDEL_ALPACA_PAPER_API_KEY",
    "OPTINSHANDEL_ALPACA_DATA_KEY",
    "ALPACA_API_KEY_ID",
)
SECRET_ENV_NAMES = (
    "APCA_API_SECRET_KEY",
    "ALPACA_PAPER_API_SECRET",
    "OPTINSHANDEL_ALPACA_PAPER_API_SECRET",
    "OPTINSHANDEL_ALPACA_DATA_SECRET",
    "ALPACA_API_SECRET_KEY",
)


def _parse_env_file(path: Path) -> dict[str, str]:
    """Minimal ``.env`` reader used when python-dotenv is unavailable."""
    values: dict[str, str] = {}
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except OSError:
        return values
    for raw in lines:
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        if line.startswith("export "):
            line = line[len("export ") :]
        name, _, value = line.partition("=")
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "'\"":
            value = value[1:-1]
        elif " #" in value:
            value = value.split(" #", 1)[0].rstrip()
        values[name.strip()] = value
    return values


def load_env_layers(
    *,
    environ: Mapping[str, str] | None = None,
    dotenv_files: Sequence[str | Path] | None = None,
) -> dict[str, str]:
    """Merge ``.env`` files with the process environment (environment wins).

    ``.env`` is read because the paper keys of this repository live there and a
    shell export is not required. Later files override earlier ones, exactly like
    :class:`app.config.Settings`, and the real environment overrides all files.
    """
    import os

    from app.config import env_file_candidates

    merged: dict[str, str] = {}
    for candidate in dotenv_files if dotenv_files is not None else env_file_candidates():
        path = Path(candidate)
        if not path.is_file():
            continue
        try:
            from dotenv import dotenv_values

            values = {str(key): str(value) for key, value in dotenv_values(path).items()
                      if value is not None}
        except ImportError:  # pragma: no cover - python-dotenv ships with pydantic-settings
            values = _parse_env_file(path)
        merged.update(values)
    merged.update(dict(os.environ if environ is None else environ))
    return {key: value for key, value in merged.items() if value}


@dataclass(frozen=True)
class AlpacaCredentials:
    """API key pair. ``repr``/``str`` are masked so logs cannot leak them."""

    key_id: str
    secret_key: str
    #: Name of the variable the pair came from; never the value itself.
    source: str = "explicit"

    def __repr__(self) -> str:  # pragma: no cover - defensive, asserted in tests
        return f"AlpacaCredentials(key_id={'***' if self.key_id else ''}, secret_key=***)"

    __str__ = __repr__

    def describe(self) -> str:
        """Human-readable origin of the keys, safe for logs."""
        if self.source == "explicit":
            return "Argumente (--api-key/--api-secret)"
        if self.source == "environment":
            return "Umgebung (.env / Shell)"
        return f"{self.source} (.env / Shell)"

    def headers(self) -> dict[str, str]:
        return {
            "APCA-API-KEY-ID": self.key_id,
            "APCA-API-SECRET-KEY": self.secret_key,
            "accept": "application/json",
        }

    @classmethod
    def resolve(
        cls,
        *,
        key_id: str | None = None,
        secret_key: str | None = None,
        environ: Mapping[str, str] | None = None,
        dotenv_files: Sequence[str | Path] | None = None,
    ) -> AlpacaCredentials:
        """Resolve the key pair from arguments, the environment or ``.env``.

        Order: explicit arguments, then ``APCA_API_KEY_ID``/``APCA_API_SECRET_KEY``
        (Alpaca's native names), then ``ALPACA_PAPER_API_KEY``/
        ``ALPACA_PAPER_API_SECRET`` as used in this repo's ``.env``.
        """
        if key_id and secret_key:
            return cls(key_id=key_id, secret_key=secret_key, source="explicit")

        env = load_env_layers(environ=environ, dotenv_files=dotenv_files)
        found_key = next((name for name in KEY_ENV_NAMES if env.get(name)), None)
        found_secret = next((name for name in SECRET_ENV_NAMES if env.get(name)), None)
        if found_key and found_secret:
            return cls(
                key_id=env[found_key],
                secret_key=env[found_secret],
                source=found_key,
            )
        if found_key or found_secret:
            missing = "APCA_API_SECRET_KEY/ALPACA_PAPER_API_SECRET" if found_key else (
                "APCA_API_KEY_ID/ALPACA_PAPER_API_KEY"
            )
            raise AlpacaHistoryError(
                f"Alpaca credentials incomplete: {missing} is missing",
                reason="missing_credentials",
            )
        accepted = ", ".join(KEY_ENV_NAMES[:3])
        raise AlpacaHistoryError(
            "Alpaca credentials missing: set APCA_API_KEY_ID and APCA_API_SECRET_KEY "
            f"or ALPACA_PAPER_API_KEY and ALPACA_PAPER_API_SECRET (in .env or the shell). "
            f"Accepted key names: {accepted}",
            reason="missing_credentials",
        )

    @classmethod
    def from_env(cls, environ: Mapping[str, str] | None = None) -> AlpacaCredentials:
        """Backwards-compatible alias for :meth:`resolve` (environment only)."""
        return cls.resolve(environ=environ)

    @classmethod
    def create(cls, key_id: str | None, secret_key: str | None) -> AlpacaCredentials:
        """Explicit arguments first, otherwise ``.env``/environment."""
        return cls.resolve(key_id=key_id, secret_key=secret_key)


def _validate_base(url: str) -> str:
    parsed = urllib.parse.urlsplit(url)
    if parsed.scheme != "https" or parsed.hostname not in ALLOWED_HOSTS:
        allowed = ", ".join(ALLOWED_HOSTS)
        raise AlpacaHistoryError(
            f"Base URL must be https on one of: {allowed}", reason="invalid_base_url"
        )
    return url.rstrip("/")


class AlpacaHistoryClient:
    """Small, injectable REST client for Alpaca's historical endpoints.

    Only the stdlib is used and every call goes through
    :func:`app.vendor_transport.request_with_retry`, so 429/5xx are retried with
    exponential backoff while 4xx (bad key, wrong plan) fail immediately.
    """

    def __init__(
        self,
        credentials: AlpacaCredentials,
        *,
        transport: HttpTransport | None = None,
        data_base_url: str = DATA_BASE_URL,
        trading_base_url: str = TRADING_BASE_URL,
        calls_per_minute: int = 180,
        timeout: float = 20.0,
        max_retries: int = 4,
        backoff_seconds: float = 0.5,
        page_limit: int = MAX_PAGE_LIMIT,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        if calls_per_minute < 1:
            raise ValueError("calls_per_minute must be positive")
        if not 1 <= page_limit <= MAX_PAGE_LIMIT:
            raise ValueError(f"page_limit must be between 1 and {MAX_PAGE_LIMIT}")
        self._credentials = credentials
        self._transport = transport or UrllibHttpTransport()
        self._data_base = _validate_base(data_base_url)
        self._trading_base = _validate_base(trading_base_url)
        self._min_interval = 60.0 / calls_per_minute
        self._timeout = timeout
        self._max_retries = max_retries
        self._backoff = backoff_seconds
        self._page_limit = page_limit
        self._sleep = sleep
        self._last_call = 0.0
        self.calls = 0

    # -- plumbing ---------------------------------------------------------
    def _throttle(self) -> None:
        if self._min_interval <= 0:
            return
        elapsed = time.monotonic() - self._last_call
        if elapsed < self._min_interval:
            self._sleep(self._min_interval - elapsed)
        self._last_call = time.monotonic()

    def _get(self, base: str, path: str, params: Mapping[str, str]) -> dict[str, Any]:
        self._throttle()
        self.calls += 1
        try:
            response = request_with_retry(
                self._transport,
                "GET",
                base + path,
                params=params,
                headers=self._credentials.headers(),
                timeout=self._timeout,
                max_retries=self._max_retries,
                backoff_seconds=self._backoff,
                sleep=self._sleep,
            )
        except HttpError as exc:
            hints = {
                401: "key rejected (401) — check APCA/ALPACA_PAPER key and secret",
                403: "no permission for this endpoint (403) — the market-data plan may not include it",
                404: (
                    "endpoint or resource not found (404) — contract specs live on "
                    "paper-api/v2/options/contracts, bars on data/v1beta1/options/bars"
                ),
                429: "rate limit (429) — lower --calls-per-minute",
            }
            hint = hints.get(exc.status_code, f"HTTP {exc.status_code}")
            raise AlpacaHistoryError(
                f"Alpaca rejected {base}{path}: {hint}", reason=f"http_{exc.status_code}"
            ) from exc
        except HttpRetryableError as exc:
            raise AlpacaHistoryError(
                f"Alpaca unreachable for {path}", reason="transport"
            ) from exc
        payload = response.json()
        if not isinstance(payload, dict):
            raise AlpacaHistoryError(f"Alpaca returned no JSON object for {path}", reason="schema")
        return payload

    def _paginate(
        self,
        base: str,
        path: str,
        params: Mapping[str, str],
        *,
        keys: Sequence[str],
    ) -> Iterator[dict[str, Any]]:
        """Yield every item of a paginated endpoint (``next_page_token``)."""
        token: str | None = None
        pages = 0
        while True:
            page_params = dict(params)
            page_params["limit"] = str(self._page_limit)
            if token:
                page_params["page_token"] = token
            payload = self._get(base, path, page_params)
            items: Any = None
            for key in keys:
                if key in payload:
                    items = payload[key]
                    break
            if not isinstance(items, list):
                # Option bars are keyed by symbol and use their own loop; a list is
                # the only shape these endpoints may return here.
                raise AlpacaHistoryError(
                    f"Unexpected payload shape for {path}", reason="schema"
                )
            yield from items
            token = payload.get("next_page_token")
            if not token:
                return
            pages += 1
            if pages > 10_000:  # defensive: never loop forever on a bad token
                raise AlpacaHistoryError(
                    f"Pagination for {path} exceeded the page budget", reason="pagination"
                )

    # -- endpoints --------------------------------------------------------
    def stock_bars(
        self, symbol: str, start: date, end: date, *, adjustment: str = "split"
    ) -> dict[date, float]:
        """Daily closes of the underlying, ``{date: close}`` (real data)."""
        path = f"/v2/stocks/{urllib.parse.quote(symbol.upper())}/bars"
        params = {
            "timeframe": "1Day",
            "start": start.isoformat(),
            "end": (end + timedelta(days=1)).isoformat(),
            "adjustment": adjustment,
            "sort": "asc",
        }
        closes: dict[date, float] = {}
        for bar in self._paginate(DATA_BASE_URL, path, params, keys=("bars",)):
            day = _bar_date(bar.get("t"))
            close = bar.get("c")
            if day is None or not isinstance(close, (int, float)) or close <= 0:
                continue
            closes[day] = float(close)
        if not closes:
            raise AlpacaHistoryError(
                f"Alpaca returned no daily bars for {symbol}", reason="no_underlying_bars"
            )
        return closes

    def option_contracts(
        self,
        underlying: str,
        *,
        expiration_gte: date,
        expiration_lte: date,
        statuses: Sequence[str] = CONTRACT_STATUSES,
    ) -> list[dict[str, Any]]:
        """Active **and** expired contract specs (strike, expiry, right) — real data.

        Alpaca returns only ``status=active`` contracts by default; everything
        that has already expired is ``inactive``.  A historical expiration window
        (e.g. ``2024-02-01`` to ``2026-01-01``) therefore contains *only*
        inactive contracts and the active-only query answers empty — the cause of
        the historical ``no_contracts`` failures.  Both statuses are queried and
        merged (deduplicated by OCC symbol, first occurrence wins).
        """
        if not statuses:
            raise ValueError("statuses must not be empty")
        unknown = [status for status in statuses if status not in CONTRACT_STATUSES]
        if unknown:
            raise ValueError(f"contract status must be one of {CONTRACT_STATUSES}, not {unknown}")
        params = {
            "underlying_symbols": underlying.upper(),
            "expiration_date_gte": expiration_gte.isoformat(),
            "expiration_date_lte": expiration_lte.isoformat(),
        }
        # Contract specs live on the *trading* API (/v2/options/contracts); the
        # data host only serves bars and snapshots. Asking the wrong host returns
        # a misleading 404 even with a perfect key.
        merged: dict[str, dict[str, Any]] = {}
        for status in statuses:
            for contract in self._paginate(
                TRADING_BASE_URL,
                "/v2/options/contracts",
                {**params, "status": status},
                keys=("option_contracts", "contracts"),
            ):
                symbol = contract.get("symbol")
                if isinstance(symbol, str) and symbol not in merged:
                    merged[symbol] = contract
        contracts = list(merged.values())
        if not contracts:
            raise AlpacaHistoryError(
                f"Alpaca returned no contracts for {underlying}",
                reason="no_contracts",
            )
        return contracts

    def option_bars(
        self,
        symbols: Sequence[str],
        start: date,
        end: date,
        *,
        feed: str = "indicative",
        progress: Callable[[int, int], None] | None = None,
    ) -> dict[str, list[dict[str, Any]]]:
        """Daily bars per contract symbol, chunked to Alpaca's 100-symbol limit."""
        if feed not in FEEDS:
            raise ValueError(f"feed must be one of {FEEDS}")
        unique = sorted({symbol for symbol in symbols if symbol})
        chunks = [
            unique[index : index + MAX_SYMBOLS_PER_REQUEST]
            for index in range(0, len(unique), MAX_SYMBOLS_PER_REQUEST)
        ]
        bars: dict[str, list[dict[str, Any]]] = {}
        for index, chunk in enumerate(chunks, start=1):
            # This endpoint answers with ``{"bars": {SYMBOL: [...]}}``: the bars
            # themselves carry no symbol, so the page is merged per key instead
            # of being flattened (flattening would lose the mapping).
            token: str | None = None
            while True:
                params = {
                    "symbols": ",".join(chunk),
                    "timeframe": "1Day",
                    "start": start.isoformat(),
                    "end": (end + timedelta(days=1)).isoformat(),
                    "feed": feed,
                    "limit": str(self._page_limit),
                }
                if token:
                    params["page_token"] = token
                payload = self._get(DATA_BASE_URL, "/v1beta1/options/bars", params)
                page = payload.get("bars")
                if isinstance(page, dict):
                    for symbol, rows in page.items():
                        if isinstance(rows, list):
                            bars.setdefault(symbol, []).extend(rows)
                token = payload.get("next_page_token")
                if not token:
                    break
            if progress is not None:
                progress(index, len(chunks))
        return bars

    def open_interest(self, underlying: str) -> dict[str, int]:
        """**Current** open interest per contract from the trading API.

        Alpaca exposes open interest only outside the market-data API, and only
        as a *current* value — it is not point in time. Use it as a liquidity
        proxy, never as a historical measurement.
        """
        params = {"underlying_symbols": underlying.upper(), "status": "active"}
        result: dict[str, int] = {}
        for contract in self._paginate(
            TRADING_BASE_URL, "/v2/options/contracts", params, keys=("option_contracts",)
        ):
            symbol = contract.get("symbol")
            if not isinstance(symbol, str):
                continue
            raw = contract.get("open_interest")
            try:
                result[symbol] = max(int(raw), 0) if raw is not None else 0
            except (TypeError, ValueError):
                result[symbol] = 0
        return result


def _bar_date(value: Any) -> date | None:
    if not isinstance(value, str):
        return None
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00")).date()
    except ValueError:
        return None


def implied_volatility(
    price: float,
    *,
    spot: float,
    strike: float,
    years: float,
    rate: float,
    right: OptionRight,
    lower: float = 1e-4,
    upper: float = 5.0,
    iterations: int = 80,
) -> float | None:
    """Invert Black-Scholes for the volatility (deterministic bisection).

    Returns ``None`` when the price is outside the no-arbitrage band, in which
    case the quote simply keeps ``iv=None`` and the risk gate stays fail-closed.
    """
    if price <= 0 or spot <= 0 or strike <= 0 or years <= 0:
        return None
    intrinsic = max(spot - strike, 0.0) if right == OptionRight.CALL else max(strike - spot, 0.0)
    if price < intrinsic * 0.999:
        return None
    discount = math.exp(-rate * years)
    if right == OptionRight.CALL:
        upper_bound = spot
    else:
        upper_bound = strike * discount
    if price > upper_bound:
        return None
    for _ in range(iterations):
        middle = (lower + upper) / 2.0
        value = _black_scholes_price(spot, strike, years, middle, rate, right)
        if value > price:
            upper = middle
        else:
            lower = middle
    return (lower + upper) / 2.0


def _black_scholes_price(
    spot: float, strike: float, years: float, vol: float, rate: float, right: OptionRight
) -> float:
    if years <= 0 or vol <= 0:
        return max(spot - strike, 0.0) if right == OptionRight.CALL else max(strike - spot, 0.0)
    root = math.sqrt(years)
    d1 = (math.log(spot / strike) + (rate + 0.5 * vol * vol) * years) / (vol * root)
    d2 = d1 - vol * root
    discount = math.exp(-rate * years)
    cum = lambda value: 0.5 * (1.0 + math.erf(value / math.sqrt(2.0)))  # noqa: E731
    if right == OptionRight.CALL:
        return spot * cum(d1) - strike * discount * cum(d2)
    return strike * discount * cum(-d2) - spot * cum(-d1)


def _years_left(expiration: date, as_of: datetime) -> float:
    return (datetime.combine(expiration, _MARKET_CLOSE) - as_of).total_seconds() / (365 * 86400)


@dataclass(frozen=True)
class ImportConfig:
    """Everything that shapes one symbol's import (all defaulted, all logged)."""

    symbol: str
    start: date
    end: date
    feed: str = "indicative"
    rate: float = 0.04
    max_dte: int = 105
    strike_window: float = 0.15
    min_quotes: int = 20
    spread_base: float = 0.02
    spread_slope: float = 0.30
    spread_cap: float = 0.25
    min_volume: int = 0
    red_day_pct: float = 0.01
    tail_risk_score: Decimal = Decimal("0.25")
    open_interest: str = "none"
    max_contracts: int = 20_000
    #: Extra calendar days of underlying bars fetched *before* ``start`` so the
    #: 20-day realised volatility exists on the very first emitted snapshot.
    warmup_days: int = 45

    def __post_init__(self) -> None:
        if self.start > self.end:
            raise ValueError("start must not be after end")
        if self.feed not in FEEDS:
            raise ValueError(f"feed must be one of {FEEDS}")
        if self.open_interest not in {"none", "current"}:
            raise ValueError("open_interest must be 'none' or 'current'")
        if not 0 <= self.strike_window < 1:
            raise ValueError("strike_window must be in [0, 1)")
        if not 0 <= self.tail_risk_score <= 1:
            raise ValueError("tail_risk_score must be within [0, 1]")
        if self.min_quotes < 1:
            raise ValueError("min_quotes must be at least 1")


def _modeled_spread(mid: float, *, log_moneyness: float, config: ImportConfig) -> tuple[Decimal, Decimal]:
    """Symmetric spread around the close; wider the further from the money."""
    if mid <= 0:
        return Decimal("0.01"), Decimal("0.02")
    spread_pct = min(config.spread_cap, config.spread_base + config.spread_slope * log_moneyness)
    half = mid * spread_pct / 2.0
    bid = max(round(mid - half, 2), 0.01)
    ask = max(round(mid + half, 2), round(bid + 0.01, 2))
    return Decimal(str(bid)), Decimal(str(ask))


def _parse_strike(contract: Mapping[str, Any]) -> Decimal | None:
    raw = contract.get("strike_price", contract.get("strike"))
    try:
        value = Decimal(str(raw))
    except (TypeError, ValueError, ArithmeticError):
        return None
    return value if value > 0 else None


def _parse_contract(contract: Mapping[str, Any]) -> tuple[str, date, Decimal, OptionRight] | None:
    symbol = contract.get("symbol")
    raw_expiry = contract.get("expiration_date")
    raw_type = contract.get("type")
    strike = _parse_strike(contract)
    if not isinstance(symbol, str) or not isinstance(raw_expiry, str) or strike is None:
        return None
    try:
        expiration = date.fromisoformat(raw_expiry)
    except ValueError:
        return None
    if raw_type not in {"call", "put"}:
        return None
    return symbol, expiration, strike, OptionRight.CALL if raw_type == "call" else OptionRight.PUT


def _atm_iv(
    quotes: Iterable[OptionQuote], spot: float, as_of: datetime, *, target_dte: int = 30
) -> float | None:
    """Mean IV of call and put at the strike nearest spot, expiry nearest 30 DTE."""
    usable = [quote for quote in quotes if quote.iv is not None and float(quote.iv) > 0]
    if not usable:
        return None
    expiry = min(
        {quote.expiration for quote in usable},
        key=lambda item: abs((item - as_of.date()).days - target_dte),
    )
    chain = [quote for quote in usable if quote.expiration == expiry]
    if not chain:
        return None
    strike = min({quote.strike for quote in chain}, key=lambda item: abs(float(item) - spot))
    values = [float(quote.iv) for quote in chain if quote.strike == strike if quote.iv is not None]
    return sum(values) / len(values) if values else None


def _source_notes(config: ImportConfig) -> dict[str, str]:
    """Provenance of every derived/modelled field, repeated on each regime."""
    return {
        "vix_source": "atm_iv_proxy",
        "tail_risk_source": "operator",
        "open_interest_source": (
            "current_snapshot_not_point_in_time"
            if config.open_interest == "current"
            else "unavailable"
        ),
        "bid_ask_source": "modelled_from_close",
    }


def build_snapshots(
    client: AlpacaHistoryClient,
    config: ImportConfig,
    *,
    classifier: RegimeClassifier | None = None,
    progress: Callable[[str], None] | None = None,
    option_client: AlpacaHistoryClient | None = None,
) -> tuple[list[MarketSnapshot], dict[str, Any]]:
    """Download one symbol and assemble point-in-time `MarketSnapshot`s.

    Returns the snapshots and a manifest that records every modelling
    assumption, the coverage and the skipped days, so a reader can tell real
    measurements from derived or modelled values.
    """
    classifier = classifier or RegimeClassifier()
    report = progress or (lambda _message: None)

    report(f"{config.symbol}: Lade Tagesbars des Basiswerts ...")
    closes = client.stock_bars(
        config.symbol, config.start - timedelta(days=config.warmup_days), config.end
    )
    trading_days = sorted(day for day in closes if config.start <= day <= config.end)
    if not trading_days:
        raise AlpacaHistoryError(
            f"No trading days for {config.symbol} in {config.start}..{config.end}",
            reason="no_trading_days",
        )
    # ``closes`` also covers the warm-up window, so the rolling volatility on the
    # first emitted day is already based on 20 real returns.

    report(f"{config.symbol}: Lade Kontraktspezifikationen ...")
    contracts = client.option_contracts(
        config.symbol,
        expiration_gte=config.start,
        expiration_lte=config.end + timedelta(days=config.max_dte + 7),
    )
    spot_low = min(closes.values()) * (1.0 - config.strike_window)
    spot_high = max(closes.values()) * (1.0 + config.strike_window)
    parsed: dict[str, tuple[date, Decimal, OptionRight]] = {}
    for contract in contracts:
        entry = _parse_contract(contract)
        if entry is None:
            continue
        symbol, expiration, strike, right = entry
        if not spot_low <= float(strike) <= spot_high:
            continue
        parsed[symbol] = (expiration, strike, right)
    if not parsed:
        raise AlpacaHistoryError(
            f"No usable contracts for {config.symbol} in the strike window",
            reason="no_contracts_in_window",
        )
    if len(parsed) > config.max_contracts:
        raise AlpacaHistoryError(
            f"{len(parsed)} contracts exceed --max-contracts ({config.max_contracts}); "
            "narrow the strike window or shorten the period",
            reason="too_many_contracts",
        )

    report(f"{config.symbol}: Lade Tagesbars für {len(parsed)} Kontrakte ...")
    bars = client.option_bars(
        list(parsed),
        config.start,
        config.end,
        feed=config.feed,
        progress=lambda index, total: report(
            f"{config.symbol}: Bars {index}/{total} Kontraktblöcke"
        ),
    )

    open_interest: dict[str, int] = {}
    if config.open_interest == "current":
        report(f"{config.symbol}: Lade aktuelles Open Interest (Proxy) ...")
        try:
            open_interest = (option_client or client).open_interest(config.symbol)
        except AlpacaHistoryError:
            open_interest = {}

    # bars[symbol] -> {date: (close, volume)}
    by_symbol: dict[str, dict[date, tuple[float, int]]] = {}
    for symbol, rows in bars.items():
        if symbol not in parsed:
            continue
        series: dict[date, tuple[float, int]] = {}
        for bar in rows:
            day = _bar_date(bar.get("t"))
            close = bar.get("c")
            volume = bar.get("v", 0)
            if day is None or not isinstance(close, (int, float)) or close <= 0:
                continue
            series[day] = (float(close), int(volume) if isinstance(volume, int) else 0)
        if series:
            by_symbol[symbol] = series

    snapshots: list[MarketSnapshot] = []
    skipped: list[dict[str, Any]] = []
    for index, day in enumerate(trading_days):
        spot = closes[day]
        previous = closes[trading_days[index - 1]] if index > 0 else spot
        as_of = datetime.combine(day, _MARKET_CLOSE)
        quotes: list[OptionQuote] = []
        for symbol, (expiration, strike, right) in parsed.items():
            series = by_symbol.get(symbol)
            if not series:
                continue
            row = series.get(day)
            if row is None:
                continue
            dte = (expiration - day).days
            if dte <= 0 or dte > config.max_dte:
                continue
            close_price, volume = row
            if volume < config.min_volume:
                continue
            years = _years_left(expiration, as_of)
            vol = implied_volatility(
                close_price,
                spot=spot,
                strike=float(strike),
                years=years,
                rate=config.rate,
                right=right,
            )
            if vol is None:
                continue
            delta = black_scholes_delta(
                spot=spot,
                strike=float(strike),
                years=years,
                iv=vol,
                rate=config.rate,
                right=right,
            )
            bid, ask = _modeled_spread(
                close_price, log_moneyness=abs(math.log(float(strike) / spot)), config=config
            )
            quotes.append(
                OptionQuote(
                    option_symbol=symbol,
                    underlying_symbol=config.symbol.upper(),
                    expiration=expiration,
                    strike=strike,
                    right=right,
                    bid=bid,
                    ask=ask,
                    delta=Decimal(f"{delta:.6f}"),
                    iv=Decimal(f"{vol:.6f}"),
                    volume=volume,
                    open_interest=open_interest.get(symbol, 0),
                    underlying_price=Decimal(f"{spot:.4f}"),
                    as_of=as_of,
                    source=SOURCE,
                    metadata={"close": f"{close_price:.4f}"},
                )
            )
        if len(quotes) < config.min_quotes:
            skipped.append({"date": day.isoformat(), "reason": "too_few_quotes", "quotes": len(quotes)})
            continue
        quotes.sort(key=lambda quote: (quote.expiration, quote.strike, quote.right.value))

        atm = _atm_iv(quotes, spot, as_of)
        known = [value for day_key, value in sorted(closes.items()) if day_key <= day]
        hv = realized_volatility(known)
        ratio = (atm / hv) if (atm and hv and hv > 0) else None
        vix_proxy = atm * 100.0 if atm else None
        missing = [
            name
            for name, value in (("atm_iv", atm), ("realized_vol", hv), ("iv_hv_ratio", ratio))
            if value is None
        ]
        if vix_proxy is not None and ratio is not None:
            regime = classifier.classify(
                symbol=config.symbol.upper(),
                as_of=as_of,
                vix_level=Decimal(f"{vix_proxy:.2f}"),
                iv_20d_hv_ratio=Decimal(f"{ratio:.4f}"),
                tail_risk_score=config.tail_risk_score,
                red_day=spot < previous * (1.0 - config.red_day_pct),
                source=SOURCE,
            )
            regime.metadata.update(_source_notes(config))
            quality = DataQuality.INCOMPLETE if missing else DataQuality.COMPLETE
            regime.data_quality = quality
        else:
            regime = classifier.classify(
                symbol=config.symbol.upper(),
                as_of=as_of,
                vix_level=Decimal("0"),
                iv_20d_hv_ratio=Decimal("0"),
                tail_risk_score=config.tail_risk_score,
                red_day=False,
                source=SOURCE,
            )
            regime.vix_level = None
            regime.iv_20d_hv_ratio = None
            regime.data_quality = DataQuality.INCOMPLETE
            regime.metadata.update(_source_notes(config))
            regime.metadata.update(
                {"missing_fields": missing, "reason": "atm_iv or realized volatility unavailable"}
            )
            quality = DataQuality.INCOMPLETE

        snapshots.append(
            MarketSnapshot(
                symbol=config.symbol.upper(),
                as_of=as_of,
                regime=regime,
                quotes=quotes,
                earnings_events=[],
                source=SOURCE,
                data_quality=quality,
            )
        )

    manifest = {
        "symbol": config.symbol.upper(),
        "source": SOURCE,
        "start": config.start.isoformat(),
        "end": config.end.isoformat(),
        "feed": config.feed,
        "snapshots": len(snapshots),
        "trading_days_available": len(trading_days),
        "skipped_days": skipped[:50],
        "skipped_days_count": len(skipped),
        "contracts_considered": len(parsed),
        "contracts_with_bars": len(by_symbol),
        "quotes": sum(len(snapshot.quotes) for snapshot in snapshots),
        "complete_snapshots": sum(
            1 for snapshot in snapshots if snapshot.data_quality == DataQuality.COMPLETE
        ),
        "api_calls": client.calls,
        "assumptions": {
            "bid_ask": (
                "modelled: spread = min(cap, base + slope * |ln(K/S)|) around the bar close; "
                "no historical NBBO was downloaded"
            ),
            "implied_volatility": "inverted from the daily close via bisection",
            "delta": "Black-Scholes from the derived IV (no dividends)",
            "vix_level": "proxy: at-the-money IV x 100, not the VIX index",
            "tail_risk_score": f"operator setting ({config.tail_risk_score})",
            "open_interest": (
                "current snapshot from the trading API, not point in time"
                if config.open_interest == "current"
                else "not available: run the backtest with the no_open_interest risk profile"
            ),
            "earnings": "not imported (empty list)",
        },
        "generated_at": datetime.now(UTC).isoformat(),
    }
    return snapshots, manifest


def write_snapshots(snapshots: Sequence[MarketSnapshot], path: str | Path) -> Path:
    """Write ``{"snapshots": [...]}`` — the format the loaders already read."""
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(
        json.dumps({"snapshots": [s.model_dump(mode="json") for s in snapshots]}, indent=1),
        encoding="utf-8",
    )
    return target


def write_manifest(manifest: Mapping[str, Any], path: str | Path) -> Path:
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(manifest, indent=1, ensure_ascii=False), encoding="utf-8")
    return target


__all__ = [
    "ALLOWED_HOSTS",
    "AlpacaCredentials",
    "AlpacaHistoryClient",
    "AlpacaHistoryError",
    "CONTRACT_STATUSES",
    "FEEDS",
    "ImportConfig",
    "build_snapshots",
    "implied_volatility",
    "write_manifest",
    "write_snapshots",
]
