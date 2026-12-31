"""Explicit, fail-closed market-data adapter selection."""
from __future__ import annotations

from app.config import Settings
from app.data_layer.base import MarketDataAdapter
from app.data_layer.massive import MassiveMarketDataAdapter
from app.data_layer.mock import MockMarketDataAdapter
from app.schemas import MarketSnapshot
from app.vendor_transport import HttpTransport

# Legacy name of the same vendor (Polygon.io was renamed to Massive); still accepted.
LEGACY_MASSIVE_NAMES = frozenset({"polygon"})


class AdapterNotConfigured(RuntimeError):
    pass


class UnconfiguredMarketDataAdapter:
    def __init__(self, name: str, hint: str | None = None):
        self.name = name
        self.hint = hint

    def get_snapshot(self, symbol: str, as_of):
        message = (
            f"Market-data adapter '{self.name}' is not available. "
            "Select 'mock' or 'massive' (--feed massive / OPTINSHANDEL_DATA_ADAPTER=massive)."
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

    ``massive`` (früher ``polygon``) requires ``MASSIVE_API_KEY`` (or the legacy
    ``POLYGON_API_KEY``) in the environment / ``.env``; without a key the factory
    returns a fail-closed :class:`UnconfiguredMarketDataAdapter` that names the
    variable to set. All other vendor names remain reserved extension points.
    """
    normalized = name.strip().lower()
    if normalized == "mock":
        return MockMarketDataAdapter(snapshots)
    if normalized == "massive" or normalized in LEGACY_MASSIVE_NAMES:
        config = settings or Settings()
        api_key = config.massive_api_key_value()
        if not api_key:
            return UnconfiguredMarketDataAdapter(
                name,
                hint=(
                    "Massive needs an API key: set MASSIVE_API_KEY in .env "
                    "(früher POLYGON_API_KEY; the old name is still read)."
                ),
            )
        return MassiveMarketDataAdapter(
            api_key,
            transport=transport,
            base_url=config.massive_base_url,
            timeout=config.vendor_timeout_seconds,
            max_retries=config.vendor_max_retries,
        )
    return UnconfiguredMarketDataAdapter(name)


IMPLEMENTED_MARKET_DATA_ADAPTERS = ("mock", "massive")

SUPPORTED_EXTENSION_POINTS = (
    "flashalpha",
    "orats",
    "thetadata",
    "cboe",
)
