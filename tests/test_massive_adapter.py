from __future__ import annotations

import json
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlsplit

import pytest

from app.config import Settings
from app.data_layer import (
    AdapterNotConfigured,
    MassiveDataError,
    MassiveMarketDataAdapter,
    create_market_data_adapter,
)
from app.schemas import DataQuality, OptionRight, RegimeState
from app.vendor_transport import HttpResponse, HttpRetryableError

FIXTURES = Path(__file__).parent / "fixtures"
AS_OF = datetime(2026, 1, 15, 12, 0, tzinfo=UTC)


def _fixture(name: str) -> str:
    return (FIXTURES / name).read_text(encoding="utf-8")


class RecordedMassiveTransport:
    """Fixture-backed transport; zero network access."""

    def __init__(self, *, fail_429_once: bool = False, bad_next_url: bool = False) -> None:
        self.calls: list[dict[str, Any]] = []
        self.fail_429_once = fail_429_once
        self.bad_next_url = bad_next_url
        self._429_done = False

    def request(
        self,
        method: str,
        url: str,
        *,
        params: dict[str, str] | None = None,
        headers: dict[str, str] | None = None,
        body: str | None = None,
        timeout: float = 5.0,
    ) -> HttpResponse:
        assert method == "GET"
        assert timeout > 0
        parsed = urlsplit(url)
        query = parse_qs(parsed.query)
        assert (params or {}).get("apiKey") == "test-massive-key"
        self.calls.append({"url": url, "params": params or {}, "path": parsed.path})
        if self.fail_429_once and not self._429_done:
            self._429_done = True
            return HttpResponse(429, "")
        if parsed.path.endswith("/tickers/ABC"):
            return HttpResponse(200, _fixture("massive_stock_snapshot.json"))
        if parsed.path == "/v3/snapshot/indices":
            return HttpResponse(200, _fixture("massive_indices_vix.json"))
        if parsed.path.endswith("/options/ABC"):
            if (params or {}).get("cursor") == "page2" or query.get("cursor") == ["page2"]:
                if self.bad_next_url:
                    return HttpResponse(
                        200,
                        json.dumps(
                            {
                                "status": "OK",
                                "next_url": "https://evil.example/v3/snapshot/options/ABC",
                                "results": [],
                            }
                        ),
                    )
                return HttpResponse(200, _fixture("massive_chain_page2.json"))
            return HttpResponse(200, _fixture("massive_chain_page1.json"))
        return HttpResponse(404, "")


def _adapter(transport: RecordedMassiveTransport, **kwargs) -> MassiveMarketDataAdapter:
    return MassiveMarketDataAdapter(
        "test-massive-key", transport=transport, sleep=lambda _: None, **kwargs
    )


def test_massive_fixture_mapping_pagination_and_point_in_time():
    transport = RecordedMassiveTransport()
    adapter = _adapter(transport)
    snapshot = adapter.get_snapshot("ABC", AS_OF)

    assert snapshot is not None
    assert snapshot.symbol == "ABC"
    assert snapshot.source == "massive"
    assert snapshot.as_of <= AS_OF
    assert snapshot.data_quality == DataQuality.INCOMPLETE  # skipped quotes in page 2
    assert snapshot.regime.as_of <= AS_OF
    assert adapter.last_diagnostics["underlying_price"] == "100"
    # Page 2 quotes are stamped 12:00:05 (after as_of) and are skipped, never delivered.
    assert adapter.last_diagnostics["skipped_quote_reasons"] == {"quote_missing_or_after_as_of": 2}

    by_symbol = {quote.option_symbol: quote for quote in snapshot.quotes}
    assert set(by_symbol) == {
        "ABC260220P00095000",
        "ABC260220P00100000",
        "ABC260220P00105000",
    }
    quote = by_symbol["ABC260220P00100000"]
    assert quote.underlying_symbol == "ABC"
    assert quote.expiration.isoformat() == "2026-02-20"
    assert quote.strike == Decimal("100")
    assert quote.right == OptionRight.PUT
    assert quote.bid == Decimal("1.80")
    assert quote.ask == Decimal("1.98")
    assert quote.delta == Decimal("-0.35")
    assert quote.iv == Decimal("0.30")
    assert quote.volume == 100
    assert quote.open_interest == 200
    assert quote.underlying_price == Decimal("100")
    assert quote.as_of <= AS_OF
    assert quote.source == "massive"

    # Point-in-time regime: VIX is present, IV/HV and tail risk are honestly None.
    assert snapshot.regime.vix_level == Decimal("18.5")
    assert snapshot.regime.regime == RegimeState.NEUTRAL
    assert snapshot.regime.iv_20d_hv_ratio is None
    assert snapshot.regime.tail_risk_score is None
    assert snapshot.regime.data_quality == DataQuality.INCOMPLETE
    assert snapshot.earnings_events == []
    assert adapter.last_diagnostics["earnings_calendar"] == "NOT_PROVIDED_BY_MASSIVE"

    chain_calls = [call for call in transport.calls if "/options/ABC" in call["path"]]
    assert len(chain_calls) == 2  # pagination followed next_url
    assert all(quote.as_of <= AS_OF for quote in snapshot.quotes)


