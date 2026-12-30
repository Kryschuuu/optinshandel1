"""Alpaca Paper adapter: hard paper guards, idempotency, timeout and reprice.

All HTTP traffic goes through an in-memory fake transport. No test touches the
network, and no test uses a real key.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any
from urllib.parse import unquote, urlsplit

import pytest

from app.execution_engine import (
    AlpacaPaperBrokerAdapter,
    BrokerPaperGuardError,
    BrokerRepriceRequired,
    BrokerTimeout,
    create_broker_adapter,
)
from app.execution_engine.factory import BrokerNotConfigured
from app.schemas import (
    ExecutionStatus,
    OptionRight,
    OrderAction,
    OrderLeg,
    OrderType,
    TimeInForce,
    TradeIntent,
)
from app.vendor_transport import HttpResponse, HttpRetryableError

FIXTURES = Path(__file__).parent / "fixtures"
NOW = datetime(2026, 1, 15, 12, 0, tzinfo=UTC)
PAPER_KEY = "PKTESTKEYFORUNITTESTSONLY"
PAPER_SECRET = "test-secret-not-real"


def _fixture(name: str) -> dict[str, Any]:
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))


@dataclass
class FakeAlpaca:
    """Scripted paper API. ``handler(method, path, params, body)`` returns a response or raises."""

    handler: Any
    calls: list[dict[str, Any]] = field(default_factory=list)

    def request(self, method, url, *, params=None, headers=None, body=None, timeout=5.0):
        parts = urlsplit(url)
        assert parts.scheme == "https"
        assert parts.hostname == "paper-api.alpaca.markets", "fake must only see paper host"
        path = unquote(parts.path)
        payload = json.loads(body) if body else None
        self.calls.append(
            {"method": method, "path": path, "params": dict(params or {}), "body": payload,
             "timeout": timeout, "headers": dict(headers or {})}
        )
        return self.handler(method, path, dict(params or {}), payload)

    def count(self, method: str, path: str | None = None) -> int:
        return sum(
            1 for call in self.calls
            if call["method"] == method and (path is None or call["path"] == path)
        )


def _adapter(fake: FakeAlpaca, **kwargs) -> AlpacaPaperBrokerAdapter:
    return AlpacaPaperBrokerAdapter(
        PAPER_KEY,
        PAPER_SECRET,
        transport=fake,
        sleep=lambda _: None,
        max_retries=kwargs.pop("max_retries", 2),
        **kwargs,
    )


def _sell_put_intent(key: str = "intent-alpaca-1", limit: str = "1.80") -> TradeIntent:
    leg = OrderLeg(
        option_symbol="ABC260220P00100000",
        underlying_symbol="ABC",
        expiration=date(2026, 2, 20),
        strike=Decimal("100"),
        right=OptionRight.PUT,
        action=OrderAction.SELL,
        quantity=Decimal("1"),
        limit_price=Decimal(limit),
    )
    return TradeIntent(
        intent_id="intent-alpaca-1",
        strategy="test",
        account_id="paper",
        legs=[leg],
        order_type=OrderType.LIMIT,
        time_in_force=TimeInForce.GTC,
        max_loss=Decimal("1000"),
        capital_at_risk=Decimal("1000"),
        expected_premium=Decimal("180"),
        created_at=NOW,
        expires_at=NOW + timedelta(days=1),
        idempotency_key=key,
    )


def _mleg_intent() -> TradeIntent:
    common = dict(
        underlying_symbol="ABC",
        expiration=date(2026, 2, 20),
        right=OptionRight.PUT,
        quantity=Decimal("1"),
    )
    legs = [
        OrderLeg(option_symbol="ABC260220P00095000", strike=Decimal("95"), action=OrderAction.BUY,
                 limit_price=Decimal("1.12"), **common),
        OrderLeg(option_symbol="ABC260220P00110000", strike=Decimal("110"), action=OrderAction.SELL,
                 limit_price=Decimal("5.45"), **common),
    ]
    return TradeIntent(
        intent_id="intent-mleg-1",
        strategy="test",
        account_id="paper",
        legs=legs,
        order_type=OrderType.LIMIT,
        time_in_force=TimeInForce.DAY,
        max_loss=Decimal("1000"),
        capital_at_risk=Decimal("1000"),
        expected_premium=Decimal("433"),
        created_at=NOW,
        expires_at=NOW + timedelta(days=1),
        idempotency_key="intent-mleg-key",
    )


# ----------------------------------------------------------------- guards


def test_live_endpoint_is_refused_at_construction():
    with pytest.raises(BrokerPaperGuardError, match="Live or non-paper"):
        AlpacaPaperBrokerAdapter(PAPER_KEY, PAPER_SECRET, base_url="https://api.alpaca.markets")


def test_plain_http_and_lookalike_hosts_are_refused():
    for url in (
        "http://paper-api.alpaca.markets",
        "https://paper-api.alpaca.markets.evil.example",
        "https://evil.example/paper-api.alpaca.markets",
    ):
        with pytest.raises(BrokerPaperGuardError):
            AlpacaPaperBrokerAdapter(PAPER_KEY, PAPER_SECRET, base_url=url)


def test_live_account_key_is_refused_without_network_call():
    fake = FakeAlpaca(lambda *a: HttpResponse(200, "{}"))
    with pytest.raises(BrokerPaperGuardError, match="'PK' prefix"):
        AlpacaPaperBrokerAdapter("AKLIVEKEYXXXXXXXX", PAPER_SECRET, transport=fake)
    assert fake.calls == []


def test_mutated_base_url_is_rechecked_before_every_request():
    fake = FakeAlpaca(lambda *a: HttpResponse(200, "{}"))
    adapter = _adapter(fake)
    adapter._base_url = "https://api.alpaca.markets"  # simulated config tampering
    with pytest.raises(BrokerPaperGuardError):
        adapter.submit_order(_sell_put_intent(), "intent-alpaca-1-key")
    assert fake.calls == [], "no HTTP request may leave for a live endpoint"


def test_paper_mode_flag_is_always_true():
    assert AlpacaPaperBrokerAdapter.paper_mode is True
    assert AlpacaPaperBrokerAdapter.supports_reprice is True


def test_factory_requires_paper_keys_and_selects_paper_adapter(monkeypatch):
    monkeypatch.delenv("ALPACA_PAPER_API_KEY", raising=False)
    monkeypatch.delenv("OPTINSHANDEL_ALPACA_PAPER_API_KEY", raising=False)
    from app.config import Settings

    with pytest.raises(BrokerNotConfigured, match="ALPACA_PAPER_API_KEY"):
        create_broker_adapter("alpaca", Settings(_env_file=None))

    configured = Settings(
        _env_file=None,
        alpaca_paper_api_key=PAPER_KEY,
        alpaca_paper_api_secret=PAPER_SECRET,
    )
    assert "test-secret-not-real" not in repr(configured)
    adapter = create_broker_adapter("alpaca", configured)
    assert isinstance(adapter, AlpacaPaperBrokerAdapter)
    assert adapter.paper_mode is True


def test_factory_default_is_sandbox_and_unknown_names_fail_closed():
    from app.config import Settings
    from app.execution_engine import SandboxBrokerAdapter

    assert isinstance(create_broker_adapter(None, Settings(_env_file=None)), SandboxBrokerAdapter)
    assert isinstance(create_broker_adapter("mock", Settings(_env_file=None)), SandboxBrokerAdapter)
    with pytest.raises(BrokerNotConfigured, match="not implemented"):
        create_broker_adapter("ibkr", Settings(_env_file=None))


# ----------------------------------------------------- submit / idempotency


def test_submit_simple_limit_uses_stable_client_order_id_and_maps_status():
    created = _fixture("alpaca_order_new.json")

    def handler(method, path, params, body):
        if method == "GET" and path == "/v2/orders:by_client_order_id":
            return HttpResponse(404, "")
        if method == "POST" and path == "/v2/orders":
            return HttpResponse(200, json.dumps(created))
        raise AssertionError(f"unexpected {method} {path}")

    fake = FakeAlpaca(handler)
    adapter = _adapter(fake)
    result = adapter.submit_order(_sell_put_intent(), "intent-alpaca-1-key")

    post = next(call for call in fake.calls if call["method"] == "POST")
    expected_id = AlpacaPaperBrokerAdapter.client_order_id("intent-alpaca-1-key")
    assert post["body"]["client_order_id"] == expected_id
    assert expected_id.startswith("opt1-") and len(expected_id) <= 128
    assert post["body"]["symbol"] == "ABC260220P00100000"
    assert post["body"]["side"] == "sell"
    assert post["body"]["limit_price"] == "1.80"  # per share, never x100
    assert post["body"]["time_in_force"] == "gtc"
    assert result.order_id == "order-alpaca-001"
    assert result.status == ExecutionStatus.SUBMITTED


def test_resubmitting_same_idempotency_key_never_creates_a_second_order():
    created = _fixture("alpaca_order_new.json")
    state = {"posted": False}

    def handler(method, path, params, body):
        if method == "GET" and path == "/v2/orders:by_client_order_id":
            return HttpResponse(200, json.dumps(created)) if state["posted"] else HttpResponse(404, "")
        if method == "POST":
            state["posted"] = True
            return HttpResponse(200, json.dumps(created))
        raise AssertionError(f"unexpected {method} {path}")

    fake = FakeAlpaca(handler)
    adapter = _adapter(fake)
    first = adapter.submit_order(_sell_put_intent(), "intent-alpaca-1-key")
    second = adapter.submit_order(_sell_put_intent(), "intent-alpaca-1-key")
    assert fake.count("POST", "/v2/orders") == 1
    assert first.order_id == second.order_id


def test_timeout_on_submit_is_reported_with_stable_client_id_for_cancel():
    def handler(method, path, params, body):
        if method == "GET":
            return HttpResponse(404, "")
        raise HttpRetryableError("simulated network timeout")

    fake = FakeAlpaca(handler)
    adapter = _adapter(fake, max_retries=2)
    with pytest.raises(BrokerTimeout) as excinfo:
        adapter.submit_order(_sell_put_intent(), "intent-alpaca-1-key")
    assert excinfo.value.order_id == AlpacaPaperBrokerAdapter.client_order_id("intent-alpaca-1-key")
    assert fake.count("POST", "/v2/orders") == 2  # bounded retries, no unbounded duplicates


def test_multi_leg_mleg_payload_uses_net_per_share_limit_and_ratio_quantities():
    created = _fixture("alpaca_order_mleg_filled.json")

    def handler(method, path, params, body):
        if method == "GET":
            return HttpResponse(404, "")
        if method == "POST":
            return HttpResponse(200, json.dumps(created))
        raise AssertionError(f"unexpected {method} {path}")

    fake = FakeAlpaca(handler)
    adapter = _adapter(fake)
    adapter.submit_order(_mleg_intent(), "intent-mleg-key")
    body = next(call for call in fake.calls if call["method"] == "POST")["body"]

    assert body["order_class"] == "mleg"
    assert body["qty"] == "1"
    # Net credit per share = 5.45 - 1.12 = 4.33 -> Alpaca credit is negative.
    assert body["limit_price"] == "-4.33"
    assert [leg["ratio_qty"] for leg in body["legs"]] == ["1", "1"]
    assert [leg["side"] for leg in body["legs"]] == ["buy", "sell"]
    assert all(leg["position_intent"].endswith("_to_open") for leg in body["legs"])


# ------------------------------------------------------ reconcile / reprice


def test_get_order_reconciles_filled_simple_order_from_fixture():
    filled = _fixture("alpaca_order_filled.json")

    def handler(method, path, params, body):
        if method == "GET" and path == "/v2/orders/order-alpaca-001":
            return HttpResponse(200, json.dumps(filled))
        if method == "GET":
            return HttpResponse(404, "")
        if method == "POST":
            return HttpResponse(200, json.dumps(_fixture("alpaca_order_new.json")))
        raise AssertionError(f"unexpected {method} {path}")

    fake = FakeAlpaca(handler)
    adapter = _adapter(fake)
    adapter.submit_order(_sell_put_intent(), "intent-alpaca-1-key")
    reconciled = adapter.get_order("order-alpaca-001")
    assert reconciled.status == ExecutionStatus.FILLED
    assert reconciled.fills
    assert reconciled.fills[0].price == Decimal("1.7982")
    assert reconciled.fills[0].quantity == Decimal("1")


def test_reprice_refused_by_broker_raises_reprice_required_not_attribute_error():
    working = _fixture("alpaca_order_new.json")

    def handler(method, path, params, body):
        if method == "GET" and path == "/v2/orders/order-alpaca-001":
            return HttpResponse(200, json.dumps(working))
        if method == "GET":
            return HttpResponse(404, "")
        if method == "PATCH":
            return HttpResponse(422, "")
        if method == "POST":
            return HttpResponse(200, json.dumps(working))
        raise AssertionError(f"unexpected {method} {path}")

    fake = FakeAlpaca(handler)
    adapter = _adapter(fake)
    adapter.submit_order(_sell_put_intent(), "intent-alpaca-1-key")
    with pytest.raises(BrokerRepriceRequired, match="HTTP 422"):
        adapter.reprice_order("order-alpaca-001", _sell_put_intent(limit="1.70"))


def test_reprice_accepted_replaces_limit_price_per_share():
    working = _fixture("alpaca_order_new.json")
    # Alpaca's PATCH-replace returns the replacement order with a NEW id.
    replaced = {**working, "id": "order-alpaca-003", "limit_price": "1.70", "status": "new"}

    def handler(method, path, params, body):
        if method == "GET" and path == "/v2/orders/order-alpaca-001":
            return HttpResponse(200, json.dumps(working))
        if method == "GET":
            return HttpResponse(404, "")
        if method == "PATCH":
            return HttpResponse(200, json.dumps(replaced))
        if method == "POST":
            return HttpResponse(200, json.dumps(working))
        raise AssertionError(f"unexpected {method} {path}")

    fake = FakeAlpaca(handler)
    adapter = _adapter(fake)
    adapter.submit_order(_sell_put_intent(), "intent-alpaca-1-key")
    result = adapter.reprice_order("order-alpaca-001", _sell_put_intent(limit="1.70"))
    patch = next(call for call in fake.calls if call["method"] == "PATCH")
    assert patch["body"] == {"limit_price": "1.70"}
    assert result.order_id == "order-alpaca-003"
    assert result.status == ExecutionStatus.SUBMITTED


def test_cancel_filled_order_is_idempotent_no_delete_sent():
    filled = _fixture("alpaca_order_filled.json")

    def handler(method, path, params, body):
        if method == "GET" and path == "/v2/orders/order-alpaca-001":
            return HttpResponse(200, json.dumps(filled))
        if method == "GET":
            return HttpResponse(404, "")
        raise AssertionError(f"unexpected {method} {path}")

    fake = FakeAlpaca(handler)
    adapter = _adapter(fake)
    adapter._orders["order-alpaca-001"] = adapter._map_order(filled, _sell_put_intent())
    adapter.cancel_order("order-alpaca-001")
    assert fake.count("DELETE") == 0


def test_single_leg_order_sets_position_intent_for_open_and_close():
    created = _fixture("alpaca_order_new.json")

    def handler(method, path, params, body):
        if method == "GET":
            return HttpResponse(404, "")
        return HttpResponse(200, json.dumps(created))

    fake = FakeAlpaca(handler)
    adapter = _adapter(fake)
    adapter.submit_order(_sell_put_intent(), "intent-alpaca-open")
    opening = next(call for call in fake.calls if call["method"] == "POST")["body"]
    assert opening["order_class"] == "simple"
    assert opening["position_intent"] == "sell_to_open"

    exit_intent = _sell_put_intent("intent-alpaca-close").model_copy(
        update={
            "intent_id": "exit-alpaca-1",
            "legs": [_sell_put_intent().legs[0].model_copy(update={"action": OrderAction.BUY,
                                                                  "limit_price": Decimal("0.44")})],
            "metadata": {"paper_profit_target_exit": True},
        }
    )
    adapter.submit_order(exit_intent, "intent-alpaca-close")
    closing = [call for call in fake.calls if call["method"] == "POST"][-1]["body"]
    assert closing["order_class"] == "simple"
    assert closing["position_intent"] == "buy_to_close"
    assert closing["side"] == "buy"


def test_submit_order_uses_configured_timeout_for_order_creation():
    created = _fixture("alpaca_order_new.json")

    def handler(method, path, params, body):
        if method == "GET":
            return HttpResponse(404, "")
        return HttpResponse(200, json.dumps(created))

    fake = FakeAlpaca(handler)
    adapter = _adapter(fake, timeout=12.0)
    adapter.submit_order(_sell_put_intent(), "intent-alpaca-timeout")
    post = next(call for call in fake.calls if call["method"] == "POST")
    assert post["timeout"] == 12.0
    assert adapter.submit_order(_sell_put_intent(), "intent-alpaca-explicit", timeout_seconds=3.0)
    assert [call for call in fake.calls if call["method"] == "POST"][-1]["timeout"] == 3.0


def test_404_detection_uses_status_code_not_message_string():
    """Fix: 404 handling matched the message text ('HTTP 404') instead of the
    structured status_code; a status change in wording would break lookups."""
    from app.execution_engine.alpaca_paper import AlpacaOrderError

    def handler(method, path, params, body):
        if method == "GET" and path == "/v2/orders:by_client_order_id":
            # A 500 whose message embeds 'HTTP 404' must NOT be treated as not-found.
            return HttpResponse(500, "")
        raise AssertionError(f"unexpected {method} {path}")

    fake = FakeAlpaca(handler)
    adapter = _adapter(fake)
    assert AlpacaOrderError("msg", status_code=404).status_code == 404
    assert AlpacaOrderError("HTTP 404 text", status_code=500).status_code == 500
    with pytest.raises(AlpacaOrderError) as excinfo:
        adapter._get_by_client_id("opt1-unknown")
    assert excinfo.value.status_code == 500

    # A real 404 on the order GET falls back to the client-order-id lookup.
    created = _fixture("alpaca_order_new.json")
    created["client_order_id"] = AlpacaPaperBrokerAdapter.client_order_id("intent-404-key")

    def handler2(method, path, params, body):
        if method == "GET" and path == "/v2/orders/order-404":
            return HttpResponse(404, "")
        if method == "GET" and path == "/v2/orders:by_client_order_id":
            return HttpResponse(200, json.dumps(created))
        raise AssertionError(f"unexpected {method} {path}")

    adapter2 = _adapter(FakeAlpaca(handler2))
    resolved = adapter2._resolve_order("order-404")
    assert resolved["id"] == created["id"]
    with pytest.raises(KeyError):
        adapter2b = _adapter(
            FakeAlpaca(
                lambda m, p, q, b: HttpResponse(404, "")
                if m == "GET"
                else (_ for _ in ()).throw(AssertionError("unexpected"))
            )
        )
        adapter2b._resolve_order("order-really-missing")
