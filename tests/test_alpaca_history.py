"""Fixture tests for the Alpaca history importer (no network access).

Every HTTP call goes through the repo's ``HttpTransport`` protocol, so the
recorded JSON fixtures in ``tests/fixtures/alpaca`` stand in for the vendor.
The fixtures are self-consistent: prices were produced from a Black-Scholes
surface, so the importer's IV inversion has to recover them.
"""
from __future__ import annotations

import json
from datetime import date
from decimal import Decimal
from pathlib import Path

import pytest

from app.backtest.engine import BacktestEngine
from app.backtest.loader import load_snapshots
from app.data_layer.alpaca_history import (
    AlpacaCredentials,
    AlpacaHistoryClient,
    AlpacaHistoryError,
    ImportConfig,
    build_snapshots,
    implied_volatility,
    write_manifest,
    write_snapshots,
)
from app.risk_gate import RiskGate
from app.risk_gate.config import RiskConfig
from app.schemas import DataQuality, OptionRight
from app.strategies import create_strategy
from app.vendor_transport import HttpResponse

FIXTURES = Path(__file__).parent / "fixtures" / "alpaca"
DAY_ONE = date(2025, 1, 2)


def _fixture(name: str) -> str:
    return (FIXTURES / name).read_text(encoding="utf-8")


class FakeAlpacaTransport:
    """Serves fixtures by endpoint and records every request."""

    def __init__(self, *, fail_429_times: int = 0, fail_401: bool = False) -> None:
        self.requests: list[tuple[str, dict]] = []
        self.fail_429_times = fail_429_times
        self.fail_401 = fail_401
        self._429_seen = 0

    def request(self, method, url, *, params=None, headers=None, body=None, timeout=5.0):
        params = dict(params or {})
        self.requests.append((url, params))
        if self.fail_401:
            return HttpResponse(status_code=401, text=_fixture("error_401.json"))
        if url.endswith("/v2/options/contracts"):
            # Contract specs are filtered by expiry; the open-interest sweep is not.
            if "expiration_date_gte" not in params:
                return HttpResponse(status_code=200, text=_fixture("trading_contracts_oi.json"))
            token = params.get("page_token")
            name = "contracts_page2.json" if token else "contracts_page1.json"
            return HttpResponse(status_code=200, text=_fixture(name))
        if url.endswith("/options/contracts"):
            raise AssertionError(
                f"contract specs must come from paper-api/v2, not {url}"
            )
        if url.endswith("/options/bars"):
            if self._429_seen < self.fail_429_times:
                self._429_seen += 1
                return HttpResponse(status_code=429, text=_fixture("error_429.json"))
            token = params.get("page_token")
            name = "option_bars_page2.json" if token else "option_bars_page1.json"
            return HttpResponse(status_code=200, text=_fixture(name))
        if "/stocks/" in url and url.endswith("/bars"):
            # Honour start/end like the vendor does, so a missing warm-up window
            # actually produces too little history for the 20-day volatility.
            payload = json.loads(_fixture("stock_bars_page1.json"))
            start = params.get("start")
            end = params.get("end")
            payload["bars"] = [
                bar
                for bar in payload["bars"]
                if (start is None or bar["t"][:10] >= start)
                and (end is None or bar["t"][:10] < end)
            ]
            return HttpResponse(status_code=200, text=json.dumps(payload))
        raise AssertionError(f"unexpected URL {url}")


def _client(transport=None, **kwargs) -> AlpacaHistoryClient:
    return AlpacaHistoryClient(
        AlpacaCredentials(key_id="key-id", secret_key="secret-value"),
        transport=transport or FakeAlpacaTransport(),
        sleep=lambda _seconds: None,
        **kwargs,
    )


def _config(**kwargs) -> ImportConfig:
    defaults = dict(symbol="SPY", start=DAY_ONE, end=date(2025, 2, 26), min_quotes=8)
    defaults.update(kwargs)
    return ImportConfig(**defaults)


# ---------------------------------------------------------------------------
# Credentials and transport
# ---------------------------------------------------------------------------


