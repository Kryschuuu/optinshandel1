"""Source rotation (massive -> sugra -> yahoo), the Sugra and Yahoo adapters, and doctor.

All offline: transports and yfinance clients are fakes with recorded-shape data.
"""

from __future__ import annotations

import json
from collections import Counter
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal

import pytest

from app.cli import main
from app.config import Settings
from app.data_layer import (
    AdapterNotConfigured,
    DataRotationExhausted,
    FailoverMarketDataAdapter,
    MassiveDataError,
    SourceUnavailableError,
    SugraMarketDataAdapter,
    UnconfiguredMarketDataAdapter,
    YahooFinanceAdapter,
    create_market_data_adapter,
)
from app.data_layer.snapshot_builder import build_snapshot
from app.schemas import OptionRight
from app.vendor_transport import HttpResponse, HttpRetryableError

NOW = datetime(2026, 12, 30, 15, 0, tzinfo=UTC)


def _clock(moment: datetime = NOW):
    box = {"now": moment}
    return (lambda: box["now"]), box


class _Fixed:
    """Stub source: returns a canned result or raises a canned exception."""

    def __init__(self, source: str, result=None, error: BaseException | None = None):
        self.source = source
        self.result = result
        self.error = error
        self.calls = 0

    def get_snapshot(self, symbol, as_of):
        self.calls += 1
        if self.error is not None:
            raise self.error
        return self.result

    def probe(self, symbol):
        return []


def _snapshot(source: str) -> object:
    """A real MarketSnapshot built by the shared builder (no invented values)."""
    from app.data_layer.snapshot_builder import build_snapshot as _build
    from app.schemas import OptionQuote

    quote = OptionQuote(
        option_symbol="ABC260116C00100000",
        underlying_symbol="ABC",
        expiration=date(2026, 1, 16),
        strike=Decimal("100"),
        right=OptionRight.CALL,
        bid=Decimal("1.0"),
        ask=Decimal("1.2"),
        as_of=NOW,
        source=source,
    )
    return _build(
        source=source,
        symbol="ABC",
        underlying_ts=NOW,
        quotes=[quote],
        issues=Counter(),
        vix_level=Decimal("18"),
        vix_ts=NOW,
        vix_reason=None,
        vix_source=f"{source}:vix",
        earnings_events=[],
    )


# ----------------------------------------------------------------- rotation policy


def test_rotation_serves_from_next_source_when_primary_is_unentitled():
    clock, _ = _clock()
    massive = _Fixed(
        "massive", error=MassiveDataError("no", reason="MASSIVE_HTTP_403_NOT_AUTHORIZED")
    )
    sugra = _Fixed("sugra", result=_snapshot("sugra"))
    adapter = FailoverMarketDataAdapter([("massive", massive), ("sugra", sugra)], clock=clock)
    snapshot = adapter.get_snapshot("ABC", NOW)
    assert snapshot.source == "sugra"
    diag = adapter.last_diagnostics
    assert diag["served_by"] == "sugra"
    assert diag["attempts"][0] == {
        "provider": "massive",
        "outcome": "failed",
        "reason": "MASSIVE_HTTP_403_NOT_AUTHORIZED",
    }


def test_failed_source_is_skipped_during_cooldown_then_retried():
    clock, box = _clock()
    massive = _Fixed("massive", error=SourceUnavailableError("x", reason="sugra_http_429"))
    sugra = _Fixed("sugra", result=_snapshot("sugra"))
    adapter = FailoverMarketDataAdapter(
        [("massive", massive), ("sugra", sugra)], clock=clock, cooldown_seconds=300
    )
    adapter.get_snapshot("ABC", NOW)
    assert massive.calls == 1
    adapter.get_snapshot("ABC", NOW)
    assert massive.calls == 1  # not hammered during cooldown
    assert adapter.last_diagnostics["attempts"][0]["outcome"] == "cooldown"
    box["now"] = NOW + timedelta(seconds=301)
    adapter.get_snapshot("ABC", NOW)
    assert massive.calls == 2  # retried after cooldown


