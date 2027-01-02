"""Small, dependency-free helpers shared by the application."""
from __future__ import annotations

import json
import os
from datetime import UTC, date, datetime
from decimal import Decimal
from enum import Enum
from pathlib import Path
from typing import Any

from pydantic import BaseModel


def utc_now() -> datetime:
    return datetime.now(UTC)


def as_utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        raise ValueError("datetimes must include a timezone")
    return value.astimezone(UTC)


def json_default(value: Any) -> Any:
    if isinstance(value, BaseModel):
        return value.model_dump(mode="json")
    if isinstance(value, Decimal):
        return str(value)
    if isinstance(value, (datetime, date)):
        return value.isoformat()
    if isinstance(value, Enum):
        return value.value
    if isinstance(value, set):
        return sorted(value)
    raise TypeError(f"Object of type {type(value).__name__} is not JSON serializable")


def json_dumps(value: Any, *, sort_keys: bool = False) -> str:
    return json.dumps(value, default=json_default, sort_keys=sort_keys, separators=(",", ":"))


def canonical_json(value: Any) -> str:
    return json_dumps(value, sort_keys=True)


def sha256_text(value: str) -> str:
    import hashlib

    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def decimal_floor(value: Decimal, quantum: Decimal = Decimal("1")) -> Decimal:
    """Floor a Decimal without converting money through binary floats."""
    return (value / quantum).to_integral_value(rounding="ROUND_FLOOR") * quantum


def write_private_text(path: str | Path, text: str) -> Path:
    """Atomically write an operator-local file with ``0600`` permissions.

    Used for paper state, bot status, kill-switch and journal files: they hold
    account, trade and note data and must not be readable by other local users
    (umask-dependent ``0644`` was the previous behaviour).  The temp file is
    created with the restrictive mode, then atomically moved into place; the
    final ``chmod`` also tightens pre-existing files written by older versions.
    """
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    temporary = target.with_name(target.name + ".tmp")
    descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
        handle.write(text)
    os.replace(temporary, target)
    os.chmod(target, 0o600)
    return target
