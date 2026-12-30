"""Manual, thread-safe global kill switch."""
from __future__ import annotations

from collections.abc import Callable
from datetime import datetime
from threading import RLock

from app.utils import utc_now


class KillSwitch:
    def __init__(self, clock: Callable[[], datetime] = utc_now) -> None:
        self.clock = clock
        self._lock = RLock()
        self._active = False
        self._reason: str | None = None
        self._actor: str | None = None
        self._activated_at: datetime | None = None

    @property
    def active(self) -> bool:
        with self._lock:
            return self._active

    def activate(self, reason: str, *, actor: str = "operator") -> dict:
        if not reason.strip():
            raise ValueError("Kill-switch reason cannot be empty")
        with self._lock:
            self._active = True
            self._reason = reason.strip()
            self._actor = actor
            self._activated_at = self.clock()
            return self.snapshot()

    def reset(self, *, actor: str = "operator", confirmation: str) -> dict:
        if confirmation != "MANUAL_RESET":
            raise PermissionError("Kill-switch reset requires confirmation=MANUAL_RESET")
        with self._lock:
            self._active = False
            self._reason = None
            self._actor = actor
            self._activated_at = None
            return self.snapshot()

    def restore(
        self,
        reason: str,
        *,
        actor: str = "state_restore",
        activated_at: datetime | None = None,
    ) -> dict:
        """Rehydrate a persisted active switch (state restore, not an operator action)."""
        if not reason.strip():
            raise ValueError("Kill-switch reason cannot be empty")
        with self._lock:
            self._active = True
            self._reason = reason.strip()
            self._actor = actor
            self._activated_at = activated_at or self.clock()
            return self.snapshot()

    def snapshot(self) -> dict:
        with self._lock:
            return {
                "active": self._active,
                "reason": self._reason,
                "actor": self._actor,
                "activated_at": self._activated_at.isoformat() if self._activated_at else None,
            }