def test_massive_returns_none_when_no_data_at_or_before_as_of():
    adapter = _adapter(RecordedMassiveTransport())
    assert adapter.get_snapshot("ABC", datetime(2026, 1, 15, 11, 59, tzinfo=UTC)) is None


def test_massive_retries_rate_limits_with_backoff():
    sleeps: list[float] = []
    transport = RecordedMassiveTransport(fail_429_once=True)
    adapter = MassiveMarketDataAdapter("test-massive-key", transport=transport, sleep=sleeps.append)
    snapshot = adapter.get_snapshot("ABC", AS_OF)
    assert snapshot is not None
    assert sleeps == [0.25]
    assert len(transport.calls) == 5  # 1 retry + 4 endpoint calls incl. pagination


def test_massive_rejects_untrusted_pagination_host_fail_closed():
    adapter = _adapter(RecordedMassiveTransport(bad_next_url=True))
    with pytest.raises(MassiveDataError, match="untrusted host"):
        adapter.get_snapshot("ABC", AS_OF)


def test_massive_rejects_malformed_prices_fail_closed():
    bad = json.loads(_fixture("massive_chain_page1.json"))
    for entry in bad["results"]:
        entry.pop("last_quote", None)
    transport = RecordedMassiveTransport()
    original = transport.request

    def broken(method, url, **kwargs):
        if kwargs.get("params", {}).get("cursor") != "page2" and url.endswith("/options/ABC"):
            return HttpResponse(200, json.dumps(bad))
        return original(method, url, **kwargs)

    transport.request = broken  # type: ignore[method-assign]
    adapter = _adapter(transport)
    with pytest.raises(MassiveDataError, match="no usable option quotes"):
        adapter.get_snapshot("ABC", AS_OF)


def test_massive_factory_is_explicit_and_missing_key_fails_actionably(monkeypatch):
    monkeypatch.delenv("MASSIVE_API_KEY", raising=False)
    monkeypatch.delenv("OPTINSHANDEL_MASSIVE_API_KEY", raising=False)
    adapter = create_market_data_adapter("massive", settings=Settings(_env_file=None))
    with pytest.raises(AdapterNotConfigured, match="MASSIVE_API_KEY"):
        adapter.get_snapshot("ABC", AS_OF)

    configured = Settings(_env_file=None, massive_api_key="test-massive-key")
    assert "test-massive-key" not in repr(configured)
    assert isinstance(
        create_market_data_adapter("massive", settings=configured), MassiveMarketDataAdapter
    )

    with pytest.raises(AdapterNotConfigured, match="not available"):
        create_market_data_adapter("orats").get_snapshot("ABC", AS_OF)


def test_massive_transport_errors_are_propagated():
    class FailingTransport:
        def request(self, *args, **kwargs):
            raise HttpRetryableError("network down")

    adapter = MassiveMarketDataAdapter(
        "test-massive-key", transport=FailingTransport(), max_retries=1
    )
    with pytest.raises(HttpRetryableError):
        adapter.get_snapshot("ABC", AS_OF)


def test_timestamp_ns_precision_is_exact_and_truncated():
    """Fix: ns timestamps must map to exact microseconds via integer arithmetic.

    The previous implementation divided through floats
    (``datetime.fromtimestamp(micros / 1_000_000)``) and rounded sub-microsecond
    digits, which can shift vendor timestamps forward by a microsecond.
    """
    from datetime import timedelta

    from app.data_layer.massive import _timestamp

    # Sub-microsecond digits are truncated, never rounded forward.
    assert _timestamp(1_768_491_600_123_456_789, "ts", unit="ns") == datetime(
        2026, 1, 15, 15, 40, 0, 123456, tzinfo=UTC
    )
    # Exact microsecond boundary stays exact.
    assert _timestamp(1_768_491_600_123_456_000, "ts", unit="ns") == datetime(
        2026, 1, 15, 15, 40, 0, 123456, tzinfo=UTC
    )
    # Millisecond unit keeps working.
    assert _timestamp(1_768_491_600_123, "ts", unit="ms") == datetime(
        2026, 1, 15, 15, 40, 0, 123000, tzinfo=UTC
    )
    # One nanosecond past the epoch truncates to the epoch second, not below it.
    assert _timestamp(1, "ts", unit="ns") == datetime(1970, 1, 1, tzinfo=UTC) + timedelta(0)


