"""Alpaca Paper REST broker adapter with hard paper-only guards.

Only one real paper environment is implemented in alpha: Alpaca Paper Trading.
It is chosen over IBKR/ib_async because it is a pure standard-library HTTP
integration with deterministic request/response mapping and no TWS/Gateway
process requirement.  A live Alpaca endpoint or live key is rejected both at
construction time and before every HTTP request; ``paper_mode`` is always
``True``.  This adapter can never send a live order.

Alpaca paper credentials are read from the environment/secret manager only
(``ALPACA_PAPER_API_KEY`` with ``PK`` prefix, ``ALPACA_PAPER_API_SECRET``).
No credential is ever logged or placed in an error message.
"""
from __future__ import annotations

import json
import math
import re
import time
import urllib.parse
from collections.abc import Callable, Mapping
from datetime import datetime
from decimal import Decimal
from typing import Any

from app.execution_engine.broker import BrokerRepriceRequired, BrokerTimeout
from app.execution_engine.engine import IntentRegistry
from app.execution_engine.schemas import BrokerOrderResult
from app.schemas import (
    ExecutionStatus,
    Fill,
    OrderAction,
    OrderType,
    TimeInForce,
    TradeIntent,
)
from app.utils import sha256_text
from app.vendor_transport import (
    HttpError,
    HttpRetryableError,
    HttpTransport,
    UrllibHttpTransport,
    request_with_retry,
)

PAPER_HOST = "paper-api.alpaca.markets"
PAPER_BASE_URL = f"https://{PAPER_HOST}"
PAPER_KEY_PREFIX = "PK"
MAX_LEGS = 4

STATUS_MAP = {
    "new": ExecutionStatus.SUBMITTED,
    "accepted": ExecutionStatus.SUBMITTED,
    "pending_new": ExecutionStatus.SUBMITTED,
    "pending_replace": ExecutionStatus.SUBMITTED,
    # Still live (or not yet settled) at the broker: keep tracking, never re-submit.
    "pending_cancel": ExecutionStatus.SUBMITTED,
    "accepted_for_bidding": ExecutionStatus.SUBMITTED,
    "done_for_day": ExecutionStatus.SUBMITTED,
    "stopped": ExecutionStatus.SUBMITTED,
    "suspended": ExecutionStatus.SUBMITTED,
    "calculated": ExecutionStatus.SUBMITTED,
    "partially_filled": ExecutionStatus.PARTIALLY_FILLED,
    "filled": ExecutionStatus.FILLED,
    # The superseded order of a PATCH-replace is terminal for its old id.
    "replaced": ExecutionStatus.CANCELLED,
    "canceled": ExecutionStatus.CANCELLED,
    "cancelled": ExecutionStatus.CANCELLED,
    "rejected": ExecutionStatus.REJECTED,
    "expired": ExecutionStatus.EXPIRED,
}


class BrokerPaperGuardError(RuntimeError):
    """Raised when a non-paper host, key or credential is configured."""


OCC_OPTION_SYMBOL = re.compile(r"^[A-Z]{1,6}\d{6}[CP]\d{8}$")


class AlpacaOrderError(RuntimeError):
    """Broker rejected or could not serve the request.

    Never includes credentials or the vendor's free-text message.  ``error_code``
    is a short stable code (e.g. ``ALPACA_HTTP_403_40310000``) that the
    ExecutionEngine copies into the ExecutionReport so the cause is visible.
    """

    def __init__(
        self,
        message: str,
        *,
        status_code: int | None = None,
        vendor_code: int | None = None,
        code: str | None = None,
    ) -> None:
        self.status_code = status_code
        self.vendor_code = vendor_code
        if code is None and status_code is not None:
            code = f"ALPACA_HTTP_{status_code}" + (f"_{vendor_code}" if vendor_code else "")
        self.error_code = code or "ALPACA_ERROR"
        super().__init__(message)


class BrokerInstrumentError(ValueError):
    """Order refused locally before any HTTP call (invalid instrument or quantity)."""

    error_code = "INVALID_OPTION_SYMBOL"


