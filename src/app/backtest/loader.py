from __future__ import annotations

import json
from pathlib import Path

from app.schemas import MarketSnapshot


def load_snapshots(path: str | Path) -> list[MarketSnapshot]:
    with Path(path).open("r", encoding="utf-8") as handle:
        payload = json.load(handle)
    if isinstance(payload, dict):
        payload = payload.get("snapshots", [])
    if not isinstance(payload, list):
        raise ValueError("Snapshot file must contain a list or {'snapshots': [...]}")
    return [MarketSnapshot.model_validate(item) for item in payload]
