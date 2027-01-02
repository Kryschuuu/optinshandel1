"""Chronological out-of-sample splits and transparent trade-outcome stress tests."""
from __future__ import annotations

from datetime import datetime, timedelta
from decimal import Decimal

from app.backtest.engine import BacktestEngine
from app.backtest.models import BacktestResult, EquityPoint
from app.risk_gate import RiskGate
from app.schemas import MarketSnapshot
from app.strategies.base import Strategy


class BacktestSuite:
    def __init__(
        self,
        strategy: Strategy,
        *,
        risk_gate: RiskGate | None = None,
        slippage_bps: Decimal = Decimal("0"),
        fee_per_leg: Decimal = Decimal("0"),
        exit_policy: str = "next_quote",
        stop_loss_pct: Decimal = Decimal("1"),
        close_at_expiry_dte: int = 0,
        max_holding_bars: int | None = None,
    ) -> None:
        self.strategy = strategy
        self.risk_gate = risk_gate or RiskGate()
        self.slippage_bps = slippage_bps
        self.fee_per_leg = fee_per_leg
        self.exit_policy = exit_policy
        self.stop_loss_pct = stop_loss_pct
        self.close_at_expiry_dte = close_at_expiry_dte
        self.max_holding_bars = max_holding_bars

    def _engine(self) -> BacktestEngine:
        return BacktestEngine(
            self.strategy,
            risk_gate=self.risk_gate,
            slippage_bps=self.slippage_bps,
            fee_per_leg=self.fee_per_leg,
            exit_policy=self.exit_policy,
            stop_loss_pct=self.stop_loss_pct,
            close_at_expiry_dte=self.close_at_expiry_dte,
            max_holding_bars=self.max_holding_bars,
        )

    def run(self, snapshots: list[MarketSnapshot], **run_kwargs) -> BacktestResult:
        return self._engine().run(snapshots, **run_kwargs)

    def run_split(
        self,
        snapshots: list[MarketSnapshot],
        *,
        train_end: datetime,
        test_start: datetime | None = None,
        allow_empty: bool = False,
        **run_kwargs,
    ) -> dict[str, BacktestResult | dict]:
        """Run disjoint chronological train and test sets with independent equity.

        With ``allow_empty`` a missing partition yields an empty result instead of
        an error, so short data sets (e.g. a few months of imported history) can
        still report the partition they do cover.
        """
        test_start = test_start or train_end + timedelta(microseconds=1)
        if test_start <= train_end:
            raise ValueError("test_start must be after train_end")
        ordered = sorted(snapshots, key=lambda item: item.as_of)
        train = [snapshot for snapshot in ordered if snapshot.as_of <= train_end]
        test = [snapshot for snapshot in ordered if snapshot.as_of >= test_start]
        if not train or not test:
            if not allow_empty:
                raise ValueError("Both train and test partitions must contain snapshots")
        train_result = (
            self._engine().run(train, out_of_sample=False, **run_kwargs)
            if train
            else self._engine().run([], out_of_sample=False, **run_kwargs)
        )
        test_result = (
            self._engine().run(test, out_of_sample=True, **run_kwargs)
            if test
            else self._engine().run([], out_of_sample=True, **run_kwargs)
        )
        return {
            "train": train_result,
            "test": test_result,
            "split": {
                "train_end": train_end.isoformat(),
                "test_start": test_start.isoformat(),
                "independent_initial_equity": True,
                "train_snapshots": len(train),
                "test_snapshots": len(test),
                "complete": bool(train and test),
            },
        }

    def run_and_stress(
        self,
        snapshots: list[MarketSnapshot],
        *,
        scenario: str,
        shock_pct: Decimal,
        **run_kwargs,
    ) -> BacktestResult:
        base = self._engine().run(snapshots, **run_kwargs)
        return stress_result(base, scenario=scenario, shock_pct=shock_pct)


def stress_result(result: BacktestResult, *, scenario: str, shock_pct: Decimal) -> BacktestResult:
    """Apply a explicit loss/cost shock to each simulated trade and recalculate.

    crash subtracts ``shock_pct * initial_equity`` per trade as a tail-loss shock.
    spike adds the same amount to slippage as an execution-cost shock.  This is a
    scenario analysis of the observed trade set, not a claim that a crash regime
    would have produced those trades.  The original result is never mutated.
    """
    if scenario not in {"crash", "spike"}:
        raise ValueError("scenario must be 'crash' or 'spike'")
    if shock_pct < 0:
        raise ValueError("shock_pct cannot be negative")
    shock = result.initial_equity * shock_pct
    stressed_trades = []
    deltas: list[tuple[datetime, Decimal]] = []
    for trade in result.trades:
        adjusted_net = trade.net_pnl - shock
        adjusted_slippage = trade.slippage + shock if scenario == "spike" else trade.slippage
        stressed = trade.model_copy(
            update={"net_pnl": adjusted_net, "slippage": adjusted_slippage}
        )
        stressed_trades.append(stressed)
        deltas.append((trade.exit_time, adjusted_net - trade.net_pnl))
    curve: list[EquityPoint] = []
    peak = result.initial_equity
    for point in result.equity_curve:
        delta = sum((value for timestamp, value in deltas if timestamp <= point.timestamp), Decimal("0"))
        equity = point.equity + delta
        peak = max(peak, equity)
        drawdown = max(Decimal("0"), (peak - equity) / peak) if peak else Decimal("1")
        curve.append(
            EquityPoint(
                timestamp=point.timestamp,
                equity=equity,
                drawdown_pct=drawdown,
            )
        )
    metadata = dict(result.metadata)
    metadata.update(
        {
            "stress_test": True,
            "stress_scenario": scenario.upper(),
            "stress_shock_pct": str(shock_pct),
            "stress_shock_per_trade": str(shock),
            "stress_interpretation": "TRADE_OUTCOME_SCENARIO_NOT_REGIME_FORECAST",
        }
    )
    return BacktestEngine._result(
        strategy=result.strategy,
        initial_equity=result.initial_equity,
        final_equity=result.initial_equity + sum((trade.net_pnl for trade in stressed_trades), Decimal("0")),
        trades=stressed_trades,
        curve=curve,
        skipped=metadata.get("skipped", []),
        risk_blocks=metadata.get("risk_blocks", []),
        missing_exit_quotes=metadata.get("missing_exit_quotes", 0),
        out_of_sample=bool(metadata.get("out_of_sample", False)),
        stress_test=True,
    ).model_copy(update={"metadata": metadata})
