"""SQLite audit adapter; Postgres can implement the same AuditLog protocol."""
from __future__ import annotations

import json
import sqlite3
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


class SQLiteAuditLog:
    def __init__(self, path: str = "var/audit/events.sqlite3") -> None:
        if path != ":memory:":
            Path(path).parent.mkdir(parents=True, exist_ok=True)
        self._lock = RLock()
        self._connection = sqlite3.connect(path, check_same_thread=False)
        self._connection.execute(
            "CREATE TABLE IF NOT EXISTS audit_events ("
            "sequence INTEGER PRIMARY KEY AUTOINCREMENT, event_json TEXT NOT NULL, "
            "event_hash TEXT NOT NULL, previous_hash TEXT NOT NULL)"
        )
        self._connection.commit()

    def _rows(self) -> list[AuditEvent]:
        rows = self._connection.execute(
            "SELECT event_json FROM audit_events ORDER BY sequence"
        ).fetchall()
        return [AuditEvent.model_validate(json.loads(row[0])) for row in rows]

    def append_event(self, event: AuditEvent) -> AuditEvent:
        with self._lock:
            events = self._rows()
            if not verify_events(events):
                raise AuditIntegrityError("SQLite audit chain is not intact")
            previous = events[-1].event_hash if events and events[-1].event_hash else ZERO_HASH
            if event.previous_hash != previous or event.event_hash != event_digest(event):
                raise AuditIntegrityError("Invalid SQLite audit hash chain event")
            self._connection.execute(
                "INSERT INTO audit_events(event_json, event_hash, previous_hash) VALUES (?, ?, ?)",
                (json_dumps(event.model_dump(mode="json")), event.event_hash, event.previous_hash),
            )
            self._connection.commit()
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
            events = self._rows()
            previous = events[-1].event_hash if events and events[-1].event_hash else ZERO_HASH
            return self.append_event(
                prepare_event(
                    event_type=event_type,
                    payload=payload,
                    previous_hash=previous,
                    actor=actor,
                    intent_id=intent_id,
                    timestamp=timestamp,
                    event_id=event_id,
                )
            )

    def list_events(self) -> list[AuditEvent]:
        with self._lock:
            return self._rows()

    def verify(self) -> bool:
        with self._lock:
            return verify_events(self._rows())

    def close(self) -> None:
        self._connection.close()
