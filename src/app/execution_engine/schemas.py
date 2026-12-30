from __future__ import annotations

from pydantic import Field

from app.schemas import AppModel, ExecutionStatus, Fill


class BrokerOrderResult(AppModel):
    order_id: str
    status: ExecutionStatus
    fills: list[Fill] = Field(default_factory=list)
    error: str | None = None
