"""Research agent: classify, orchestrate and propose JSON only."""
from __future__ import annotations

from typing import Any

from app.data_layer.regime import RegimeClassifier
from app.research_agent.guardrails import AntiOverfittingGuard
from app.research_agent.tools import ResearchTool
from app.schemas import RegimeClassificationRequest, StrategyContext
from app.strategies.base import Strategy, StrategyDecision
from app.utils import utc_now


class ResearchAgent:
    """An agent boundary with no broker or execution-engine dependency.

    Tool outputs are research data.  A proposal remains a StrategyDecision and
    must pass the deterministic RiskGate before any execution engine sees it.
    """

    def __init__(
        self,
        *,
        tools: dict[str, ResearchTool] | None = None,
        classifier: RegimeClassifier | None = None,
        guard: AntiOverfittingGuard | None = None,
    ) -> None:
        self.tools = tools or {}
        self.classifier = classifier or RegimeClassifier()
        self.guard = guard or AntiOverfittingGuard()

    def register_tool(self, tool: ResearchTool) -> None:
        self.tools[tool.name] = tool

    def classify_regime(self, request: RegimeClassificationRequest):
        return self.classifier.classify(
            symbol=request.symbol,
            as_of=request.as_of or utc_now(),
            vix_level=request.vix_level,
            iv_20d_hv_ratio=request.iv_20d_hv_ratio,
            tail_risk_score=request.tail_risk_score,
            red_day=request.red_day,
            source="research-agent",
        )

    def run_tool(self, name: str, payload: dict[str, Any]) -> dict[str, Any]:
        if name not in self.tools:
            raise KeyError(f"Research tool '{name}' is not registered")
        return self.tools[name].run(payload)

    def orchestrate_backtest(self, spec: dict[str, Any], tool_name: str = "backtest") -> dict[str, Any]:
        self.guard.ensure_valid(spec)
        result = self.run_tool(tool_name, spec)
        return {
            "status": "RESEARCH_COMPLETE",
            "tool": tool_name,
            "result": result,
            "order_router_called": False,
        }

    def propose_trade(self, strategy: Strategy, context: StrategyContext) -> StrategyDecision:
        decision = strategy.build_decision(context)
        if decision.intent is not None:
            decision.intent.agent_id = "research-agent-json-only"
        return decision
