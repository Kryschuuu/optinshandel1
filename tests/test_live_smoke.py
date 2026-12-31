"""Opt-in, READ-ONLY live smoke tests against real vendor endpoints.

These tests never run in CI or in the default `pytest` invocation.  They run only
when BOTH are set in the local environment:

* ``OPTINSHANDEL_LIVE_SMOKE=1`` (explicit opt-in), and
* the vendor key (``MASSIVE_API_KEY``, or legacy ``POLYGON_API_KEY``; and
  ``ALPACA_PAPER_API_KEY`` + ``ALPACA_PAPER_API_SECRET`` for the broker test).

They perform only GET-style reads (market data, an order lookup for a
non-existent client id).  No order is ever submitted, replaced or cancelled.
Keys are read from the environment only and never printed.
"""

from __future__ import annotations

import os
from datetime import UTC, datetime

import pytest

from app.config import Settings

LIVE = os.environ.get("OPTINSHANDEL_LIVE_SMOKE") == "1"


@pytest.mark.skipif(
    not (LIVE and (os.environ.get("MASSIVE_API_KEY") or os.environ.get("POLYGON_API_KEY"))),
    reason="live smoke disabled: set OPTINSHANDEL_LIVE_SMOKE=1 and MASSIVE_API_KEY",
)
def test_live_smoke_massive_read_only_snapshot():
    from app.data_layer import MassiveMarketDataAdapter, create_market_data_adapter

    adapter = create_market_data_adapter("massive", settings=Settings())
    assert isinstance(adapter, MassiveMarketDataAdapter)
    as_of = datetime.now(UTC)
    snapshot = adapter.get_snapshot("SPY", as_of)
    # Outside market hours Massive may return no quote at/before as_of; that is
    # a correct fail-closed outcome, not an error.  If data is returned it must
    # respect point-in-time rules.
    if snapshot is not None:
        assert snapshot.as_of <= as_of
        assert all(quote.as_of <= as_of for quote in snapshot.quotes)
        assert all(quote.bid <= quote.ask for quote in snapshot.quotes)


@pytest.mark.skipif(
    not (
        LIVE
        and os.environ.get("ALPACA_PAPER_API_KEY")
        and os.environ.get("ALPACA_PAPER_API_SECRET")
    ),
    reason="live smoke disabled: set OPTINSHANDEL_LIVE_SMOKE=1 and ALPACA_PAPER_* keys",
)
def test_live_smoke_alpaca_paper_auth_read_only():
    from app.execution_engine import AlpacaPaperBrokerAdapter

    adapter = AlpacaPaperBrokerAdapter(
        os.environ["ALPACA_PAPER_API_KEY"],
        os.environ["ALPACA_PAPER_API_SECRET"],
    )
    # A lookup for a client id that was never submitted: 404 -> None proves that
    # the paper credentials authenticate, without placing or touching any order.
    assert adapter._get_by_client_id("opt1-smoke-never-submitted") is None
