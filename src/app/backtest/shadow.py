"""Shadow runner: evaluate and audit intents without calling a broker."""
from __future__ import annotations

from decimal import Decimal

from app.backtest.models import ShadowRecord, ShadowReport
from app.config import Settings
from app.execution_engine import ExecutionEngine
from app.risk_gate import RiskGate
from app.schemas import AccountState, ExecutionMode, MarketSnapshot, StrategyContext
from app.strategies.base import Strategy


class ShadowRunner:
    def __init__(
        self,
        strategy: Strategy,
        *,
        risk_gate: RiskGate | None = None,
        execution_engine: ExecutionEngine | None = None,
    ) -> None:
        self.strategy = strategy
        self.risk_gate = risk_gate or RiskGate()
        self.execution_engine = execution_engine or ExecutionEngine(
            Settings(execution_mode=ExecutionMode.SHADOW_PAPER), risk_gate=self.risk_gate
        )

    def run(
        self,
        snapshots: list[MarketSnapshot],
        *,
        initial_equity: Decimal = Decimal("100000"),
        account_id: str = "shadow",
        risk_budget: Decimal = Decimal("1000"),
        base_quantity: Decimal = Decimal("1"),
    ) -> ShadowReport:
        records: list[ShadowRecord] = []
        for snapshot in sorted(snapshots, key=lambda item: item.as_of):
            account = AccountState(
                account_id=account_id,
                equity=initial_equity,
                cash=initial_equity,
                working_capital=initial_equity,
                day_start_equity=initial_equity,
                peak_equity=initial_equity,
                as_of=snapshot.as_of,
                data_quality=snapshot.data_quality,
            )
            context = StrategyContext(
                account=account,
                regime=snapshot.regime,
                quotes=snapshot.quotes,
                earnings_events=snapshot.earnings_events,
                as_of=snapshot.as_of,
                data_quality=snapshot.data_quality,
                risk_budget=risk_budget,
                base_quantity=base_quantity,
            )
            strategy_decision = self.strategy.build_decision(context)
            risk_decision = None
            report = None
            if strategy_decision.intent is not None:
                risk_decision = self.risk_gate.evaluate(strategy_decision.intent, context)
                report = self.execution_engine.execute(
                    strategy_decision.intent, context, mode=ExecutionMode.SHADOW_PAPER
                )
            records.append(
                ShadowRecord(
                    timestamp=snapshot.as_of,
                    strategy_decision=strategy_decision,
                    risk_decision=risk_decision,
                    execution_report=report,
                )
            )
        return ShadowReport(
            strategy=self.strategy.name,
            snapshots=len(records),
            records=records,
            metadata={"broker_called": False, "mode": ExecutionMode.SHADOW_PAPER.value},
        )