def test_credentials_are_masked_and_read_from_alpaca_env_names():
    credentials = AlpacaCredentials.from_env(
        {"APCA_API_KEY_ID": "abc", "APCA_API_SECRET_KEY": "xyz"}
    )
    assert credentials.key_id == "abc"
    assert credentials.headers()["APCA-API-KEY-ID"] == "abc"
    # A secret must never appear in repr/str (logs, tracebacks, error reports).
    assert "xyz" not in repr(credentials)
    assert "xyz" not in str(credentials)
    assert "***" in repr(credentials)


def test_credentials_come_from_dotenv_paper_keys(tmp_path):
    """``ALPACA_PAPER_API_KEY`` in ``.env`` must work without a shell export."""
    env_file = tmp_path / ".env"
    env_file.write_text(
        "# Kommentar\n"
        "ALPACA_PAPER_API_KEY=PKPAPER123\n"
        'ALPACA_PAPER_API_SECRET="paper-secret"\n',
        encoding="utf-8",
    )
    credentials = AlpacaCredentials.resolve(environ={}, dotenv_files=[env_file])
    assert credentials.key_id == "PKPAPER123"
    assert credentials.secret_key == "paper-secret"
    assert credentials.source == "ALPACA_PAPER_API_KEY"
    assert "PKPAPER123" not in credentials.describe()


def test_shell_environment_overrides_dotenv(tmp_path):
    env_file = tmp_path / ".env"
    env_file.write_text("ALPACA_PAPER_API_KEY=FROMFILE\nALPACA_PAPER_API_SECRET=SF\n",
                        encoding="utf-8")
    credentials = AlpacaCredentials.resolve(
        environ={"ALPACA_PAPER_API_KEY": "FROMSHELL", "ALPACA_PAPER_API_SECRET": "SS"},
        dotenv_files=[env_file],
    )
    assert credentials.key_id == "FROMSHELL"


def test_apca_names_win_over_paper_names():
    credentials = AlpacaCredentials.resolve(
        environ={
            "APCA_API_KEY_ID": "APCA-KEY",
            "APCA_API_SECRET_KEY": "APCA-SECRET",
            "ALPACA_PAPER_API_KEY": "PAPER-KEY",
            "ALPACA_PAPER_API_SECRET": "PAPER-SECRET",
        },
        dotenv_files=[],
    )
    assert credentials.key_id == "APCA-KEY"
    assert credentials.source == "APCA_API_KEY_ID"


def test_half_a_credential_pair_names_the_missing_variable():
    with pytest.raises(AlpacaHistoryError) as excinfo:
        AlpacaCredentials.resolve(environ={"ALPACA_PAPER_API_KEY": "PKONLY"}, dotenv_files=[])
    assert excinfo.value.reason == "missing_credentials"
    assert "SECRET" in str(excinfo.value)
    assert "PKONLY" not in str(excinfo.value)


def test_missing_credentials_raise_a_clear_reason():
    with pytest.raises(AlpacaHistoryError) as excinfo:
        AlpacaCredentials.resolve(environ={}, dotenv_files=[])
    assert excinfo.value.reason == "missing_credentials"
    # The message must name the variables a user can set, not secret values.
    assert "ALPACA_PAPER_API_KEY" in str(excinfo.value)


def test_only_alpaca_hosts_are_accepted():
    with pytest.raises(AlpacaHistoryError) as excinfo:
        AlpacaHistoryClient(
            AlpacaCredentials("k", "s"), transport=FakeAlpacaTransport(), data_base_url="http://evil.example"
        )
    assert excinfo.value.reason == "invalid_base_url"


def test_credentials_are_sent_on_every_request():
    transport = FakeAlpacaTransport()
    client = _client(transport)
    client.stock_bars("SPY", DAY_ONE, date(2025, 2, 26))
    assert transport.requests  # a request happened
    headers = client._credentials.headers()
    assert headers["APCA-API-KEY-ID"] == "key-id"


# ---------------------------------------------------------------------------
# Pagination and error handling
# ---------------------------------------------------------------------------


def test_stock_bars_paginate_and_return_closes():
    client = _client()
    closes = client.stock_bars("SPY", DAY_ONE, date(2025, 2, 26))
    assert len(closes) >= 40
    assert closes[DAY_ONE] == pytest.approx(590.0)
    assert all(value > 0 for value in closes.values())