class _StatusTransport:
    """Returns a fixed HTTP status per path prefix; everything else uses the recorded fixtures."""

    def __init__(self, overrides: dict[str, tuple[int, str]]) -> None:
        self.overrides = overrides
        self.inner = RecordedMassiveTransport()

    def request(self, method, url, *, params=None, headers=None, body=None, timeout=5.0):
        for prefix, (status, text) in self.overrides.items():
            if urlsplit(url).path.startswith(prefix):
                return HttpResponse(status, text)
        return self.inner.request(
            method, url, params=params, headers=headers, body=body, timeout=timeout
        )


FORBIDDEN_BODY = json.dumps(
    {
        "status": "NOT_AUTHORIZED",
        "request_id": "r1",
        "message": "You are not entitled to this data.",
    }
)


def test_massive_403_surfaces_status_token_and_reason_without_secrets():
    adapter = _adapter(
        _StatusTransport({"/v3/snapshot/options/ABC": (403, FORBIDDEN_BODY)}),
    )
    with pytest.raises(MassiveDataError) as info:
        adapter.get_snapshot("ABC", AS_OF)
    message = str(info.value)
    assert "HTTP 403 NOT_AUTHORIZED" in message
    assert "/v3/snapshot/options/ABC" in message
    assert "Plan" in message
    assert info.value.reason == "MASSIVE_HTTP_403_NOT_AUTHORIZED"
    assert "test-massive-key" not in message
    assert "not entitled" not in message  # free-text vendor message is never copied


def test_massive_401_hint_names_the_key_variable():
    adapter = _adapter(_StatusTransport({"/v2/snapshot": (401, '{"status":"UNAUTHORIZED"}')}))
    with pytest.raises(MassiveDataError) as info:
        adapter.get_snapshot("ABC", AS_OF)
    assert "MASSIVE_API_KEY" in str(info.value)
    assert info.value.reason == "MASSIVE_HTTP_401_UNAUTHORIZED"


def test_massive_vix_forbidden_is_best_effort_and_visible_in_metadata():
    adapter = _adapter(_StatusTransport({"/v3/snapshot/indices": (403, FORBIDDEN_BODY)}))
    snapshot = adapter.get_snapshot("ABC", AS_OF)
    assert snapshot is not None
    assert snapshot.regime.vix_level is None
    assert snapshot.regime.regime == RegimeState.UNKNOWN
    assert snapshot.regime.metadata["vix_unavailable_reason"] == "MASSIVE_HTTP_403_NOT_AUTHORIZED"


def test_massive_underlying_without_last_trade_fails_closed():
    payload = json.loads(_fixture("massive_stock_snapshot.json"))
    del payload["ticker"]["lastTrade"]
    adapter = _adapter(_StatusTransport({"/v2/snapshot": (200, json.dumps(payload))}))
    with pytest.raises(MassiveDataError) as info:
        adapter.get_snapshot("ABC", AS_OF)
    assert info.value.reason == "underlying_no_last_trade"


def test_massive_underlying_newer_than_as_of_is_never_back_dated():
    early = datetime(2026, 1, 15, 11, 0, tzinfo=UTC)  # underlying trade is at 12:00 UTC
    adapter = _adapter(RecordedMassiveTransport())
    assert adapter.get_snapshot("ABC", early) is None


def test_massive_probe_reports_each_endpoint_separately():
    adapter = _adapter(
        _StatusTransport({"/v3/snapshot/indices": (403, FORBIDDEN_BODY)}),
    )
    probes = {p.name: p for p in adapter.probe("ABC")}
    assert probes["stocks snapshot"].ok is True
    assert probes["options chain snapshot"].ok is True
    assert probes["indices snapshot (VIX)"].ok is False
    assert "NOT_AUTHORIZED" in probes["indices snapshot (VIX)"].detail
    assert "test-massive-key" not in " ".join(p.detail for p in probes.values())


@pytest.mark.parametrize(
    "base_url",
    ["https://api.massive.com", "https://api.polygon.io"],
)
def test_massive_accepts_both_documented_hosts(base_url):
    adapter = MassiveMarketDataAdapter("test-massive-key", base_url=base_url)
    assert adapter._host in {"api.massive.com", "api.polygon.io"}


def test_massive_rejects_foreign_host():
    with pytest.raises(ValueError, match="https://api.massive.com"):
        MassiveMarketDataAdapter("test-massive-key", base_url="https://evil.example.com")


