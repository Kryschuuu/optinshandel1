"""Deterministic sandbox market-data adapter."""

from __future__ import annotations

from datetime import datetime

from app.data_layer.cache import PointInTimeCache
from app.schemas import EarningsEvent, MarketRegime, MarketSnapshot, OptionQuote


class MockMarketDataAdapter:
    """An in-memory adapter useful for tests, shadow runs and local demos.

    It never invents a quote when no snapshot exists; callers receive None and
    downstream risk policy fails closed.
    """

    def __init__(self, snapshots: list[MarketSnapshot] | None = None) -> None:
        self.cache = PointInTimeCache()
        for snapshot in snapshots or []:
            self.cache.put(snapshot)

    def add_snapshot(self, snapshot: MarketSnapshot) -> None:
        self.cache.put(snapshot)

    def get_snapshot(self, symbol: str, as_of: datetime) -> MarketSnapshot | None:
        return self.cache.get(symbol, as_of, required=False)

    def get_regime(self, symbol: str, as_of: datetime) -> MarketRegime | None:
        snapshot = self.get_snapshot(symbol, as_of)
        return snapshot.regime if snapshot else None

    def get_option_quotes(self, symbol: str, as_of: datetime) -> list[OptionQuote]:
        snapshot = self.get_snapshot(symbol, as_of)
        return snapshot.quotes if snapshot else []

    def get_earnings_events(self, symbol: str, as_of: datetime) -> list[EarningsEvent]:
        snapshot = self.get_snapshot(symbol, as_of)
        return snapshot.earnings_events if snapshot else []