def test_no_data_from_primary_does_not_rotate_to_avoid_lookahead_mixing():
    clock, _ = _clock()
    primary = _Fixed("massive", result=None)
    fallback = _Fixed("sugra", result=_snapshot("sugra"))
    adapter = FailoverMarketDataAdapter([("massive", primary), ("sugra", fallback)], clock=clock)
    assert adapter.get_snapshot("ABC", NOW) is None
    assert fallback.calls == 0
    assert adapter.last_diagnostics["served_by"] is None


def test_caller_error_is_raised_not_rotated():
    clock, _ = _clock()
    primary = _Fixed("massive", error=ValueError("as_of must be timezone-aware"))
    fallback = _Fixed("sugra", result=_snapshot("sugra"))
    adapter = FailoverMarketDataAdapter([("massive", primary), ("sugra", fallback)], clock=clock)
    with pytest.raises(ValueError):
        adapter.get_snapshot("ABC", NOW)
    assert fallback.calls == 0


def test_all_sources_failing_raises_one_secret_free_summary():
    clock, _ = _clock()
    adapter = FailoverMarketDataAdapter(
        [
            ("massive", _Fixed("massive", error=HttpRetryableError("boom"))),
            ("sugra", _Fixed("sugra", error=SourceUnavailableError("x", reason="sugra_http_401"))),
        ],
        clock=clock,
    )
    with pytest.raises(DataRotationExhausted) as info:
        adapter.get_snapshot("ABC", NOW)
    message = str(info.value)
    assert "massive=HttpRetryableError" in message
    assert "sugra=sugra_http_401" in message
    assert info.value.reason == "all_sources_failed"


def test_unexpected_exception_type_still_rotates():
    clock, _ = _clock()
    adapter = FailoverMarketDataAdapter(
        [
            ("massive", _Fixed("massive", error=KeyError("schema"))),
            ("yahoo", _Fixed("yahoo", result=_snapshot("yahoo"))),
        ],
        clock=clock,
    )
    assert adapter.get_snapshot("ABC", NOW).source == "yahoo"


def test_rotation_requires_at_least_one_provider():
    with pytest.raises(ValueError):
        FailoverMarketDataAdapter([])


# ----------------------------------------------------------------- Sugra adapter


SUGRA_KEY = "sugra-test-key"


class _SugraTransport:
    """Routes by path; each route returns (status, json-able payload)."""

    def __init__(self, routes: dict[str, tuple[int, object]]):
        self.routes = routes
        self.calls: list[dict] = []

    def request(self, method, url, *, params=None, headers=None, body=None, timeout=5.0):
        from urllib.parse import urlsplit

        assert headers and headers.get("x-api-key") == SUGRA_KEY, "key must travel in the header"
        assert "apiKey" not in (params or {}), "key must not be a query parameter"
        path = urlsplit(url).path
        self.calls.append({"path": path, "params": dict(params or {})})
        for route, (status, payload) in self.routes.items():
            if path == route:
                text = payload if isinstance(payload, str) else json.dumps(payload)
                return HttpResponse(status, text)
        return HttpResponse(404, "")


def _sugra_ok_routes() -> dict[str, tuple[int, object]]:
    meta = {"data_time": "2026-12-30T14:59:00Z", "source": "sugra"}
    contract_call = "ABC270115C00100000"
    contract_put = "ABC270115P00100000"
    return {
        "/api/v2/quotes/ABC/price": (
            200,
            {"data": {"regularMarketPrice": 100.5}, "meta": meta},
        ),
        "/api/v2/quotes/ABC/options": (
            200,
            {"data": {"expirations": ["2027-01-15"]}, "meta": meta},
        ),
        "/api/v2/quotes/ABC/options/2027-01-15": (
            200,
            {
                "data": {
                    "calls": [
                        {
                            "contract_symbol": contract_call,
                            "bid": 1.0,
                            "ask": 1.2,
                            "implied_volatility": 0.3,
                            "open_interest": 50,
                            "volume": 7,
                        }
                    ],
                    "puts": [
                        {
                            "contract_symbol": contract_put,
                            "bid": 0.9,
                            "ask": 1.1,
                            "implied_volatility": 0.31,
                            "open_interest": 40,
                            "volume": 3,
                        }
                    ],
                },
                "meta": meta,
            },
        ),
        "/api/v1/cboe/volatility": (
            200,
            {"data": {"indices": [{"symbol": "VIX", "value": 18.4}]}, "meta": meta},
        ),
    }


