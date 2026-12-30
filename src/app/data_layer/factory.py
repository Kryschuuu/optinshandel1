"""Explicit adapter selection; unknown vendors fail with an actionable error."""
from __future__ import annotations

from app.data_layer.base import MarketDataAdapter
from app.data_layer.mock import MockMarketDataAdapter
from app.schemas import MarketSnapshot


class AdapterNotConfigured(RuntimeError):
    pass


class UnconfiguredMarketDataAdapter:
    def __init__(self, name: str):
        self.name = name

    def get_snapshot(self, symbol: str, as_of):
        raise AdapterNotConfigured(
            f"Market-data adapter '{self.name}' is not implemented in alpha. "
            "Provide a MarketDataAdapter implementation or select 'mock'."
        )


def create_market_data_adapter(
    name: str, snapshots: list[MarketSnapshot] | None = None
) -> MarketDataAdapter:
    normalized = name.strip().lower()
    if normalized == "mock":
        return MockMarketDataAdapter(snapshots)
    # Vendor names are reserved extension points, not fake HTTP/SDK integrations.
    return UnconfiguredMarketDataAdapter(name)


SUPPORTED_EXTENSION_POINTS = (
    "flashalpha",
    "orats",
    "polygon",
    "thetadata",
    "cboe",
)
