"""Alert sinks for logs and explicitly configured webhooks."""
from __future__ import annotations

import logging
import urllib.request
from typing import Protocol

from app.schemas import AuditEvent
from app.utils import json_dumps

logger = logging.getLogger(__name__)


class AlertSink(Protocol):
    def send(self, event: AuditEvent) -> None: ...


class LoggingAlertSink:
    def send(self, event: AuditEvent) -> None:
        logger.warning("audit_alert type=%s event_id=%s", event.event_type, event.event_id)


class WebhookAlertSink:
    def __init__(self, url: str, *, timeout_seconds: float = 5.0) -> None:
        if not url.startswith(("https://", "http://")):
            raise ValueError("Webhook URL must use http(s)")
        self.url = url
        self.timeout_seconds = timeout_seconds

    def send(self, event: AuditEvent) -> None:
        request = urllib.request.Request(
            self.url,
            data=json_dumps(event.model_dump(mode="json")).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(request, timeout=self.timeout_seconds) as response:
            if response.status >= 300:
                raise RuntimeError(f"Webhook returned HTTP {response.status}")


class AlertDispatcher:
    def __init__(self, sinks: list[AlertSink] | None = None) -> None:
        self.sinks = sinks or []

    def dispatch(self, event: AuditEvent) -> list[str]:
        errors: list[str] = []
        for sink in self.sinks:
            try:
                sink.send(event)
            except Exception as exc:  # alert failure must not alter an order result
                errors.append(f"{type(sink).__name__}: {type(exc).__name__}")
        return errors
