"""Event-driven, point-in-time backtester with explicit cost assumptions."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime
from decimal import ROUND_FLOOR, Decimal

from app.backtest.models import BacktestResult, BacktestTrade, EquityPoint
from app.risk_gate import RiskGate
from app.schemas import (
    AccountState,
    MarketSnapshot,
    OptionQuote,
    OrderAction,
    StrategyContext,
)
from app.strategies.base import Strategy
from app.utils import sha256_text


@dataclass
class _OpenTrade:
    intent_id: str
    strategy: str
    entry_time: datetime
    entry_cash_flow: Decimal
    expected_entry_cash_flow: Decimal
    entry_prices: dict[str, Decimal]
    entry_legs: list
    fees: Decimal
    max_loss: Decimal


class BacktestEngine:
    """Simulate one open campaign at a time, closing at the next available quotes.

    This alpha engine is intended for research comparisons, not portfolio accounting.
    It charges adverse slippage on both entry and exit and fees per leg.  If an exit
    quote is unavailable at the final snapshot, entry prices are used and the trade
    is flagged; this assumption is reported in metadata rather than hidden.
    """

    def __init__(
        self,
        strategy: Strategy,
        *,
        risk_gate: RiskGate | None = None,
        slippage_bps: Decimal = Decimal("0"),
        fee_per_leg: Decimal = Decimal("0"),
        apply_risk_gate: bool = True,
    ) -> None:
        if slippage_bps < 0 or fee_per_leg < 0:
            raise ValueError("Costs cannot be negative")
        self.strategy = strategy
        self.risk_gate = risk_gate or RiskGate()
        self.slippage_bps = slippage_bps
        self.fee_per_leg = fee_per_leg
        self.apply_risk_gate = apply_risk_gate

    def run(
        self,
        snapshots: list[MarketSnapshot],
        *,
        initial_equity: Decimal = Decimal("100000"),
        account_id: str = "backtest",
        risk_budget: Decimal = Decimal("1000"),
        base_quantity: Decimal = Decimal("1"),
        out_of_sample: bool = False,
        stress_test: bool = False,
    ) -> BacktestResult:
        if initial_equity <= 0:
            raise ValueError("initial_equity must be positive")
        ordered = sorted(snapshots, key=lambda item: item.as_of)
        equity = initial_equity
        peak_equity = initial_equity
        trades: list[BacktestTrade] = []
        curve: list[EquityPoint] = []
        open_trade: _OpenTrade | None = None
        skipped: list[dict] = []
        risk_blocks: list[dict] = []
        missing_exit_quotes = 0
        halted = False
        current_day: date | None = None
        day_start_equity = equity

        for index, snapshot in enumerate(ordered):
            # Daily P&L resets at each calendar-day boundary (not per event), so
            # the risk gate's daily-loss limit is actually effective here.
            snapshot_day = snapshot.as_of.date()
            if snapshot_day != current_day:
                current_day = snapshot_day
                day_start_equity = equity
            is_final = index == len(ordered) - 1
            if open_trade is not None:
                quotes_by_symbol = {quote.option_symbol: quote for quote in snapshot.quotes}
                required_symbols = {leg.option_symbol for leg in open_trade.entry_legs}
                can_close = required_symbols <= quotes_by_symbol.keys()
                if can_close or is_final:
                    missing = not can_close
                    if missing:
                        missing_exit_quotes += 1
                    trade, equity, peak_equity = self._close_trade(
                        open_trade,
                        snapshot,
                        quotes_by_symbol,
                        equity,
                        peak_equity,
                        use_entry_fallback=missing,
                    )
                    trades.append(trade)
                    open_trade = None

            if open_trade is None and not halted and not is_final:
                account = self._account(
                    snapshot, equity, peak_equity, account_id, day_start_equity
                )
                context = StrategyContext(
                    account=account,
                    regime=snapshot.regime,
                    quotes=snapshot.quotes,
                    earnings_events=snapshot.earnings_events,
                    positions=[],
                    as_of=snapshot.as_of,
                    data_quality=snapshot.data_quality,
                    risk_budget=risk_budget,
                    base_quantity=base_quantity,
                    # Each ticket opened in this campaign advances the stage, so
                    # strategies with a stage limit (e.g. AMP 1-2-2) stay active.
                    campaign_step=len(trades),
                )
                decision = self.strategy.build_decision(context)
                if decision.intent is None:
                    skipped.append({"timestamp": snapshot.as_of.isoformat(), "reason": decision.reason})
                else:
                    risk_decision = (
                        self.risk_gate.evaluate(decision.intent, context)
                        if self.apply_risk_gate
                        else None
                    )
                    if risk_decision is not None and not risk_decision.allowed:
                        risk_blocks.append(
                            {
                                "timestamp": snapshot.as_of.isoformat(),
                                "intent_id": decision.intent.intent_id,
                                "codes": [reason.code for reason in risk_decision.reasons],
                            }
                        )
                        if risk_decision.kill_switch_active:
                            halted = True
                    else:
                        open_trade = self._open_trade(decision.intent, snapshot)
            drawdown = max(Decimal("0"), (peak_equity - equity) / peak_equity) if peak_equity else Decimal("1")
            curve.append(EquityPoint(timestamp=snapshot.as_of, equity=equity, drawdown_pct=drawdown))
            if equity <= 0:
                halted = True

        if open_trade is not None and ordered:
            snapshot = ordered[-1]
            trade, equity, peak_equity = self._close_trade(
                open_trade, snapshot, {}, equity, peak_equity, use_entry_fallback=True
            )
            trades.append(trade)
            missing_exit_quotes += 1
            curve.append(
                EquityPoint(
                    timestamp=snapshot.as_of,
                    equity=equity,
                    drawdown_pct=max(Decimal("0"), (peak_equity - equity) / peak_equity),
                )
            )
        return self._result(
            strategy=self.strategy.name,
            initial_equity=initial_equity,
            final_equity=equity,
            trades=trades,
            curve=curve,
            skipped=skipped,
            risk_blocks=risk_blocks,
            missing_exit_quotes=missing_exit_quotes,
            out_of_sample=out_of_sample,
            stress_test=stress_test,
        )

    def _account(
        self,
        snapshot: MarketSnapshot,
        equity: Decimal,
        peak: Decimal,
        account_id: str,
        day_start_equity: Decimal,
    ) -> AccountState:
        # Daily P&L is measured against the equity at the start of the calendar
        # day; drawdown remains measured from the running peak.
        floored_day_start = max(day_start_equity, Decimal("0.01"))
        return AccountState(
            account_id=account_id,
            equity=max(equity, Decimal("0.01")),
            cash=max(equity, Decimal("0.01")),
            margin_used=Decimal("0"),
            working_capital=max(equity, Decimal("0.01")),
            daily_pnl=equity - floored_day_start,
            day_start_equity=floored_day_start,
            peak_equity=max(peak, Decimal("0.01")),
            as_of=snapshot.as_of,
            data_quality=snapshot.data_quality,
        )

    def _open_trade(self, intent, snapshot: MarketSnapshot) -> _OpenTrade:
        expected_entry = self._cash_flow(intent.legs, {leg.option_symbol: leg.limit_price for leg in intent.legs})
        actual_prices = {
            leg.option_symbol: self._apply_slippage(leg.limit_price, leg.action, entry=True)
            for leg in intent.legs
        }
        actual_entry = self._cash_flow(intent.legs, actual_prices)
        fees = self.fee_per_leg * Decimal(len(intent.legs))
        return _OpenTrade(
            intent_id=intent.intent_id,
            strategy=intent.strategy,
            entry_time=snapshot.as_of,
            entry_cash_flow=actual_entry,
            expected_entry_cash_flow=expected_entry,
            entry_prices=actual_prices,
            entry_legs=list(intent.legs),
            fees=fees,
            max_loss=intent.max_loss,
        )

    def _close_trade(
        self,
        open_trade: _OpenTrade,
        snapshot: MarketSnapshot,
        quotes_by_symbol: dict[str, OptionQuote],
        equity: Decimal,
        peak_equity: Decimal,
        *,
        use_entry_fallback: bool,
    ) -> tuple[BacktestTrade, Decimal, Decimal]:
        expected_exit_prices: dict[str, Decimal] = {}
        actual_exit_prices: dict[str, Decimal] = {}
        missing = False
        for leg in open_trade.entry_legs:
            quote = quotes_by_symbol.get(leg.option_symbol)
            if quote is None:
                missing = True
                expected_price = leg.limit_price
                actual_price = expected_price
            else:
                exit_action = OrderAction.SELL if leg.action == OrderAction.BUY else OrderAction.BUY
                # Raw exit quote: sell at bid, buy at ask.
                expected_price = quote.bid if exit_action == OrderAction.SELL else quote.ask
                actual_price = self._apply_slippage(expected_price, exit_action, entry=False)
            expected_exit_prices[leg.option_symbol] = expected_price
            actual_exit_prices[leg.option_symbol] = actual_price
        expected_exit = self._cash_flow(open_trade.entry_legs, expected_exit_prices, exiting=True)
        actual_exit = self._cash_flow(open_trade.entry_legs, actual_exit_prices, exiting=True)
        gross = open_trade.expected_entry_cash_flow + expected_exit
        slippage = (open_trade.expected_entry_cash_flow - open_trade.entry_cash_flow) + (
            expected_exit - actual_exit
        )
        exit_fees = self.fee_per_leg * Decimal(len(open_trade.entry_legs))
        total_fees = open_trade.fees + exit_fees
        net = gross - slippage - total_fees
        equity += net
        peak = max(peak_equity, equity, Decimal("0"))
        trade = BacktestTrade(
            trade_id="trade-" + sha256_text(open_trade.intent_id + snapshot.as_of.isoformat())[:16],
            intent_id=open_trade.intent_id,
            strategy=open_trade.strategy,
            entry_time=open_trade.entry_time,
            exit_time=snapshot.as_of,
            entry_cash_flow=open_trade.entry_cash_flow,
            exit_cash_flow=actual_exit,
            gross_pnl=gross,
            fees=total_fees,
            slippage=slippage,
            net_pnl=net,
            max_loss=open_trade.max_loss,
            missing_exit_quotes=missing or use_entry_fallback,
        )
        return trade, equity, peak

    def _cash_flow(self, legs, prices: dict[str, Decimal], *, exiting: bool = False) -> Decimal:
        total = Decimal("0")
        for leg in legs:
            action = leg.action
            if exiting:
                action = OrderAction.SELL if action == OrderAction.BUY else OrderAction.BUY
            price = prices[leg.option_symbol]
            notional = price * leg.quantity * Decimal(leg.multiplier)
            total += notional if action == OrderAction.SELL else -notional
        return total

    def _apply_slippage(self, price: Decimal, action: OrderAction, *, entry: bool) -> Decimal:
        fraction = self.slippage_bps / Decimal("10000")
        if action == OrderAction.BUY:
            return price * (Decimal("1") + fraction)
        return max(Decimal("0"), price * (Decimal("1") - fraction))

    @staticmethod
    def _result(
        *,
        strategy: str,
        initial_equity: Decimal,
        final_equity: Decimal,
        trades: list[BacktestTrade],
        curve: list[EquityPoint],
        skipped: list[dict],
        risk_blocks: list[dict],
        missing_exit_quotes: int,
        out_of_sample: bool,
        stress_test: bool,
    ) -> BacktestResult:
        count = len(trades)
        net_pnl = sum((trade.net_pnl for trade in trades), Decimal("0"))
        expectancy = net_pnl / count if count else Decimal("0")
        winners = sum(1 for trade in trades if trade.net_pnl > 0)
        losers = sum(1 for trade in trades if trade.net_pnl < 0)
        # 5th percentile of all trade outcomes, expressed as a positive loss amount.
        if trades:
            ordered_pnl = sorted(trade.net_pnl for trade in trades)
            index = max(0, int((Decimal("0.05") * Decimal(count)).to_integral_value(rounding=ROUND_FLOOR)) - 1)
            tail_value = ordered_pnl[min(index, count - 1)]
            tail_loss = max(Decimal("0"), -tail_value)
        else:
            tail_loss = Decimal("0")
        max_drawdown = Decimal("0")
        recovery = 0
        current_recovery = 0
        peak = initial_equity
        for point in curve:
            peak = max(peak, point.equity)
            drawdown = max(Decimal("0"), (peak - point.equity) / peak) if peak else Decimal("1")
            max_drawdown = max(max_drawdown, drawdown)
            if drawdown == 0:
                recovery = max(recovery, current_recovery)
                current_recovery = 0
            else:
                current_recovery += 1
        recovery = max(recovery, current_recovery)
        return BacktestResult(
            strategy=strategy,
            initial_equity=initial_equity,
            final_equity=final_equity,
            net_pnl=net_pnl,
            net_expectancy=expectancy,
            expectancy_pct=expectancy / initial_equity,
            win_rate=Decimal(winners) / count if count else Decimal("0"),
            max_drawdown_pct=max_drawdown,
            recovery_time_bars=recovery,
            tail_loss=tail_loss,
            slippage=sum((trade.slippage for trade in trades), Decimal("0")),
            fees=sum((trade.fees for trade in trades), Decimal("0")),
            total_trades=count,
            winning_trades=winners,
            losing_trades=losers,
            equity_curve=curve,
            trades=trades,
            metadata={
                "out_of_sample": out_of_sample,
                "stress_test": stress_test,
                "skipped": skipped,
                "risk_blocks": risk_blocks,
                "missing_exit_quotes": missing_exit_quotes,
                "tail_definition": "POSITIVE_MAGNITUDE_OF_5TH_PERCENTILE_NET_PNL",
                "recovery_definition": "LONGEST_NON_RECOVERED_DRAWDDOWN_BAR_COUNT",
                "cost_model": "ADVERSE_BPS_ON_ENTRY_AND_EXIT_PLUS_FEE_PER_LEG",
            },
        )
