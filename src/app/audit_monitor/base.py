"""Hash-chained audit log contracts and shared event construction."""
from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any, Protocol

from app.schemas import AuditEvent
from app.utils import canonical_json, sha256_text, utc_now

ZERO_HASH = "0" * 64


class AuditIntegrityError(RuntimeError):
    pass


class AuditLog(Protocol):
    def append_event(self, event: AuditEvent) -> AuditEvent: ...

    def append(
        self,
        event_type: str,
        payload: dict[str, Any],
        *,
        actor: str = "system",
        intent_id: str | None = None,
        timestamp: datetime | None = None,
        event_id: str | None = None,
    ) -> AuditEvent: ...

    def list_events(self, limit: int | None = None) -> list[AuditEvent]:
        """Return events oldest-first; with ``limit`` only the newest ``limit``."""
        ...

    def count(self) -> int:
        """Number of stored events (cheap; used to cache full-chain verifications)."""
        ...

    def verify(self) -> bool: ...


def event_digest(event: AuditEvent) -> str:
    payload = event.model_dump(mode="json", exclude={"event_hash"})
    return sha256_text(canonical_json(payload))


def prepare_event(
    *,
    event_type: str,
    payload: dict[str, Any],
    previous_hash: str,
    actor: str = "system",
    intent_id: str | None = None,
    timestamp: datetime | None = None,
    event_id: str | None = None,
) -> AuditEvent:
    event = AuditEvent(
        event_id=event_id or uuid.uuid4().hex,
        event_type=event_type,
        timestamp=timestamp or utc_now(),
        actor=actor,
        intent_id=intent_id,
        payload=payload,
        previous_hash=previous_hash,
    )
    return event.model_copy(update={"event_hash": event_digest(event)})


def verify_events(events: list[AuditEvent]) -> bool:
    previous = ZERO_HASH
    try:
        for event in events:
            if event.previous_hash != previous or not event.event_hash:
                return False
            if event_digest(event) != event.event_hash:
                return False
            previous = event.event_hash
    except (TypeError, ValueError):
        return False
    return True
