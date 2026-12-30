"""Batch worker boundary for shadow research jobs."""
from __future__ import annotations

from app.backtest.models import ShadowReport
from app.backtest.shadow import ShadowRunner
from app.schemas import MarketSnapshot
from app.strategies.base import Strategy


class ShadowWorker:
    def __init__(self, strategy: Strategy, runner: ShadowRunner | None = None) -> None:
        self.strategy = strategy
        self.runner = runner or ShadowRunner(strategy)

    def run_batch(self, snapshots: list[MarketSnapshot]) -> ShadowReport:
        # This worker intentionally exposes shadow only; live execution is not a
        # queue/worker capability in alpha.
        return self.runner.run(snapshots)
