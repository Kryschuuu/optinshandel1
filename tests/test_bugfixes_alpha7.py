"""Regression tests for the alpha.7 bug fixes."""

from datetime import timedelta
from decimal import Decimal

import pytest
from test_failover_sources import NOW, SUGRA_KEY, _sugra_ok_routes, _SugraTransport

from app.backtest.demo import make_demo_snapshots
from app.config import Settings
from app.data_layer.base import SourceUnavailableError
from app.data_layer.failover import FailoverMarketDataAdapter
from app.data_layer.sugra import SugraMarketDataAdapter
from app.execution_engine.broker import SandboxBrokerAdapter
from app.paper_session import PaperSession
from app.schemas import OptionQuote
from app.strategies import create_strategy


def _sugra(routes):
    return SugraMarketDataAdapter(
        SUGRA_KEY, transport=_SugraTransport(routes), sleep=lambda _s: None, clock=lambda: NOW
    )


def test_working_entry_order_is_tracked_not_resubmitted_and_survives_resume():
    broker = SandboxBrokerAdapter(auto_fill=False)
    session = PaperSession(create_strategy("playbook3535"), broker=broker)
    snapshots = make_demo_snapshots()
    session.step(snapshots[0])
    order_id = session.pending_entry.report.broker_order_id
    for snapshot in snapshots[1:]:
        session.step(snapshot)
    assert session.pending_entry.report.broker_order_id == order_id
    assert sum(event.action == "entry" for event in session.events) == 1

    resumed = PaperSession(create_strategy("playbook3535"), broker=broker)
    resumed.restore_state(session.state_dict())
    assert resumed.pending_entry.report.broker_order_id == order_id


def test_sugra_vix_from_index_quote():
    routes = _sugra_ok_routes()
    routes["/api/v2/quotes/%5EVIX/price"] = (
        200,
        {"data": {"regularMarketPrice": 17.2}, "meta": {"data_time": "2026-12-30T14:59:00Z"}},
    )
    assert _sugra(routes).get_snapshot("ABC", NOW).regime.vix_level == Decimal("17.2")


def test_sugra_doctor_names_the_received_vix_fields():
    routes = _sugra_ok_routes()
    routes["/api/v1/cboe/volatility"] = (
        200,
        {"data": {"indices": [{"symbol": "VIX", "quote_now": 18}]}, "meta": {}},
    )
    probes = {probe.name: probe for probe in _sugra(routes).probe("ABC")}
    assert probes["options chain"].ok
    assert "quote_now" in probes["volatility index (VIX)"].detail


def test_sugra_stale_copy_is_refused():
    routes = _sugra_ok_routes()
    routes["/api/v2/quotes/ABC/price"] = (
        200,
        {"data": {"regularMarketPrice": 100}, "meta": {"stale": True}},
    )
    with pytest.raises(SourceUnavailableError) as info:
        _sugra(routes).get_snapshot("ABC", NOW)
    assert info.value.reason == "sugra_stale"


def test_invalid_vendor_values_rotate_to_the_next_source():
    class Broken:
        def get_snapshot(self, symbol, as_of):
            return OptionQuote.model_validate({})  # raises pydantic ValidationError

    class Good:
        def get_snapshot(self, symbol, as_of):
            return make_demo_snapshots()[0]

    adapter = FailoverMarketDataAdapter([("sugra", Broken()), ("yahoo", Good())])
    assert adapter.get_snapshot("ABC", NOW + timedelta(days=1)) is not None


def test_blank_env_values_count_as_unset(monkeypatch):
    monkeypatch.setenv("OPTINSHANDEL_RISK_MAX_TRADE_RISK_AMOUNT", "")
    assert Settings(_env_file=None).risk_max_trade_risk_amount is None


def test_stale_quote_only_blocks_traded_legs():
    session = PaperSession(create_strategy("playbook3535"))
    snapshot = make_demo_snapshots()[0]
    untraded = snapshot.quotes[0].model_copy(
        update={"option_symbol": "ILLIQUID", "as_of": snapshot.as_of - timedelta(days=2)}
    )
    snapshot = snapshot.model_copy(update={"quotes": [*snapshot.quotes, untraded]})
    assert "STALE_QUOTE" not in session.step(snapshot).risk_codes
    assert session.open_position is not None
