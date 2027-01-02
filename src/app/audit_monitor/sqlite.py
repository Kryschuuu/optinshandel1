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

    def _tip_hash(self) -> str:
        """O(1) chain-tip lookup instead of loading and verifying every row."""
        row = self._connection.execute(
            "SELECT event_hash FROM audit_events ORDER BY sequence DESC LIMIT 1"
        ).fetchone()
        return row[0] if row and row[0] else ZERO_HASH

    def append_event(self, event: AuditEvent) -> AuditEvent:
        with self._lock:
            # O(1) linkage check: the on-disk chain was verified when it was
            # written by this adapter and each append validates linkage + hash;
            # re-verifying every stored event per append is O(n^2).
            previous = self._tip_hash()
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
            return self.append_event(
                prepare_event(
                    event_type=event_type,
                    payload=payload,
                    previous_hash=self._tip_hash(),
                    actor=actor,
                    intent_id=intent_id,
                    timestamp=timestamp,
                    event_id=event_id,
                )
            )

    def list_events(self, limit: int | None = None) -> list[AuditEvent]:
        with self._lock:
            if limit is None:
                return self._rows()
            rows = self._connection.execute(
                "SELECT event_json FROM audit_events ORDER BY sequence DESC LIMIT ?",
                (max(1, int(limit)),),
            ).fetchall()
            return [AuditEvent.model_validate(json.loads(row[0])) for row in reversed(rows)]

    def count(self) -> int:
        with self._lock:
            return self._connection.execute(
                "SELECT COUNT(*) FROM audit_events"
            ).fetchone()[0]

    def verify(self) -> bool:
        with self._lock:
            return verify_events(self._rows())

    def close(self) -> None:
        self._connection.close()
