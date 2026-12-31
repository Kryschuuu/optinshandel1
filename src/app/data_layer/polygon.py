"""Deprecated import path: Polygon.io was renamed to Massive.

Use :mod:`app.data_layer.massive`. The old names remain importable so existing
code and scripts keep working.
"""

from __future__ import annotations

from app.data_layer.massive import (  # noqa: F401
    ALLOWED_HOSTS,
    DEFAULT_BASE_URL,
    MassiveDataError,
    MassiveMarketDataAdapter,
)

PolygonDataError = MassiveDataError
PolygonMarketDataAdapter = MassiveMarketDataAdapter

__all__ = [
    "ALLOWED_HOSTS",
    "DEFAULT_BASE_URL",
    "MassiveDataError",
    "MassiveMarketDataAdapter",
    "PolygonDataError",
    "PolygonMarketDataAdapter",
]