def _validate_instrument(intent: TradeIntent) -> None:
    """Refuse non-OCC symbols and non-integral contract counts before sending anything.

    The built-in demo snapshots use synthetic symbols (e.g. ``ABC_20260821_P100``)
    that a real broker cannot accept; they must never reach an external account.
    """
    if not intent.legs:
        raise BrokerInstrumentError("Order has no legs")
    for leg in intent.legs:
        symbol = leg.option_symbol
        if not OCC_OPTION_SYMBOL.match(symbol):
            shown = symbol[:40]
            raise BrokerInstrumentError(
                f"Leg symbol {shown!r} is not an OCC option symbol (expected e.g. "
                "ABC260220P00100000). The built-in demo uses synthetic symbols; pass "
                "--data with real OCC symbols or use --feed massive."
            )
        if leg.quantity != leg.quantity.to_integral_value() or leg.quantity <= 0:
            raise BrokerInstrumentError("Option contract quantity must be a positive whole number")


def _decimal(value: Any, field: str) -> Decimal:
    if value is None or isinstance(value, bool):
        raise AlpacaOrderError(f"Alpaca paper response field '{field}' is missing")
    try:
        number = Decimal(str(value))
    except Exception as exc:
        raise AlpacaOrderError(f"Alpaca paper response field '{field}' is invalid") from exc
    if not number.is_finite():
        raise AlpacaOrderError(f"Alpaca paper response field '{field}' is not finite")
    return number


def _parse_timestamp(value: Any, field: str) -> datetime:
    if not isinstance(value, str) or not value:
        raise AlpacaOrderError(f"Alpaca paper response timestamp '{field}' is missing")
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError as exc:
        raise AlpacaOrderError(f"Alpaca paper response timestamp '{field}' is invalid") from exc
    if parsed.tzinfo is None:
        raise AlpacaOrderError(f"Alpaca paper response timestamp '{field}' has no timezone")
    return parsed


def _hint(status_code: int) -> str:
    """Actionable, secret-free hint for the most common paper-account failures."""
    if status_code in (401, 403):
        return (
            ". Check that the paper key/secret belong to the paper account (paper host only) "
            "and that options trading is enabled (Account > Configure)."
        )
    if status_code == 422:
        return ". Order rejected by validation: check OCC symbol, whole contracts, day/gtc, limit price."
    return ""


def _net_limit_price(intent: TradeIntent) -> str:
    """Net mleg limit per order unit, per share (Alpaca option prices are per share).

    Alpaca expects a positive limit for a net debit and a negative limit for a
    net credit.  Each leg contributes ``price * ratio_qty`` where ``ratio_qty``
    is the leg quantity divided by the GCD of all leg quantities (the order
    ``qty``).  The contract multiplier is NOT applied: option prices are quoted
    per share and the 100x multiplier is only used for cash-flow accounting.
    """
    divisor = _gcd([int(leg.quantity) for leg in intent.legs])
    net_credit = sum(
        (
            (leg.limit_price * (leg.quantity / divisor))
            if leg.action == OrderAction.SELL
            else -(leg.limit_price * (leg.quantity / divisor))
            for leg in intent.legs
        ),
        Decimal("0"),
    )
    return f"{-net_credit:f}"


def _order_limit_price(intent: TradeIntent) -> str:
    """Limit price for the whole order: simple legs use the leg price; mleg uses the net."""
    if len(intent.legs) == 1:
        return f"{intent.legs[0].limit_price:f}"
    return _net_limit_price(intent)


def _gcd(values: list[int]) -> int:
    result = 0
    for value in values:
        result = math.gcd(result, value)
    return result


