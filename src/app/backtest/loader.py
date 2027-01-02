from __future__ import annotations

import json
from pathlib import Path

from pydantic import ValidationError

from app.schemas import MarketSnapshot


def load_snapshots(path: str | Path) -> list[MarketSnapshot]:
    file_path = Path(path)
    if not file_path.is_file():
        raise FileNotFoundError(
            f"Snapshot file not found: {file_path} — erzeuge/importiere die Daten zuerst "
            "(z. B. python scripts/fetch_alpaca_history.py --out <dir> oder "
            "python scripts/backtest_2y.py --save-data)"
        )
    try:
        with file_path.open("r", encoding="utf-8") as handle:
            payload = json.load(handle)
    except json.JSONDecodeError as exc:
        raise ValueError(f"Snapshot file is not valid JSON: {file_path} ({exc})") from exc
    if isinstance(payload, dict):
        payload = payload.get("snapshots", [])
    if not isinstance(payload, list):
        raise ValueError("Snapshot file must contain a list or {'snapshots': [...]}")
    try:
        return [MarketSnapshot.model_validate(item) for item in payload]
    except ValidationError as exc:
        raise ValueError(f"Snapshot file failed validation: {file_path} ({exc})") from exc