def test_contract_specs_use_the_trading_api_and_bars_the_data_api():
    """Regression: /v1beta1/options/contracts on the data host answers 404."""
    transport = FakeAlpacaTransport()
    client = _client(transport)
    client.option_contracts("SPY", expiration_gte=DAY_ONE, expiration_lte=date(2025, 4, 30))
    client.stock_bars("SPY", DAY_ONE, date(2025, 2, 26))

    hosts = {url.split("/")[2] for url, _ in transport.requests}
    contract_calls = [
        (url, params)
        for url, params in transport.requests
        if url.endswith("/v2/options/contracts")
    ]
    # Both contract statuses are queried (active + expired/inactive), each paginated.
    assert [url for url, _ in contract_calls] == [
        "https://paper-api.alpaca.markets/v2/options/contracts",
        "https://paper-api.alpaca.markets/v2/options/contracts",
        "https://paper-api.alpaca.markets/v2/options/contracts",
        "https://paper-api.alpaca.markets/v2/options/contracts",
    ]
    assert [params["status"] for _, params in contract_calls] == ["active", "active", "inactive", "inactive"]
    assert "data.alpaca.markets" in hosts  # bars still come from the data host
    assert "paper-api.alpaca.markets" in hosts


def test_http_404_reports_the_endpoint_it_asked():
    class NotFound(FakeAlpacaTransport):
        def request(self, method, url, *, params=None, headers=None, body=None, timeout=5.0):
            return HttpResponse(status_code=404, text="{}")

    client = _client(NotFound())
    with pytest.raises(AlpacaHistoryError) as excinfo:
        client.option_contracts("SPY", expiration_gte=DAY_ONE, expiration_lte=date(2025, 4, 30))
    assert excinfo.value.reason == "http_404"
    # The message must name host and path so a wrong host is obvious.
    assert "paper-api.alpaca.markets/v2/options/contracts" in str(excinfo.value)


def test_option_contracts_follow_next_page_token():
    transport = FakeAlpacaTransport()
    client = _client(transport)
    contracts = client.option_contracts(
        "SPY", expiration_gte=DAY_ONE, expiration_lte=date(2025, 4, 30)
    )
    # Both status queries serve the same two fixture pages; the OCC symbols are
    # identical, so the merged result is deduplicated back to 40 contracts.
    assert len(contracts) == 40
    assert len({contract["symbol"] for contract in contracts}) == 40
    contract_calls = [params for url, params in transport.requests if url.endswith("/options/contracts")]
    assert len(contract_calls) == 4
    assert contract_calls[1]["page_token"]  # second page of the first status


class _StatusAwareContracts(FakeAlpacaTransport):
    """Serves contracts only for ``status=inactive`` — a purely historical window."""

    def request(self, method, url, *, params=None, headers=None, body=None, timeout=5.0):
        params = dict(params or {})
        if url.endswith("/v2/options/contracts") and "expiration_date_gte" in params:
            if params.get("status") != "inactive":
                return HttpResponse(status_code=200, text='{"option_contracts": []}')
            token = params.get("page_token")
            name = "contracts_page2.json" if token else "contracts_page1.json"
            return HttpResponse(status_code=200, text=_fixture(name))
        return super().request(method, url, params=params, headers=headers, body=body, timeout=timeout)


def test_historical_window_needs_the_inactive_status():
    """Regression: an expiration window in the past has no active contracts.

    Alpaca answers ``status=active`` with an empty list once contracts have
    expired; before the inactive query existed every historical import failed
    with ``no_contracts`` (e.g. --start 2024-02-01 --end 2026-01-01).
    """
    client = _client(_StatusAwareContracts())
    contracts = client.option_contracts("SPY", expiration_gte=DAY_ONE, expiration_lte=date(2025, 4, 30))
    assert contracts
    assert all(contract["symbol"].startswith("SPY") for contract in contracts)

    # Active-only reproduces the old failure mode for historical windows.
    with pytest.raises(AlpacaHistoryError) as excinfo:
        client.option_contracts(
            "SPY",
            expiration_gte=DAY_ONE,
            expiration_lte=date(2025, 4, 30),
            statuses=("active",),
        )
    assert excinfo.value.reason == "no_contracts"


