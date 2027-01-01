"""Which option expirations a source should download."""

from __future__ import annotations

from collections.abc import Collection, Sequence
from datetime import date


def select_expirations(
    available: Sequence[str],
    *,
    today: date,
    limit: int,
    target_dte: int | None = None,
    required: Collection[str] = (),
) -> list[str]:
    """``target_dte`` None: the nearest ``limit``. Otherwise the one closest to the target
    plus every ``required`` expiry (open positions must keep being marked)."""
    if target_dte is None:
        chosen = list(available[:limit])
    else:

        def distance(text: str) -> tuple[int, str]:
            try:
                return abs((date.fromisoformat(text) - today).days - target_dte), text
            except ValueError:
                return 10**9, text

        chosen = sorted(available, key=distance)[:1]
    return chosen + [item for item in available if item in required and item not in chosen]
