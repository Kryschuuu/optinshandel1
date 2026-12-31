"""Market-data adapter contracts.

No vendor SDK is called implicitly.  A production adapter must implement this
protocol, preserve point-in-time semantics and be configured explicitly.
"""

from __future__ import annotations

from datetime import datetime
from typing import Protocol

from app.schemas import EarningsEvent, MarketRegime, MarketSnapshot, OptionQuote


class MarketDataAdapter(Protocol):
    def get_snapshot(self, symbol: str, as_of: datetime) -> MarketSnapshot | None:
        """Return the newest snapshot not newer than as_of, or None."""


class PointInTimeMarketDataAdapter(MarketDataAdapter, Protocol):
    def get_regime(self, symbol: str, as_of: datetime) -> MarketRegime | None: ...

    def get_option_quotes(self, symbol: str, as_of: datetime) -> list[OptionQuote]: ...

    def get_earnings_events(self, symbol: str, as_of: datetime) -> list[EarningsEvent]: ...


class SourceUnavailableError(RuntimeError):
    """A data source cannot serve this request right now (entitlement, auth, rate limit,
    transport, unsupported request or unrecognised vendor schema).

    The failover adapter treats this as "try the next source". ``reason`` is a short,
    secret-free machine code that is recorded in the rotation diagnostics.
    """

    def __init__(self, message: str, reason: str) -> None:
        self.reason = reason
        super().__init__(message)
