"""Explicit, fail-closed market-data adapter selection."""

from __future__ import annotations

from app.config import Settings
from app.data_layer.base import MarketDataAdapter, SourceUnavailableError
from app.data_layer.failover import FailoverMarketDataAdapter
from app.data_layer.massive import MassiveMarketDataAdapter
from app.data_layer.mock import MockMarketDataAdapter
from app.data_layer.sugra import SugraMarketDataAdapter
from app.data_layer.yahoo import YahooFinanceAdapter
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
    if normalized == "auto":
        return _auto_chain(settings or Settings(), transport)
    return UnconfiguredMarketDataAdapter(name)


KNOWN_PROVIDERS = ("massive", "sugra", "yahoo")


def _auto_chain(config: Settings, transport: HttpTransport | None) -> MarketDataAdapter:
    """Build the rotation from ``OPTINSHANDEL_DATA_PROVIDER_ORDER``.

    A provider without its key (or without its optional package) is recorded as
    ``not_configured`` and skipped; it is never called with a guessed credential.
    """
    order = [name.strip().lower() for name in config.data_provider_order.split(",") if name.strip()]
    unknown = [name for name in order if name not in KNOWN_PROVIDERS]
    if unknown:
        raise ValueError(f"Unknown data provider(s) in OPTINSHANDEL_DATA_PROVIDER_ORDER: {unknown}")
    providers: list[tuple[str, MarketDataAdapter]] = []
    not_configured: list[tuple[str, str]] = []
    for name in order:
        if name == "massive":
            key = config.massive_api_key_value()
            if key:
                providers.append(
                    (
                        name,
                        MassiveMarketDataAdapter(
                            key,
                            transport=transport,
                            base_url=config.massive_base_url,
                            timeout=config.vendor_timeout_seconds,
                            max_retries=config.vendor_max_retries,
                        ),
                    )
                )
            else:
                not_configured.append((name, "MASSIVE_API_KEY not set"))
        elif name == "sugra":
            key = config.sugra_api_key_value()
            if key:
                providers.append(
                    (
                        name,
                        SugraMarketDataAdapter(
                            key,
                            transport=transport,
                            base_url=config.sugra_base_url,
                            timeout=config.vendor_timeout_seconds,
                        ),
                    )
                )
            else:
                not_configured.append((name, "SUGRA_API_KEY not set"))
        else:  # yahoo
            try:
                providers.append((name, YahooFinanceAdapter()))
            except SourceUnavailableError as exc:
                not_configured.append((name, exc.reason))
    if not providers:
        return UnconfiguredMarketDataAdapter(
            "auto",
            hint="No data source is configured. "
            + "; ".join(f"{n}: {r}" for n, r in not_configured),
        )
    return FailoverMarketDataAdapter(
        providers,
        cooldown_seconds=config.provider_cooldown_seconds,
        not_configured=not_configured,
    )


IMPLEMENTED_MARKET_DATA_ADAPTERS = ("mock", "massive", "auto")

SUPPORTED_EXTENSION_POINTS = (
    "flashalpha",
    "orats",
    "thetadata",
    "cboe",
)
