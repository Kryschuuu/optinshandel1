"""Explicit, fail-closed market-data adapter selection."""
from __future__ import annotations

from app.config import Settings
from app.data_layer.base import MarketDataAdapter
from app.data_layer.mock import MockMarketDataAdapter
from app.data_layer.polygon import PolygonMarketDataAdapter
from app.schemas import MarketSnapshot
from app.vendor_transport import HttpTransport


class AdapterNotConfigured(RuntimeError):
    pass


class UnconfiguredMarketDataAdapter:
    def __init__(self, name: str, hint: str | None = None):
        self.name = name
        self.hint = hint

    def get_snapshot(self, symbol: str, as_of):
        message = (
            f"Market-data adapter '{self.name}' is not usable in alpha. "
            "Provide a MarketDataAdapter implementation or select 'mock'."
        )
        if self.hint:
            message += " " + self.hint
        raise AdapterNotConfigured(message)


def create_market_data_adapter(
    name: str,
    snapshots: list[MarketSnapshot] | None = None,
    *,
    settings: Settings | None = None,
    transport: HttpTransport | None = None,
) -> MarketDataAdapter:
    """Select a data adapter by explicit name.

    ``polygon`` requires ``POLYGON_API_KEY`` (or ``OPTINSHANDEL_POLYGON_API_KEY``)
    in the environment / secret manager; without a key the factory returns a
    fail-closed :class:`UnconfiguredMarketDataAdapter` with an actionable error.
    All other vendor names remain reserved extension points.
    """
    normalized = name.strip().lower()
    if normalized == "mock":
        return MockMarketDataAdapter(snapshots)
    if normalized == "polygon":
        config = settings or Settings()
        api_key = config.polygon_api_key_value()
        if not api_key:
            return UnconfiguredMarketDataAdapter(
                name,
                hint="Set POLYGON_API_KEY in the deployment secret manager to enable the Polygon adapter.",
            )
        return PolygonMarketDataAdapter(
            api_key,
            transport=transport,
            base_url=config.polygon_base_url,
            timeout=config.vendor_timeout_seconds,
            max_retries=config.vendor_max_retries,
        )
    return UnconfiguredMarketDataAdapter(name)


IMPLEMENTED_MARKET_DATA_ADAPTERS = ("mock", "polygon")

SUPPORTED_EXTENSION_POINTS = (
    "flashalpha",
    "orats",
    "polygon",
    "thetadata",
    "cboe",
)
