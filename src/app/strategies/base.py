"""Strategy interface and deterministic build result."""
from __future__ import annotations

from typing import Any, Protocol

from pydantic import BaseModel, ConfigDict, Field

from app.schemas import StrategyContext, TradeIntent


class StrategyDecision(BaseModel):
    model_config = ConfigDict(extra="forbid")

    strategy: str
    intent: TradeIntent | None = None
    reason: str = "OK"
    checks: dict[str, Any] = Field(default_factory=dict)


class Strategy(Protocol):
    name: str

    def build_decision(self, context: StrategyContext) -> StrategyDecision: ...

    def build_intent(self, context: StrategyContext) -> TradeIntent | None:
        return self.build_decision(context).intent
