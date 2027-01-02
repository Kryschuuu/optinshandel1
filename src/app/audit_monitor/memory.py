"""In-memory audit log for tests and embedded sandbox use."""
from __future__ import annotations

from threading import RLock
from typing import Any

from app.audit_monitor.base import ZERO_HASH, prepare_event, verify_events
from app.schemas import AuditEvent


class MemoryAuditLog:
    def __init__(self) -> None:
        self._events: list[AuditEvent] = []
        self._lock = RLock()

    @property
    def _previous_hash(self) -> str:
        return self._events[-1].event_hash if self._events and self._events[-1].event_hash else ZERO_HASH

    def append_event(self, event: AuditEvent) -> AuditEvent:
        # Reuse the same validation rules without touching a file.
        from app.audit_monitor.base import event_digest

        with self._lock:
            if not verify_events(self._events):
                raise ValueError("Audit chain is not intact")
            if event.previous_hash != self._previous_hash or event.event_hash != event_digest(event):
                raise ValueError("Invalid audit hash chain event")
            self._events.append(event)
            return event

    def append(
        self,
        event_type: str,
        payload: dict[str, Any],
        *,
        actor: str = "system",
        intent_id: str | None = None,
        timestamp=None,
        event_id: str | None = None,
    ) -> AuditEvent:
        with self._lock:
            return self.append_event(
                prepare_event(
                    event_type=event_type,
                    payload=payload,
                    previous_hash=self._previous_hash,
                    actor=actor,
                    intent_id=intent_id,
                    timestamp=timestamp,
                    event_id=event_id,
                )
            )

    def list_events(self, limit: int | None = None) -> list[AuditEvent]:
        with self._lock:
            events = self._events if limit is None else self._events[-max(1, limit) :]
            return [event.model_copy(deep=True) for event in events]

    def count(self) -> int:
        with self._lock:
            return len(self._events)

    def verify(self) -> bool:
        with self._lock:
            return verify_events(self._events)
