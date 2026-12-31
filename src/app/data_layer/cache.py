"""Thread-safe point-in-time cache with lookahead protection."""

from __future__ import annotations

from datetime import datetime
from threading import RLock

from app.schemas import DataQuality, MarketSnapshot


class SnapshotNotFoundError(LookupError):
    pass


class PointInTimeCache:
    def __init__(self) -> None:
        self._snapshots: dict[str, list[MarketSnapshot]] = {}
        self._lock = RLock()

    def put(self, snapshot: MarketSnapshot) -> None:
        with self._lock:
            self._snapshots.setdefault(snapshot.symbol.upper(), []).append(snapshot)
            self._snapshots[snapshot.symbol.upper()].sort(key=lambda item: item.as_of)

    def get(self, symbol: str, as_of: datetime, *, required: bool = True) -> MarketSnapshot | None:
        """Return a deep copy containing no quote/regime timestamp after as_of.

        If a selected bundle contains future nested data, it is marked INCOMPLETE
        rather than silently presenting it as a complete point-in-time snapshot.
        """
        with self._lock:
            candidates = [
                item
                for item in self._snapshots.get(symbol.upper(), [])
                if item.as_of <= as_of and item.regime.as_of <= as_of
            ]
            if not candidates:
                if required:
                    raise SnapshotNotFoundError(
                        f"No point-in-time snapshot for {symbol} at {as_of}"
                    )
                return None
            selected = candidates[-1]
            result = selected.model_copy(deep=True)
            original_quote_count = len(result.quotes)
            result.quotes = [quote for quote in result.quotes if quote.as_of <= as_of]
            if len(result.quotes) != original_quote_count:
                result.data_quality = DataQuality.INCOMPLETE
            if result.as_of > as_of or result.regime.as_of > as_of:
                result.data_quality = DataQuality.INCOMPLETE
            return result

    def clear(self) -> None:
        with self._lock:
            self._snapshots.clear()