def test_sugra_snapshot_from_documented_envelope_uses_header_key_and_source_timestamp():
    transport = _SugraTransport(_sugra_ok_routes())
    adapter = SugraMarketDataAdapter(SUGRA_KEY, transport=transport, sleep=lambda _s: None, clock=lambda: NOW)
    snapshot = adapter.get_snapshot("ABC", NOW)
    assert snapshot.source == "sugra"
    assert {q.right for q in snapshot.quotes} == {OptionRight.CALL, OptionRight.PUT}
    assert snapshot.regime.vix_level == Decimal("18.4")
    assert snapshot.regime.iv_20d_hv_ratio is None  # not provided, not invented
    assert snapshot.as_of == datetime(2026, 12, 30, 14, 59, tzinfo=UTC)


def test_sugra_403_is_a_rotatable_source_error_without_body_or_key():
    transport = _SugraTransport({"/api/v2/quotes/ABC/price": (403, {"message": "plan"})})
    adapter = SugraMarketDataAdapter(SUGRA_KEY, transport=transport, sleep=lambda _s: None, clock=lambda: NOW)
    with pytest.raises(SourceUnavailableError) as info:
        adapter.get_snapshot("ABC", NOW)
    assert info.value.reason == "sugra_http_403"
    assert SUGRA_KEY not in str(info.value)


def test_sugra_schema_mismatch_fails_closed_instead_of_guessing_a_price():
    routes = _sugra_ok_routes()
    routes["/api/v2/quotes/ABC/price"] = (
        200,
        {"data": {"something_else": 1}, "meta": {"data_time": "2026-12-30T14:59:00Z"}},
    )
    adapter = SugraMarketDataAdapter(
        SUGRA_KEY, transport=_SugraTransport(routes), sleep=lambda _s: None, clock=lambda: NOW
    )
    with pytest.raises(SourceUnavailableError) as info:
        adapter.get_snapshot("ABC", NOW)
    assert info.value.reason == "sugra_schema_price"


def test_sugra_missing_vix_is_best_effort_and_visible():
    routes = _sugra_ok_routes()
    routes["/api/v1/cboe/volatility"] = (
        200,
        {"data": {"indices": []}, "meta": {"data_time": "2026-12-30T14:59:00Z"}},
    )
    adapter = SugraMarketDataAdapter(
        SUGRA_KEY, transport=_SugraTransport(routes), sleep=lambda _s: None, clock=lambda: NOW
    )
    snapshot = adapter.get_snapshot("ABC", NOW)
    assert snapshot.regime.vix_level is None
    assert snapshot.regime.metadata["vix_unavailable_reason"] == "sugra_vix_missing"


def test_sugra_rejects_foreign_host_and_missing_key():
    with pytest.raises(ValueError):
        SugraMarketDataAdapter(SUGRA_KEY, base_url="https://evil.example")
    with pytest.raises(ValueError):
        SugraMarketDataAdapter("  ")


# ----------------------------------------------------------------- Yahoo adapter


class _YahooClient:
    def __init__(
        self,
        *,
        price=Decimal("100.5"),
        vix=Decimal("18.4"),
        chains=None,
        expirations=("2026-10-16",),
    ):
        self.price = price
        self.vix = vix
        self.chains = chains
        self._expirations = list(expirations)

    def last_price(self, symbol):
        if symbol == "^VIX":
            return None if self.vix is None else (self.vix, NOW)
        return None if self.price is None else (self.price, NOW - timedelta(minutes=15))

    def expirations(self, symbol):
        return self._expirations

    def chain(self, symbol, expiration):
        return self.chains.get("calls", []), self.chains.get("puts", [])


