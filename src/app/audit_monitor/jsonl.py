"""Append-only JSONL audit storage with hash chaining and fsync."""
from __future__ import annotations

import json
import os
from pathlib import Path
from threading import RLock
from typing import Any

from app.audit_monitor.base import (
    ZERO_HASH,
    AuditIntegrityError,
    event_digest,
    prepare_event,
    verify_events,
)
from app.schemas import AuditEvent
from app.utils import json_dumps


class JsonlAuditLog:
    def __init__(self, path: str | Path, *, fsync: bool = True) -> None:
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.fsync = fsync
        self._lock = RLock()
        self._events: list[AuditEvent] = []
        if self.path.exists():
            with self.path.open("r", encoding="utf-8") as handle:
                for line_number, line in enumerate(handle, start=1):
                    if not line.strip():
                        continue
                    try:
                        self._events.append(AuditEvent.model_validate(json.loads(line)))
                    except Exception as exc:
                        raise AuditIntegrityError(f"Invalid audit event at line {line_number}") from exc
            if not self.verify():
                raise AuditIntegrityError("Audit hash chain verification failed")

    @property
    def _previous_hash(self) -> str:
        return self._events[-1].event_hash if self._events and self._events[-1].event_hash else ZERO_HASH

    def append_event(self, event: AuditEvent) -> AuditEvent:
        with self._lock:
            # O(1) linkage check instead of re-verifying the whole chain on every
            # append (O(n^2) over a session).  The in-memory chain was verified at
            # load time and every append extends it with a validated hash, so the
            # chain stays intact; use verify() for an explicit full-chain check.
            if event.previous_hash != self._previous_hash:
                raise AuditIntegrityError("Audit event previous_hash does not match chain tip")
            if event.event_hash != event_digest(event):
                raise AuditIntegrityError("Audit event hash is invalid")
            line = json_dumps(event.model_dump(mode="json")) + "\n"
            with self.path.open("a", encoding="utf-8") as handle:
                handle.write(line)
                handle.flush()
                if self.fsync:
                    os.fsync(handle.fileno())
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