def test_legacy_polygon_env_names_still_configure_massive(monkeypatch):
    monkeypatch.delenv("MASSIVE_API_KEY", raising=False)
    monkeypatch.setenv("POLYGON_API_KEY", "legacy-key-value")
    settings = Settings(_env_file=None)
    assert settings.massive_api_key_value() == "legacy-key-value"
    assert settings.massive_base_url == "https://api.massive.com"


def test_massive_name_takes_precedence_over_legacy_name(monkeypatch):
    monkeypatch.setenv("MASSIVE_API_KEY", "new-key-value")
    monkeypatch.setenv("POLYGON_API_KEY", "legacy-key-value")
    assert Settings(_env_file=None).massive_api_key_value() == "new-key-value"


def test_env_file_is_read_from_explicit_path(tmp_path, monkeypatch):
    monkeypatch.delenv("MASSIVE_API_KEY", raising=False)
    monkeypatch.delenv("POLYGON_API_KEY", raising=False)
    env_file = tmp_path / ".env"
    env_file.write_text("POLYGON_API_KEY=from-dotenv-file\n", encoding="utf-8")
    assert Settings(_env_file=str(env_file)).massive_api_key_value() == "from-dotenv-file"


# ------------------------------------------------------------ plan / entitlement diagnosis


@pytest.mark.parametrize(
    ("path", "product", "tier"),
    [
        ("/v2/snapshot/locale/us/markets/stocks/tickers/ABC", "Stocks", "Stocks Developer"),
        ("/v3/snapshot/options/ABC", "Options", "Options Advanced"),
        ("/v3/snapshot/indices", "Indices", "Indices Starter"),
    ],
)
def test_403_hint_names_the_product_and_minimum_tier(path, product, tier):
    from app.data_layer.massive import _vendor_failure
    from app.vendor_transport import HttpError

    error = _vendor_failure(HttpError(403, "x", vendor_status="NOT_AUTHORIZED"), path)
    assert f"Produkt {product}" in str(error)
    assert tier in str(error)
    assert error.reason == "MASSIVE_HTTP_403_NOT_AUTHORIZED"


def test_403_on_options_chain_surfaces_the_options_product_end_to_end():
    adapter = _adapter(_StatusTransport({"/v3/snapshot/options": (403, FORBIDDEN_BODY)}))
    with pytest.raises(MassiveDataError) as info:
        adapter.get_snapshot("ABC", AS_OF)
    assert "Produkt Options" in str(info.value)


def test_vix_404_is_unavailable_not_a_missing_ticker():
    # A 404 on the indices endpoint used to escape _vix() and make get_snapshot() return None.
    adapter = _adapter(_StatusTransport({"/v3/snapshot/indices": (404, "")}))
    snapshot = adapter.get_snapshot("ABC", AS_OF)
    assert snapshot is not None
    assert snapshot.regime.vix_level is None
    assert snapshot.regime.metadata["vix_unavailable_reason"] == "vix_not_found"


def _chain_without_last_quote() -> str:
    payload = json.loads(_fixture("massive_chain_page1.json"))
    for item in payload["results"]:
        item.pop("last_quote", None)
    payload.pop("next_url", None)
    return json.dumps(payload)


def test_probe_flags_plan_without_option_quotes_as_failure():
    adapter = _adapter(
        _StatusTransport({"/v3/snapshot/options/ABC": (200, _chain_without_last_quote())}),
    )
    probes = {p.name: p for p in adapter.probe("ABC")}
    assert probes["options chain snapshot"].ok is False
    assert "Options Advanced" in probes["options chain snapshot"].detail


def test_snapshot_without_option_quotes_names_the_plan_cause():
    adapter = _adapter(
        _StatusTransport({"/v3/snapshot/options/ABC": (200, _chain_without_last_quote())}),
    )
    with pytest.raises(MassiveDataError) as info:
        adapter.get_snapshot("ABC", AS_OF)
    assert info.value.reason == "no_usable_option_quotes"
    assert "Options Advanced" in str(info.value)
    assert "last_quote=" in str(info.value)


def test_missing_last_trade_message_names_plan_and_closed_market():
    payload = json.loads(_fixture("massive_stock_snapshot.json"))
    del payload["ticker"]["lastTrade"]
    adapter = _adapter(_StatusTransport({"/v2/snapshot": (200, json.dumps(payload))}))
    with pytest.raises(MassiveDataError) as info:
        adapter.get_snapshot("ABC", AS_OF)
    assert "Stocks Developer" in str(info.value)
    assert "Overnight" in str(info.value)
