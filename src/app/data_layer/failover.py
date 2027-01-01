"""Source rotation: try the configured market-data sources in order, per request.

Order is configured with ``OPTINSHANDEL_DATA_PROVIDER_ORDER`` (default ``massive,sugra,yahoo``).
Rules, all deliberate:

* **One source per snapshot.** A snapshot is served entirely by the first source that
  succeeds. Underlying, options and VIX are never mixed from different vendors.
* **Rotate on source problems**: entitlement (403), auth (401), rate limit (429), server
  or transport errors, unrecognised schema, empty chains. Any exception except ``ValueError``
  (a caller error such as an invalid symbol or a naive ``as_of``) rotates.
* **No rotation on "no data"**: a source returning ``None`` ends the request. Falling through
  on ``None`` could pull a newer snapshot from another vendor and break point-in-time order.
* **Cooldown.** A failed source is skipped for ``cooldown_seconds``. This protects quotas
  (e.g. a free key with 50 requests/day) from being spent on a source that just refused.
* **Visible.** ``last_diagnostics`` records which source served the request and why the
  earlier ones were skipped. Reasons are short codes, never vendor payloads or keys.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

from pydantic import ValidationError

from app.data_layer.base import MarketDataAdapter, SourceUnavailableError
from app.schemas import MarketSnapshot
from app.utils import utc_now

DEFAULT_COOLDOWN_SECONDS = 300.0


@dataclass(frozen=True)
class SourceAttempt:
    provider: str
    outcome: str  # "served" | "failed" | "cooldown"
    reason: str | None = None

    def as_dict(self) -> dict[str, str | None]:
        return {"provider": self.provider, "outcome": self.outcome, "reason": self.reason}


class DataRotationExhausted(SourceUnavailableError):
    """Every configured source failed or is cooling down for this request."""


def _reason_of(exc: BaseException) -> str:
    reason = getattr(exc, "reason", None)
    if isinstance(reason, str) and reason:
        return reason
    return type(exc).__name__


class FailoverMarketDataAdapter:
    """Ordered rotation over ``MarketDataAdapter`` sources (``MarketDataAdapter`` itself)."""

    source = "auto"

    def __init__(
        self,
        providers: Sequence[tuple[str, MarketDataAdapter]],
        *,
        cooldown_seconds: float = DEFAULT_COOLDOWN_SECONDS,
        clock: Callable[[], datetime] = utc_now,
        not_configured: Sequence[tuple[str, str]] = (),
    ) -> None:
        if not providers:
            raise ValueError("at least one market-data provider is required")
        self._providers = list(providers)
        self._cooldown = cooldown_seconds
        self._clock = clock
        self._not_configured = list(not_configured)
        self._cooldown_until: dict[str, datetime] = {}
        self.last_diagnostics: dict[str, Any] = {}

    @property
    def order(self) -> list[str]:
        return [name for name, _ in self._providers]

    def configure_chain(self, *, target_dte: int | None, required: set[str]) -> None:
        """Pass the expiry selection on to every source that supports it."""
        for _name, provider in self._providers:
            if hasattr(provider, "target_dte"):
                provider.target_dte = target_dte
                provider.required_expirations = set(required)

    def get_snapshot(self, symbol: str, as_of: datetime) -> MarketSnapshot | None:
        attempts: list[SourceAttempt] = []
        now = self._clock()
        for name, adapter in self._providers:
            until = self._cooldown_until.get(name)
            if until is not None and now < until:
                attempts.append(SourceAttempt(name, "cooldown", "recently failed"))
                continue
            try:
                snapshot = adapter.get_snapshot(symbol, as_of)
            except ValidationError:
                # A ValueError subclass, but it means the *vendor* sent out-of-range data.
                attempts.append(SourceAttempt(name, "failed", "invalid_vendor_data"))
                self._cooldown_until[name] = now + timedelta(seconds=self._cooldown)
                continue
            except ValueError:
                raise  # caller error: the same request would fail everywhere
            except Exception as exc:  # noqa: BLE001 - every source problem rotates
                reason = _reason_of(exc)
                attempts.append(SourceAttempt(name, "failed", reason))
                self._cooldown_until[name] = now + timedelta(seconds=self._cooldown)
                continue
            if snapshot is None:
                attempts.append(SourceAttempt(name, "no_data"))
                self._record(None, attempts)
                return None
            attempts.append(SourceAttempt(name, "served"))
            self._record(name, attempts)
            return snapshot

        self._record(None, attempts)
        summary = (
            "; ".join(f"{a.provider}={a.reason or a.outcome}" for a in attempts)
            or "no source configured"
        )
        raise DataRotationExhausted(
            f"Keine Datenquelle konnte {symbol} liefern ({summary}).",
            reason="all_sources_failed",
        )

    def _record(self, served_by: str | None, attempts: list[SourceAttempt]) -> None:
        self.last_diagnostics = {
            "served_by": served_by,
            "attempts": [a.as_dict() for a in attempts],
            "not_configured": [{"provider": n, "reason": r} for n, r in self._not_configured],
        }