def _row(contract: str, **overrides):
    row = {
        "contractSymbol": contract,
        "bid": 1.0,
        "ask": 1.2,
        "impliedVolatility": 0.3,
        "openInterest": 10.0,
        "volume": float("nan"),
    }
    row.update(overrides)
    return row


def test_yahoo_maps_yfinance_rows_with_occ_symbols_and_marks_delay():
    client = _YahooClient(
        chains={"calls": [_row("ABC261016C00100000")], "puts": [_row("ABC261016P00100000")]}
    )
    adapter = YahooFinanceAdapter(client=client, clock=lambda: NOW)
    snapshot = adapter.get_snapshot("ABC", NOW)
    assert snapshot.source == "yahoo"
    call = next(q for q in snapshot.quotes if q.right == OptionRight.CALL)
    assert call.option_symbol == "ABC261016C00100000"
    assert call.strike == Decimal("100")
    assert call.volume == 0  # NaN volume is zero, not a crash
    assert call.delta is None
    assert "delayed" in call.metadata
    assert snapshot.regime.vix_level == Decimal("18.4")


def test_yahoo_skips_invalid_rows_and_counts_reasons():
    client = _YahooClient(
        chains={
            "calls": [_row("ABC261016C00100000", bid=2.0, ask=1.0)],
            "puts": [_row("ABC261016P00100000")],
        }
    )
    adapter = YahooFinanceAdapter(client=client, clock=lambda: NOW)
    snapshot = adapter.get_snapshot("ABC", NOW)
    assert len(snapshot.quotes) == 1
    assert adapter.last_diagnostics["skipped_quote_reasons"] == {"bid_ask": 1}


def test_yahoo_occ_root_starting_with_o_is_not_mangled():
    client = _YahooClient(chains={"calls": [_row("OXY261016C00050000")], "puts": []})
    adapter = YahooFinanceAdapter(client=client, clock=lambda: NOW)
    snapshot = adapter.get_snapshot("OXY", NOW)
    assert snapshot.quotes[0].option_symbol == "OXY261016C00050000"


def test_yahoo_refuses_historical_as_of_instead_of_back_dating():
    client = _YahooClient(chains={"calls": [_row("ABC261016C00100000")], "puts": []})
    adapter = YahooFinanceAdapter(client=client, clock=lambda: NOW)
    with pytest.raises(SourceUnavailableError) as info:
        adapter.get_snapshot("ABC", NOW - timedelta(days=3))
    assert info.value.reason == "yahoo_live_only"


def test_yahoo_without_vix_still_serves_with_reason():
    client = _YahooClient(vix=None, chains={"calls": [_row("ABC261016C00100000")], "puts": []})
    adapter = YahooFinanceAdapter(client=client, clock=lambda: NOW)
    snapshot = adapter.get_snapshot("ABC", NOW)
    assert snapshot.regime.vix_level is None
    assert snapshot.regime.metadata["vix_unavailable_reason"] == "yahoo_vix_no_price"


def test_yahoo_without_usable_quotes_is_rotatable():
    client = _YahooClient(chains={"calls": [_row("ABC261016C00100000", bid=0, ask=0)], "puts": []})
    adapter = YahooFinanceAdapter(client=client, clock=lambda: NOW)
    with pytest.raises(SourceUnavailableError) as info:
        adapter.get_snapshot("ABC", NOW)
    assert info.value.reason == "no_usable_option_quotes"


def test_yahoo_without_yfinance_is_a_clear_unavailable_error(monkeypatch):
    import builtins

    real_import = builtins.__import__

    def fake_import(name, *args, **kwargs):
        if name == "yfinance":
            raise ImportError("missing")
        return real_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", fake_import)
    with pytest.raises(SourceUnavailableError) as info:
        YahooFinanceAdapter()
    assert info.value.reason == "yahoo_not_installed"


