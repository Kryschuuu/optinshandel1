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
    PolygonDataError,
    PolygonMarketDataAdapter,
    create_market_data_adapter,
)
from app.schemas import DataQuality, OptionRight, RegimeState
from app.vendor_transport import HttpResponse, HttpRetryableError

FIXTURES = Path(__file__).parent / "fixtures"
AS_OF = datetime(2026, 1, 15, 12, 0, tzinfo=UTC)


def _fixture(name: str) -> str:
    return (FIXTURES / name).read_text(encoding="utf-8")


class RecordedPolygonTransport:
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
        assert (params or {}).get("apiKey") == "test-polygon-key"
        self.calls.append({"url": url, "params": params or {}, "path": parsed.path})
        if self.fail_429_once and not self._429_done:
            self._429_done = True
            return HttpResponse(429, "")
        if parsed.path.endswith("/tickers/ABC"):
            return HttpResponse(200, _fixture("polygon_underlying.json"))
        if parsed.path.endswith("/tickers/VIX"):
            return HttpResponse(200, _fixture("polygon_vix.json"))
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
                return HttpResponse(200, _fixture("polygon_chain_page2.json"))
            return HttpResponse(200, _fixture("polygon_chain_page1.json"))
        return HttpResponse(404, "")


def _adapter(transport: RecordedPolygonTransport, **kwargs) -> PolygonMarketDataAdapter:
    return PolygonMarketDataAdapter(
        "test-polygon-key", transport=transport, sleep=lambda _: None, **kwargs
    )


def test_polygon_fixture_mapping_pagination_and_point_in_time():
    transport = RecordedPolygonTransport()
    adapter = _adapter(transport)
    snapshot = adapter.get_snapshot("ABC", AS_OF)

    assert snapshot is not None
    assert snapshot.symbol == "ABC"
    assert snapshot.source == "polygon"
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
    assert quote.source == "polygon"

    # Point-in-time regime: VIX is present, IV/HV and tail risk are honestly None.
    assert snapshot.regime.vix_level == Decimal("18.5")
    assert snapshot.regime.regime == RegimeState.NEUTRAL
    assert snapshot.regime.iv_20d_hv_ratio is None
    assert snapshot.regime.tail_risk_score is None
    assert snapshot.regime.data_quality == DataQuality.INCOMPLETE
    assert snapshot.earnings_events == []
    assert adapter.last_diagnostics["earnings_calendar"] == "NOT_PROVIDED_BY_POLYGON"

    chain_calls = [call for call in transport.calls if "/options/ABC" in call["path"]]
    assert len(chain_calls) == 2  # pagination followed next_url
    assert all(quote.as_of <= AS_OF for quote in snapshot.quotes)


def test_polygon_returns_none_when_no_data_at_or_before_as_of():
    adapter = _adapter(RecordedPolygonTransport())
    assert adapter.get_snapshot("ABC", datetime(2026, 1, 15, 11, 59, tzinfo=UTC)) is None


def test_polygon_retries_rate_limits_with_backoff():
    sleeps: list[float] = []
    transport = RecordedPolygonTransport(fail_429_once=True)
    adapter = PolygonMarketDataAdapter(
        "test-polygon-key", transport=transport, sleep=sleeps.append
    )
    snapshot = adapter.get_snapshot("ABC", AS_OF)
    assert snapshot is not None
    assert sleeps == [0.25]
    assert len(transport.calls) == 5  # 1 retry + 4 endpoint calls incl. pagination


def test_polygon_rejects_untrusted_pagination_host_fail_closed():
    adapter = _adapter(RecordedPolygonTransport(bad_next_url=True))
    with pytest.raises(PolygonDataError, match="untrusted host"):
        adapter.get_snapshot("ABC", AS_OF)


def test_polygon_rejects_malformed_prices_fail_closed():
    bad = json.loads(_fixture("polygon_chain_page1.json"))
    for entry in bad["results"]:
        entry.pop("last_quote", None)
    transport = RecordedPolygonTransport()
    original = transport.request

    def broken(method, url, **kwargs):
        if kwargs.get("params", {}).get("cursor") != "page2" and url.endswith("/options/ABC"):
            return HttpResponse(200, json.dumps(bad))
        return original(method, url, **kwargs)

    transport.request = broken  # type: ignore[method-assign]
    adapter = _adapter(transport)
    with pytest.raises(PolygonDataError, match="no usable option quotes"):
        adapter.get_snapshot("ABC", AS_OF)


def test_polygon_factory_is_explicit_and_missing_key_fails_actionably(monkeypatch):
    monkeypatch.delenv("POLYGON_API_KEY", raising=False)
    monkeypatch.delenv("OPTINSHANDEL_POLYGON_API_KEY", raising=False)
    adapter = create_market_data_adapter("polygon", settings=Settings(_env_file=None))
    with pytest.raises(AdapterNotConfigured, match="POLYGON_API_KEY"):
        adapter.get_snapshot("ABC", AS_OF)

    configured = Settings(_env_file=None, polygon_api_key="test-polygon-key")
    assert "test-polygon-key" not in repr(configured)
    assert isinstance(create_market_data_adapter("polygon", settings=configured), PolygonMarketDataAdapter)

    with pytest.raises(AdapterNotConfigured, match="not usable"):
        create_market_data_adapter("orats").get_snapshot("ABC", AS_OF)


def test_polygon_transport_errors_are_propagated():
    class FailingTransport:
        def request(self, *args, **kwargs):
            raise HttpRetryableError("network down")

    adapter = PolygonMarketDataAdapter(
        "test-polygon-key", transport=FailingTransport(), max_retries=1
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

    from app.data_layer.polygon import _timestamp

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