class AlpacaPaperBrokerAdapter:
    """Paper-only ``BrokerAdapter`` backed by Alpaca's paper trading REST API."""

    paper_mode = True
    supports_reprice = True
    source = "alpaca_paper"

    def __init__(
        self,
        api_key: str,
        api_secret: str,
        *,
        base_url: str = PAPER_BASE_URL,
        transport: HttpTransport | None = None,
        timeout: float = 5.0,
        max_retries: int = 3,
        backoff_seconds: float = 0.25,
        sleep: Callable[[float], None] | None = None,
    ) -> None:
        self._assert_paper_endpoint(base_url)
        if not api_key or not api_key.startswith(PAPER_KEY_PREFIX):
            raise BrokerPaperGuardError(
                "Alpaca paper adapter requires a paper API key with 'PK' prefix; "
                "live keys and other prefixes are refused."
            )
        if not api_secret or not api_secret.strip():
            raise BrokerPaperGuardError("Alpaca paper API secret is required")
        self._api_key = api_key.strip()
        self._api_secret = api_secret.strip()
        self._base_url = base_url.rstrip("/")
        self._transport = transport or UrllibHttpTransport()
        self._timeout = timeout
        self._max_retries = max_retries
        self._backoff_seconds = backoff_seconds
        self._sleep = sleep or time.sleep
        self._orders: dict[str, BrokerOrderResult] = {}
        self._intents = IntentRegistry()
        self._client_ids: dict[str, str] = {}

    @staticmethod
    def _assert_paper_endpoint(base_url: str) -> None:
        parsed = urllib.parse.urlsplit(base_url)
        if parsed.scheme != "https" or parsed.hostname != PAPER_HOST:
            raise BrokerPaperGuardError(
                f"Live or non-paper Alpaca endpoint refused ({parsed.hostname or 'invalid'}); "
                f"only {PAPER_BASE_URL} is permitted."
            )

    @staticmethod
    def client_order_id(idempotency_key: str) -> str:
        """Stable <=128-char client ID; retries of the same intent never duplicate."""
        return "opt1-" + sha256_text(idempotency_key)[:32]

    def _request(
        self,
        method: str,
        path: str,
        *,
        params: Mapping[str, str] | None = None,
        body: Mapping[str, Any] | None = None,
        ambiguous_order_id: str | None = None,
        timeout: float | None = None,
    ) -> Any:
        url = self._base_url + path
        # Re-check before every call (defense in depth against mutated config).
        self._assert_paper_endpoint(url)
        headers = {
            "APCA-API-KEY-ID": self._api_key,
            "APCA-API-SECRET-KEY": self._api_secret,
            "Accept": "application/json",
        }
        text = None
        if body is not None:
            headers["Content-Type"] = "application/json"
            text = json.dumps(body, separators=(",", ":"))
        try:
            response = request_with_retry(
                self._transport,
                method,
                url,
                params=params,
                headers=headers,
                body=text,
                timeout=timeout if timeout is not None else self._timeout,
                max_retries=self._max_retries,
                backoff_seconds=self._backoff_seconds,
                sleep=self._sleep,
            )
        except HttpRetryableError as exc:
            raise BrokerTimeout(str(exc), order_id=ambiguous_order_id) from exc
        except HttpError as exc:
            # Only status and numeric vendor code are reported; never the body text.
            raise AlpacaOrderError(
                f"Alpaca paper API returned HTTP {exc.status_code}"
                + (f" (vendor code {exc.vendor_code})" if exc.vendor_code else "")
                + _hint(exc.status_code),
                status_code=exc.status_code,
                vendor_code=exc.vendor_code,
            ) from exc
        if response.status_code == 204 or not response.text:
            return {}
        payload = response.json()
        if not isinstance(payload, Mapping):
            raise AlpacaOrderError("Alpaca paper API returned an unexpected payload")
        return payload

    def _get_by_client_id(self, client_order_id: str) -> Mapping[str, Any] | None:
        try:
            payload = self._request(
                "GET",
                "/v2/orders:by_client_order_id",
                params={"client_order_id": client_order_id},
            )
        except AlpacaOrderError as exc:
            if exc.status_code == 404:
                return None
            raise
        return payload if payload.get("id") else None

    @staticmethod
    def _order_payload(intent: TradeIntent, client_order_id: str) -> dict[str, Any]:
        if intent.order_type != OrderType.LIMIT:
            raise ValueError("Alpaca paper adapter accepts limit orders only")
        tif = {
            TimeInForce.DAY: "day",
            TimeInForce.GTC: "gtc",
        }.get(intent.time_in_force)
        if tif is None:
            raise ValueError(f"Unsupported time in force for Alpaca paper: {intent.time_in_force}")
        closing = bool(
            intent.metadata.get("paper_profit_target_exit") or intent.metadata.get("gtc_profit_target")
        )

        def position_intent_for(action: OrderAction) -> str:
            side = action.value.lower()
            if closing:
                return "buy_to_close" if side == "buy" else "sell_to_close"
            return "buy_to_open" if side == "buy" else "sell_to_open"

        payload: dict[str, Any] = {
            "type": "limit",
            "time_in_force": tif,
            "client_order_id": client_order_id,
        }
        if len(intent.legs) == 1:
            leg = intent.legs[0]
            payload.update(
                {
                    "order_class": "simple",
                    "symbol": leg.option_symbol,
                    "qty": str(leg.quantity),
                    "side": leg.action.value.lower(),
                    "position_intent": position_intent_for(leg.action),
                    "limit_price": _order_limit_price(intent),
                }
            )
            return payload
        if len(intent.legs) > MAX_LEGS:
            raise ValueError(f"Alpaca paper supports at most {MAX_LEGS} option legs")
        quantities = {leg.quantity for leg in intent.legs}
        if len(quantities) != 1:
            raise ValueError("Alpaca paper multi-leg orders require equal leg quantities")
        divisor = _gcd([int(leg.quantity) for leg in intent.legs])
        legs = []
        for leg in intent.legs:
            side = leg.action.value.lower()
            position_intent = position_intent_for(leg.action)
            legs.append(
                {
                    "symbol": leg.option_symbol,
                    "ratio_qty": str(int(leg.quantity) // divisor),
                    "side": side,
                    "position_intent": position_intent,
                }
            )
        payload.update(
            {
                "order_class": "mleg",
                "qty": str(divisor),
                "limit_price": _net_limit_price(intent),
                "legs": legs,
            }
        )
        return payload

    def _map_order(self, payload: Mapping[str, Any], intent: TradeIntent) -> BrokerOrderResult:
        order_id = str(payload.get("id") or "")
        if not order_id:
            raise AlpacaOrderError("Alpaca paper order response has no id")
        raw_status = str(payload.get("status") or "").lower()
        status = STATUS_MAP.get(raw_status)
        if status is None:
            status = ExecutionStatus.ERROR
        error = None if status != ExecutionStatus.ERROR else f"UNKNOWN_BROKER_STATUS:{raw_status}"
        if status == ExecutionStatus.REJECTED:
            error = "ALPACA_ORDER_REJECTED"

        fills: list[Fill] = []
        if status in {ExecutionStatus.FILLED, ExecutionStatus.PARTIALLY_FILLED}:
            timestamp = _parse_timestamp(
                payload.get("filled_at") or payload.get("updated_at") or payload.get("submitted_at"),
                "fill timestamp",
            )
            raw_legs = payload.get("legs")
            leg_payloads = (
                [item for item in raw_legs if isinstance(item, Mapping)]
                if isinstance(raw_legs, list)
                else []
            )
            if leg_payloads:
                for leg_payload in leg_payloads:
                    filled_qty = _decimal(leg_payload.get("filled_qty"), "leg.filled_qty")
                    if filled_qty <= 0:
                        continue
                    symbol = str(leg_payload.get("symbol") or "")
                    matching = [leg for leg in intent.legs if leg.option_symbol == symbol]
                    if len(matching) != 1:
                        raise AlpacaOrderError(f"Unmapped Alpaca paper leg fill: {symbol!r}")
                    leg = matching[0]
                    price = _decimal(
                        leg_payload.get("filled_avg_price") or payload.get("filled_avg_price"),
                        "leg.filled_avg_price",
                    )
                    fills.append(
                        Fill(
                            fill_id=f"{order_id}-{symbol}",
                            option_symbol=symbol,
                            action=leg.action,
                            quantity=filled_qty,
                            price=price,
                            timestamp=timestamp,
                            broker_order_id=order_id,
                            expected_price=leg.limit_price,
                        )
                    )
            else:
                filled_qty = _decimal(payload.get("filled_qty"), "filled_qty")
                if filled_qty > 0:
                    if len(intent.legs) != 1:
                        raise AlpacaOrderError("Multi-leg fill response is missing leg details")
                    leg = intent.legs[0]
                    price = _decimal(payload.get("filled_avg_price"), "filled_avg_price")
                    fills.append(
                        Fill(
                            fill_id=f"{order_id}-{leg.option_symbol}",
                            option_symbol=leg.option_symbol,
                            action=leg.action,
                            quantity=filled_qty,
                            price=price,
                            timestamp=timestamp,
                            broker_order_id=order_id,
                            expected_price=leg.limit_price,
                        )
                    )
        result = BrokerOrderResult(order_id=order_id, status=status, fills=fills, error=error)
        self._orders[order_id] = result
        self._intents.remember(order_id, intent)
        client_id = payload.get("client_order_id")
        if isinstance(client_id, str) and client_id:
            self._client_ids[client_id] = order_id
        return result.model_copy(deep=True)

    def check_account(self) -> dict[str, Any]:
        """Read-only preflight: authentication, account blocks and options permission.

        Raises ``AlpacaOrderError`` when the account cannot trade, so a session can
        fail before any order is built.  An absent options field is reported as
        ``None`` (unknown), not as a failure.
        """
        payload = self._request("GET", "/v2/account")
        summary = {
            "status": payload.get("status"),
            "trading_blocked": bool(payload.get("trading_blocked")),
            "account_blocked": bool(payload.get("account_blocked")),
            "options_approved_level": payload.get("options_approved_level"),
            "options_trading_level": payload.get("options_trading_level"),
        }
        if summary["trading_blocked"] or summary["account_blocked"]:
            raise AlpacaOrderError(
                "Alpaca paper account is blocked (trading_blocked/account_blocked).",
                code="ALPACA_ACCOUNT_BLOCKED",
            )
        level = summary["options_trading_level"]
        if level is not None and str(level) == "0":
            raise AlpacaOrderError(
                "Options trading is disabled on the Alpaca paper account. Enable it under "
                "Account > Configure in the Alpaca paper dashboard.",
                code="ALPACA_OPTIONS_DISABLED",
            )
        return summary

    def submit_order(
        self, intent: TradeIntent, idempotency_key: str, timeout_seconds: float | None = None
    ) -> BrokerOrderResult:
        _validate_instrument(intent)
        client_order_id = self.client_order_id(idempotency_key)
        existing = self._get_by_client_id(client_order_id)
        if existing is not None:
            return self._map_order(existing, intent)
        payload = self._order_payload(intent, client_order_id)
        try:
            order = self._request(
                "POST",
                "/v2/orders",
                body=payload,
                ambiguous_order_id=client_order_id,
                timeout=timeout_seconds if timeout_seconds is not None else self._timeout,
            )
        except AlpacaOrderError as exc:
            # Concurrent retry race: the order was created after our GET.
            if "HTTP 400" in str(exc) or "HTTP 422" in str(exc):
                existing = self._get_by_client_id(client_order_id)
                if existing is not None:
                    return self._map_order(existing, intent)
            raise
        return self._map_order(order, intent)

    def _resolve_order(self, order_id: str, intent: TradeIntent | None = None) -> Mapping[str, Any]:
        try:
            return self._request("GET", f"/v2/orders/{urllib.parse.quote(order_id, safe='')}")
        except AlpacaOrderError as exc:
            if exc.status_code != 404:
                raise
        # BrokerTimeout passes the stable client_order_id, not a broker UUID.
        by_client = self._get_by_client_id(order_id)
        if by_client is not None:
            return by_client
        raise KeyError(order_id)

    def register_intent(self, order_id: str, intent: TradeIntent) -> None:
        """Re-attach a persisted intent so a new process can map the order's fills."""
        self._intents.remember(order_id, intent)

    def get_order(self, order_id: str) -> BrokerOrderResult:
        payload = self._resolve_order(order_id)
        broker_id = str(payload["id"])
        intent = self._intents.get(broker_id)
        # "replaced" is not cancelled: follow the chain to the order that is live now.
        for _ in range(20):
            successor = payload.get("replaced_by")
            if str(payload.get("status") or "").lower() != "replaced" or not successor:
                break
            payload = self._resolve_order(str(successor))
            broker_id = str(payload["id"])
        if intent is not None:
            self._intents.remember(broker_id, intent)
        else:
            intent = self._intents.get(broker_id)
        if intent is None:
            # Reconciliation in a fresh process has no original intent to map fills
            # against.  Report the status honestly instead of inventing fill prices.
            status = STATUS_MAP.get(str(payload.get("status") or "").lower(), ExecutionStatus.ERROR)
            error = "UNKNOWN_BROKER_STATUS" if status == ExecutionStatus.ERROR else None
            if status in {ExecutionStatus.FILLED, ExecutionStatus.PARTIALLY_FILLED}:
                error = "FILL_MAPPING_REQUIRES_INTENT"
            result = BrokerOrderResult(order_id=broker_id, status=status, error=error)
            self._orders[broker_id] = result
            return result.model_copy(deep=True)
        return self._map_order(payload, intent)

    def cancel_order(self, order_id: str) -> BrokerOrderResult:
        payload = self._resolve_order(order_id)
        broker_id = str(payload["id"])
        status = STATUS_MAP.get(str(payload.get("status") or "").lower())
        if status in {
            ExecutionStatus.FILLED,
            ExecutionStatus.CANCELLED,
            ExecutionStatus.REJECTED,
            ExecutionStatus.EXPIRED,
        }:
            return self._cached_or_status(broker_id, status)
        self._request("DELETE", f"/v2/orders/{urllib.parse.quote(broker_id, safe='')}")
        result = BrokerOrderResult(order_id=broker_id, status=ExecutionStatus.CANCELLED)
        self._orders[broker_id] = result
        return result.model_copy(deep=True)

    def reprice_order(self, order_id: str, intent: TradeIntent) -> BrokerOrderResult:
        """Replace a working limit order with a new limit price (never a market order)."""
        if intent.order_type != OrderType.LIMIT:
            raise ValueError("Alpaca paper repricing accepts limit orders only")
        _validate_instrument(intent)
        payload = self._resolve_order(order_id)
        broker_id = str(payload["id"])
        current = STATUS_MAP.get(str(payload.get("status") or "").lower())
        if current not in {ExecutionStatus.SUBMITTED, ExecutionStatus.PARTIALLY_FILLED}:
            raise BrokerRepriceRequired(
                f"Alpaca paper order {broker_id} is not working ({current})", broker_id
            )
        replace_body: dict[str, Any] = {"limit_price": _order_limit_price(intent)}
        try:
            replaced = self._request(
                "PATCH",
                f"/v2/orders/{urllib.parse.quote(broker_id, safe='')}",
                body=replace_body,
                ambiguous_order_id=broker_id,
            )
        except AlpacaOrderError as exc:
            # AlpacaOrderError messages already carry only the HTTP status (no secrets).
            raise BrokerRepriceRequired(f"Alpaca paper reprice refused: {exc}", broker_id) from exc
        # Alpaca's replace returns the replacement order (new id). Callers must
        # continue reconciling on the returned order_id; the old id reports 'replaced'.
        result = self._map_order(replaced, intent)
        self._orders[result.order_id] = result
        return result.model_copy(deep=True)

    def _cached_or_status(self, order_id: str, status: ExecutionStatus) -> BrokerOrderResult:
        cached = self._orders.get(order_id)
        if cached is not None:
            return cached.model_copy(deep=True)
        return BrokerOrderResult(order_id=order_id, status=status)