# ----------------------------------------------------------------- factory / config


def _settings(**values) -> Settings:
    """Settings from field-alias keywords (aliases are the init names for these fields)."""
    aliases = {
        "massive_api_key": "MASSIVE_API_KEY",
        "sugra_api_key": "SUGRA_API_KEY",
        "data_provider_order": "OPTINSHANDEL_DATA_PROVIDER_ORDER",
        "provider_cooldown_seconds": "OPTINSHANDEL_PROVIDER_COOLDOWN_SECONDS",
    }
    return Settings(_env_file=None, **{aliases.get(k, k): v for k, v in values.items()})


def test_auto_factory_builds_rotation_in_configured_order_and_skips_keyless_sources():
    adapter = create_market_data_adapter(
        "auto",
        settings=_settings(
            massive_api_key="m-key",
            data_provider_order="massive,sugra,yahoo",
        ),
    )
    assert isinstance(adapter, FailoverMarketDataAdapter)
    # yahoo is included only when the optional yfinance package is importable
    assert adapter.order[0] == "massive"
    assert set(adapter.order) <= {"massive", "yahoo"}
    assert "sugra" not in adapter.order  # no key: never called with a guessed credential


def test_auto_factory_with_sugra_key_places_sugra_in_chain():
    adapter = create_market_data_adapter(
        "auto",
        settings=_settings(
            massive_api_key="m", sugra_api_key="s", data_provider_order="sugra,massive"
        ),
    )
    assert adapter.order == ["sugra", "massive"]


def test_auto_factory_without_any_source_fails_closed_naming_the_keys():
    adapter = create_market_data_adapter(
        "auto", settings=_settings(data_provider_order="massive,sugra")
    )
    assert isinstance(adapter, UnconfiguredMarketDataAdapter)
    with pytest.raises(AdapterNotConfigured) as info:
        adapter.get_snapshot("ABC", NOW)
    assert "MASSIVE_API_KEY" in str(info.value) and "SUGRA_API_KEY" in str(info.value)


def test_unknown_provider_name_is_rejected_loudly():
    with pytest.raises(ValueError):
        create_market_data_adapter("auto", settings=_settings(data_provider_order="massive,bogus"))


def test_sugra_key_is_read_from_legacy_env_and_masked_in_repr(monkeypatch):
    monkeypatch.setenv("SUGRA_API_KEY", "sugra-secret-value")
    settings = Settings(_env_file=None)
    assert settings.sugra_api_key_value() == "sugra-secret-value"
    assert "sugra-secret-value" not in repr(settings)


def test_provider_cooldown_is_bounded():
    with pytest.raises(ValueError):
        _settings(provider_cooldown_seconds=-1)


# ----------------------------------------------------------------- CLI behaviour


def test_paper_auto_without_any_key_is_one_line_error(tmp_path, capsys, monkeypatch):
    monkeypatch.setenv("OPTINSHANDEL_DATA_PROVIDER_ORDER", "massive,sugra")
    exit_code = main(
        [
            "paper",
            "--feed",
            "auto",
            "--symbol",
            "ABC",
            "--state",
            str(tmp_path / "s.json"),
            "--audit",
            str(tmp_path / "a.db"),
        ]
    )
    captured = capsys.readouterr()
    assert exit_code == 1
    assert captured.err.count("\n") == 1
    assert "Traceback" not in captured.err


def test_build_snapshot_refuses_empty_quotes_as_rotatable():
    with pytest.raises(SourceUnavailableError):
        build_snapshot(
            source="sugra",
            symbol="ABC",
            underlying_ts=NOW,
            quotes=[],
            issues=Counter(),
            vix_level=None,
            vix_ts=None,
            vix_reason="x",
            vix_source=None,
            earnings_events=[],
        )