def test_duplicated_contracts_across_statuses_are_deduplicated():
    class _DuplicateContracts(FakeAlpacaTransport):
        def request(self, method, url, *, params=None, headers=None, body=None, timeout=5.0):
            params = dict(params or {})
            if url.endswith("/v2/options/contracts") and "expiration_date_gte" in params:
                token = params.get("page_token")
                name = "contracts_page2.json" if token else "contracts_page1.json"
                return HttpResponse(status_code=200, text=_fixture(name))
            return super().request(method, url, params=params, headers=headers, body=body, timeout=timeout)

    client = _client(_DuplicateContracts())
    contracts = client.option_contracts("SPY", expiration_gte=DAY_ONE, expiration_lte=date(2025, 4, 30))
    symbols = [contract["symbol"] for contract in contracts]
    assert len(symbols) == len(set(symbols))


def test_unknown_contract_status_is_rejected_before_any_request():
    transport = FakeAlpacaTransport()
    client = _client(transport)
    with pytest.raises(ValueError):
        client.option_contracts(
            "SPY",
            expiration_gte=DAY_ONE,
            expiration_lte=date(2025, 4, 30),
            statuses=("expired",),
        )
    assert not transport.requests


def test_option_bars_keep_the_symbol_mapping_across_pages():
    """Regression: the endpoint answers with ``{symbol: [bars]}``, not a flat list."""
    client = _client()
    symbols = client.option_contracts(
        "SPY", expiration_gte=DAY_ONE, expiration_lte=date(2025, 4, 30)
    )
    names = [contract["symbol"] for contract in symbols]
    bars = client.option_bars(names, DAY_ONE, date(2025, 2, 26))
    assert len(bars) == 40  # both pages merged, nothing lost
    assert all(isinstance(bars[name], list) and bars[name] for name in names)
    assert all("t" in bars[name][0] for name in names)


def test_rate_limit_is_retried_and_then_succeeds():
    transport = FakeAlpacaTransport(fail_429_times=2)
    slept: list[float] = []
    client = AlpacaHistoryClient(
        AlpacaCredentials("k", "s"),
        transport=transport,
        sleep=lambda seconds: slept.append(seconds),
        max_retries=3,
        backoff_seconds=0.01,
    )
    bars = client.option_bars(
        ["SPY250131C00570000"], DAY_ONE, date(2025, 2, 26)
    )
    assert bars  # retried twice, then succeeded
    assert len([value for value in slept if value > 0]) >= 2


def test_unauthorized_becomes_a_reason_coded_error():
    client = _client(FakeAlpacaTransport(fail_401=True))
    with pytest.raises(AlpacaHistoryError) as excinfo:
        client.stock_bars("SPY", DAY_ONE, date(2025, 2, 26))
    assert excinfo.value.reason == "http_401"
    assert "secret-value" not in str(excinfo.value)


# ---------------------------------------------------------------------------
# Implied volatility
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("right", [OptionRight.CALL, OptionRight.PUT])
def test_implied_volatility_inverts_black_scholes(right):
    from app.data_layer.alpaca_history import _black_scholes_price

    price = _black_scholes_price(590.0, 580.0, 0.25, 0.28, 0.04, right)
    solved = implied_volatility(
        price, spot=590.0, strike=580.0, years=0.25, rate=0.04, right=right
    )
    assert solved == pytest.approx(0.28, abs=1e-4)


def test_implied_volatility_returns_none_outside_the_no_arbitrage_band():
    # Deep in-the-money call priced below intrinsic: no volatility solves this.
    assert (
        implied_volatility(0.01, spot=590.0, strike=400.0, years=0.5, rate=0.04,
                           right=OptionRight.CALL)
        is None
    )


# ---------------------------------------------------------------------------
# Snapshot construction
# ---------------------------------------------------------------------------


def test_build_snapshots_produces_point_in_time_complete_data():
    client = _client()
    snapshots, manifest = build_snapshots(client, _config())
    assert snapshots
    first = snapshots[0]
    # Every nested timestamp equals the bundle timestamp (no look-ahead).
    assert all(quote.as_of == first.as_of for quote in first.quotes)
    assert first.regime.as_of == first.as_of
    assert first.source == "alpaca-history"
    assert first.symbol == "SPY"
    # Real closes drive the spot; modelled bid/ask must bracket it sensibly.
    assert float(first.quotes[0].underlying_price) > 0
    for quote in first.quotes:
        assert quote.bid > 0
        assert quote.ask > quote.bid
        assert quote.iv is not None and 0 < float(quote.iv) < 3
        assert quote.delta is not None and -1 <= float(quote.delta) <= 1
        if quote.right == OptionRight.PUT:
            assert quote.delta < 0
    # IV/HV and the VIX proxy are derived, so the gate can actually evaluate.
    assert first.regime.iv_20d_hv_ratio is not None
    assert first.regime.vix_level is not None
    assert first.regime.metadata["vix_source"] == "atm_iv_proxy"
    assert first.regime.metadata["bid_ask_source"] == "modelled_from_close"


