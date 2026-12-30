"""Explicit, paper-safe broker adapter selection."""
from __future__ import annotations

from app.config import Settings
from app.execution_engine.alpaca_paper import AlpacaPaperBrokerAdapter
from app.execution_engine.broker import BrokerAdapter, SandboxBrokerAdapter
from app.vendor_transport import HttpTransport


class BrokerNotConfigured(RuntimeError):
    pass


def create_broker_adapter(
    name: str | None = None,
    settings: Settings | None = None,
    *,
    transport: HttpTransport | None = None,
) -> BrokerAdapter:
    """Select a broker adapter by name; ``sandbox``/``mock`` remains the default.

    ``alpaca`` (alias ``alpaca_paper``) requires paper credentials in the
    environment.  Live brokers are intentionally not implemented; the
    TINY_LIVE/LIVE gates in :class:`~app.execution_engine.engine.ExecutionEngine`
    are untouched.
    """
    config = settings or Settings()
    normalized = (name or config.broker_adapter or "sandbox").strip().lower()
    if normalized in {"sandbox", "mock"}:
        return SandboxBrokerAdapter()
    if normalized in {"alpaca", "alpaca_paper"}:
        key = config.alpaca_paper_api_key_value()
        secret = config.alpaca_paper_api_secret_value()
        if not key or not secret:
            raise BrokerNotConfigured(
                "Broker adapter 'alpaca' requires ALPACA_PAPER_API_KEY and "
                "ALPACA_PAPER_API_SECRET from the deployment secret manager."
            )
        return AlpacaPaperBrokerAdapter(
            key,
            secret,
            base_url=config.alpaca_paper_base_url,
            transport=transport,
            timeout=config.vendor_timeout_seconds,
            max_retries=config.vendor_max_retries,
        )
    raise BrokerNotConfigured(
        f"Broker adapter '{name}' is not implemented in alpha. "
        "Select 'sandbox' (default) or 'alpaca' for Alpaca Paper."
    )


IMPLEMENTED_BROKER_ADAPTERS = ("sandbox", "alpaca")