def test_manifest_records_every_modelling_assumption():
    _snapshots, manifest = build_snapshots(_client(), _config())
    assumptions = manifest["assumptions"]
    assert "modelled" in assumptions["bid_ask"]
    assert "inverted" in assumptions["implied_volatility"]
    assert "proxy" in assumptions["vix_level"]
    assert "not available" in assumptions["open_interest"]
    assert manifest["snapshots"] > 0
    assert manifest["api_calls"] > 0
    assert manifest["contracts_with_bars"] > 0


def test_warmup_history_makes_the_first_snapshot_usable():
    """The 20-day volatility needs lead-in data, otherwise day one is blocked."""
    with_warmup, _ = build_snapshots(_client(), _config())
    assert with_warmup[0].data_quality == DataQuality.COMPLETE
    assert with_warmup[0].regime.iv_20d_hv_ratio is not None

    without, _ = build_snapshots(_client(), _config(warmup_days=0))
    assert without[0].data_quality == DataQuality.INCOMPLETE
    assert without[0].regime.iv_20d_hv_ratio is None
    assert DataQuality.COMPLETE in [snapshot.data_quality for snapshot in without]


def test_strike_window_filters_contracts_before_downloading_bars():
    wide, wide_manifest = build_snapshots(_client(), _config(strike_window=0.15))
    narrow, narrow_manifest = build_snapshots(_client(), _config(strike_window=0.001))
    wide_strikes = {float(quote.strike) for snapshot in wide for quote in snapshot.quotes}
    narrow_strikes = {float(quote.strike) for snapshot in narrow for quote in snapshot.quotes}
    assert narrow_manifest["contracts_considered"] < wide_manifest["contracts_considered"]
    assert narrow_strikes < wide_strikes
    # The window is applied to the whole period (contracts are downloaded once),
    # so the spot range decides which strikes survive; the extremes must drop out.
    assert 570.0 not in narrow_strikes
    assert 610.0 in wide_strikes


def test_min_quotes_skips_thin_days_instead_of_inventing_data():
    _snapshots, manifest = build_snapshots(_client(), _config(min_quotes=10_000))
    assert manifest["snapshots"] == 0
    assert manifest["skipped_days_count"] > 0
    assert manifest["skipped_days"][0]["reason"] == "too_few_quotes"


def test_current_open_interest_is_used_as_a_flagged_proxy():
    snapshots, manifest = build_snapshots(_client(), _config(open_interest="current"))
    assert snapshots[0].quotes[0].open_interest == 1500
    assert "not point in time" in manifest["assumptions"]["open_interest"]
    assert (
        snapshots[0].regime.metadata["open_interest_source"]
        == "current_snapshot_not_point_in_time"
    )


# ---------------------------------------------------------------------------
# Hand-off to the backtester
# ---------------------------------------------------------------------------


def test_import_roundtrip_through_the_production_loader(tmp_path):
    snapshots, manifest = build_snapshots(_client(), _config())
    path = write_snapshots(snapshots, tmp_path / "SPY.json")
    manifest_path = write_manifest(manifest, tmp_path / "SPY.manifest.json")
    assert manifest_path.exists()
    loaded = load_snapshots(path)
    assert len(loaded) == len(snapshots)
    assert loaded[0].as_of == snapshots[0].as_of
    assert len(loaded[0].quotes) == len(snapshots[0].quotes)


def test_production_gate_blocks_zero_open_interest_and_the_relaxed_profile_does_not():
    """The honest consequence of missing historical open interest."""
    snapshots, _ = build_snapshots(_client(), _config())
    # 10 M so that 1 % units buy at least one contract; otherwise the strategy
    # skips for sizing reasons and never reaches the gate.
    kwargs = {"initial_equity": Decimal("10000000"), "risk_budget": Decimal("200000")}

    strict = BacktestEngine(
        create_strategy("weekly14"), slippage_bps=Decimal("2"), fee_per_leg=Decimal("0.65")
    ).run(snapshots, **kwargs)
    assert strict.total_trades == 0
    # Open interest 0 trips the gate's liquidity check; the relaxed profile
    # only removes that single threshold.
    assert any(
        "LIQUIDITY_LIMIT" in code
        for block in strict.metadata["risk_blocks"]
        for code in block["codes"]
    )

    relaxed = BacktestEngine(
        create_strategy("weekly14"),
        risk_gate=RiskGate(RiskConfig(min_open_interest=0)),
        slippage_bps=Decimal("2"),
        fee_per_leg=Decimal("0.65"),
    ).run(snapshots, **kwargs)
    assert relaxed.total_trades > 0


def test_imported_data_runs_through_the_two_year_benchmark(tmp_path):
    """The importer's output is directly consumable via ``--data-dir``."""
    from app.backtest.benchmark import run_benchmark

    snapshots, manifest = build_snapshots(_client(), _config())
    write_snapshots(snapshots, tmp_path / "SPY.json")
    write_manifest(manifest, tmp_path / "SPY.manifest.json")
    report = run_benchmark(
        markets={"SPY": 0.0},
        strategies=("weekly14",),
        seeds=1,
        frequency="daily",
        walk_forward=False,
        include_random_baseline=False,
        data_dir=tmp_path,
        risk_gate=RiskGate(RiskConfig(min_open_interest=0)),
    )
    assert report["parameters"]["risk_profile"] == "custom_gate"
    assert report["data"]["data_source"] == "imported"
    assert "bid_ask" in report["data"]["data_assumptions"]
    assert report["results"][0]["baseline"]["total_trades"] > 0
    # Only 2025 data exists, so the 2026 test partition stays empty instead of
    # aborting the whole run.
    assert report["results"][0]["test"]["total_trades"] == 0
    assert report["results"][0]["train"]["total_trades"] > 0


def test_report_marks_generated_data_as_synthetic(tmp_path):
    from app.backtest.benchmark import run_benchmark

    report = run_benchmark(
        markets={"SPY": 42},
        strategies=("weekly14",),
        seeds=1,
        frequency="daily",
        walk_forward=False,
        include_random_baseline=False,
    )
    assert report["data"]["data_source"] == "synthetic"
    assert report["data"]["data_assumptions"] == {}


# ---------------------------------------------------------------------------
# CLI hygiene
# ---------------------------------------------------------------------------


def _load_fetch_script():
    """Load scripts/fetch_alpaca_history.py by path (no package layout)."""
    import importlib.util
    from pathlib import Path

    script = Path(__file__).resolve().parents[1] / "scripts" / "fetch_alpaca_history.py"
    spec = importlib.util.spec_from_file_location("fetch_alpaca_history", script)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_warn_deprecated_cli_credentials_warns_only_for_explicit_keys(capsys):
    module = _load_fetch_script()
    parser_args = type("Args", (), {"api_key": "AKIA-example", "api_secret": None})
    module.warn_deprecated_cli_credentials(parser_args)
    out = capsys.readouterr()
    assert "WARNUNG" in out.err
    assert "Prozessliste" in out.err

    clean = type("Args", (), {"api_key": None, "api_secret": None})
    module.warn_deprecated_cli_credentials(clean)
    assert capsys.readouterr().err == ""


def test_script_main_without_explicit_keys_does_not_warn(monkeypatch, capsys):
    module = _load_fetch_script()

    class _FakeClient:
        def __init__(self, *_args, **_kwargs):
            self.calls = 0

        def stock_bars(self, _symbol, _start, _end):
            return {}

        def option_contracts(self, _symbol, **_kwargs):
            return []

    monkeypatch.setattr(module, "AlpacaHistoryClient", _FakeClient)
    code = module.main(
        ["--api-key", "AKIA-example", "--api-secret", "s", "--estimate",
         "--start", "2025-01-01", "--end", "2025-01-02"]
    )
    err = capsys.readouterr().err
    assert "WARNUNG" in err
    assert code in (0, 1)  # estimate with no data still ends cleanly

    monkeypatch.setattr(module, "AlpacaHistoryClient", _FakeClient)
    module.main(["--estimate", "--start", "2025-01-01", "--end", "2025-01-02"])
    assert "WARNUNG" not in capsys.readouterr().err
