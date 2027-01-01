"""Deterministic, fail-closed risk gate.

This module contains no model, network or broker calls.  It is the only component
that approves a TradeIntent for the execution engine.
"""
from __future__ import annotations

from collections.abc import Callable
from datetime import datetime
from decimal import Decimal

from app.risk_gate.config import RiskConfig
from app.risk_gate.kill_switch import KillSwitch
from app.schemas import (
    AgentLoopType,
    DataQuality,
    OrderType,
    RiskContext,
    RiskDecision,
    RiskDecisionStatus,
    RiskReason,
    TradeIntent,
)
from app.utils import utc_now


class RiskBlockedError(PermissionError):
    def __init__(self, decision: RiskDecision):
        self.decision = decision
        codes = ", ".join(reason.code for reason in decision.reasons)
        super().__init__(f"Risk gate blocked intent {decision.intent_id}: {codes}")


class RiskGate:
    """Pure policy evaluation with explicit, stable reason codes.

    Missing account/regime/quote data, stale snapshots and invalid quotes always
    produce BLOCK.  The gate never falls back to an agent judgement.
    """

    gate_version = "1.0.0"
    _prohibited_loops = {
        AgentLoopType.REVENGE_ROLL,
        AgentLoopType.MARTINGALE,
        AgentLoopType.DOUBLING,
    }

    def __init__(
        self,
        config: RiskConfig | None = None,
        clock: Callable[[], datetime] = utc_now,
        kill_switch: KillSwitch | None = None,
    ):
        self.config = config or RiskConfig()
        self.clock = clock
        self.kill_switch = kill_switch or KillSwitch(clock)

    def evaluate(self, intent: TradeIntent, context: RiskContext) -> RiskDecision:
        evaluated_at = self.clock()
        try:
            decision = self._evaluate(intent, context, evaluated_at)
        except Exception as exc:  # fail closed, including malformed external data
            decision = self._decision(
                intent.intent_id if isinstance(intent, TradeIntent) else "unknown",
                RiskDecisionStatus.BLOCK,
                [RiskReason(code="FAIL_CLOSED", message=f"Risk evaluation error: {type(exc).__name__}")],
                evaluated_at=evaluated_at,
                metrics={},
                kill_switch_active=False,
            )
        return self._apply_global_kill_switch(decision)

    def _apply_global_kill_switch(self, decision: RiskDecision) -> RiskDecision:
        if not self.kill_switch.active:
            return decision
        reasons = list(decision.reasons)
        if "KILL_SWITCH_ACTIVE" not in {reason.code for reason in reasons}:
            reasons.append(
                RiskReason(
                    code="KILL_SWITCH_ACTIVE",
                    message=self.kill_switch.snapshot()["reason"] or "Global kill switch active",
                )
            )
        return decision.model_copy(
            update={
                "decision": RiskDecisionStatus.BLOCK,
                "reasons": reasons,
                "kill_switch_active": True,
            }
        )

    def require_allowed(self, intent: TradeIntent, context: RiskContext) -> RiskDecision:
        decision = self.evaluate(intent, context)
        if not decision.allowed:
            raise RiskBlockedError(decision)
        return decision

    def _evaluate(
        self, intent: TradeIntent, context: RiskContext, evaluated_at: datetime
    ) -> RiskDecision:
        reasons: list[RiskReason] = []
        metrics: dict[str, object] = {}
        codes: set[str] = set()

        def block(code: str, message: str) -> None:
            if code not in codes:
                codes.add(code)
                reasons.append(RiskReason(code=code, message=message))

        if context.data_quality != DataQuality.COMPLETE:
            block("INCOMPLETE_DATA", "Risk context data quality is not COMPLETE")
        if context.account is None:
            block("MISSING_ACCOUNT", "Account state is required")
        if context.regime is None:
            block("MISSING_REGIME", "A point-in-time market regime is required")
        if not reasons:
            account = context.account
            regime = context.regime
            assert account is not None and regime is not None
            if account.data_quality != DataQuality.COMPLETE:
                block("INCOMPLETE_DATA", "Account state data quality is not COMPLETE")
            if regime.data_quality != DataQuality.COMPLETE:
                block("INCOMPLETE_DATA", "Market regime data quality is not COMPLETE")
            if regime.iv_20d_hv_ratio is None or regime.tail_risk_score is None:
                block("INCOMPLETE_DATA", "Regime requires IV/HV ratio and tail risk score")
            if any(leg.underlying_symbol.upper() != regime.symbol.upper() for leg in intent.legs):
                block("REGIME_SYMBOL_MISMATCH", "Intent underlying does not match regime symbol")
            if account.account_id != intent.account_id:
                block("ACCOUNT_MISMATCH", "Intent and account identifiers differ")
            reference = self._reference_time(intent, context)
            self._check_freshness(regime.as_of, reference, block, "STALE_REGIME")
            self._check_freshness(account.as_of, reference, block, "STALE_ACCOUNT")
            if intent.expires_at <= reference:
                block("INTENT_EXPIRED", "Intent expiration is not in the future")
            if intent.order_type != OrderType.LIMIT:
                block("MARKET_ORDER_NOT_ALLOWED", "Only executable limit orders are allowed")

            drawdown = self._drawdown(account.equity, account.peak_equity)
            daily_loss = self._daily_loss_pct(account.daily_pnl, account.day_start_equity)
            metrics.update(
                {
                    "drawdown_pct": drawdown,
                    "daily_loss_pct": daily_loss,
                    "trade_risk_pct": intent.max_loss / account.equity,
                }
            )
            kill_switch = False
            if account.daily_loss_lockout:
                block("DAILY_LOSS_LOCKOUT", "Daily loss lockout is active")
                kill_switch = True
            if daily_loss >= self.config.max_daily_loss_pct:
                block("DAILY_LOSS_LIMIT", "Daily loss limit reached")
                kill_switch = True
            if drawdown >= self.config.max_drawdown_pct:
                block("MAX_DRAWDOWN", "Maximum drawdown kill switch reached")
                kill_switch = True

            self._check_agent_loop(intent, context.agent_loop, block)
            self._check_earnings(intent, context, reference, block)
            self._check_quotes(intent, context.quotes, reference, block, metrics)
            self._check_capital(intent, context, block, metrics)

            if reasons:
                return self._decision(
                    intent.intent_id,
                    RiskDecisionStatus.BLOCK,
                    reasons,
                    evaluated_at,
                    metrics,
                    kill_switch,
                )
            return self._decision(
                intent.intent_id, RiskDecisionStatus.ALLOW, [], evaluated_at, metrics, False
            )

        # If mandatory inputs are absent, do not attempt partial risk calculations.
        return self._decision(
            intent.intent_id,
            RiskDecisionStatus.BLOCK,
            reasons,
            evaluated_at,
            metrics,
            bool(context.account and context.account.daily_loss_lockout),
        )

    @staticmethod
    def _decision(
        intent_id: str,
        status: RiskDecisionStatus,
        reasons: list[RiskReason],
        evaluated_at: datetime,
        metrics: dict[str, object],
        kill_switch_active: bool,
    ) -> RiskDecision:
        return RiskDecision(
            intent_id=intent_id,
            decision=status,
            reasons=reasons,
            metrics=metrics,
            evaluated_at=evaluated_at,
            gate_version=RiskGate.gate_version,
            kill_switch_active=kill_switch_active,
        )

    @staticmethod
    def _reference_time(intent: TradeIntent, context: RiskContext) -> datetime:
        """Time the decision is evaluated at.

        ``evaluated_at`` wins when a caller sets it explicitly. Otherwise the later of
        intent creation and the snapshot time is used, so data that is internally
        consistent but older than the decision (replayed/backfilled history, a stale
        request) fails closed instead of being treated as fresh.
        """
        snapshot_time = context.as_of or intent.created_at
        return intent.evaluated_at or max(intent.created_at, snapshot_time)

    def _check_freshness(self, timestamp: datetime, reference: datetime, block, code: str) -> None:
        age = (reference - timestamp).total_seconds()
        if age < -1 or age > self.config.max_regime_age_seconds:
            block(code, f"Snapshot timestamp is outside the freshness window ({age:.0f}s)")

    @staticmethod
    def _drawdown(equity: Decimal, peak_equity: Decimal) -> Decimal:
        if peak_equity <= 0:
            return Decimal("1")
        return max(Decimal("0"), (peak_equity - equity) / peak_equity)

    @staticmethod
    def _daily_loss_pct(daily_pnl: Decimal, day_start_equity: Decimal) -> Decimal:
        if day_start_equity <= 0:
            return Decimal("1")
        return max(Decimal("0"), -daily_pnl / day_start_equity)

    def _check_agent_loop(self, intent: TradeIntent, loop, block) -> None:
        metadata_type = intent.metadata.get("loop_type")
        metadata_prohibited = False
        if metadata_type is not None:
            try:
                metadata_prohibited = AgentLoopType(metadata_type) in self._prohibited_loops
            except (ValueError, TypeError):
                metadata_prohibited = True
        if metadata_prohibited:
            block("AGENT_LOOP_BLOCKED", "Autonomous revenge-roll/martingale/doubling loop refused")
        if loop.active:
            if loop.loop_type in self._prohibited_loops:
                block("AGENT_LOOP_BLOCKED", "Autonomous revenge-roll/martingale/doubling loop refused")
            elif loop.loop_type == AgentLoopType.NONE:
                block("AGENT_LOOP_UNCLASSIFIED", "Active agent loop has no classified type")
            elif loop.iteration > loop.max_iterations:
                block("AGENT_LOOP_LIMIT", "Agent loop iteration limit exceeded")

    def _check_earnings(self, intent: TradeIntent, context: RiskContext, reference: datetime, block) -> None:
        for event in context.earnings_events:
            for leg in intent.legs:
                if leg.underlying_symbol.upper() != event.symbol.upper():
                    continue
                days_to_expiration = (leg.expiration - event.earnings_date).days
                in_pre_expiry_window = (
                    0 <= days_to_expiration <= self.config.earnings_block_window_days
                )
                days_from_event = abs((reference.date() - event.earnings_date).days)
                in_blackout = days_from_event <= self.config.earnings_blackout_days
                if in_pre_expiry_window or (in_blackout and event.earnings_date <= leg.expiration):
                    block(
                        "EARNINGS_BLOCK",
                        f"Earnings event for {event.symbol} conflicts with {leg.option_symbol}",
                    )

    def _check_quotes(self, intent: TradeIntent, quotes, reference: datetime, block, metrics) -> None:
        by_symbol: dict[str, list] = {}
        for quote in quotes:
            by_symbol.setdefault(quote.option_symbol, []).append(quote)
        for leg in intent.legs:
            candidates = by_symbol.get(leg.option_symbol, [])
            if not candidates:
                block("MISSING_QUOTE", f"No point-in-time quote for {leg.option_symbol}")
                continue
            if len(candidates) > 1:
                block("AMBIGUOUS_QUOTE", f"Multiple quotes for {leg.option_symbol}")
                continue
            quote = candidates[0]
            # Only traded contracts must be fresh; a real chain always holds illiquid
            # strikes with old quotes.
            self._check_freshness(quote.as_of, reference, block, "STALE_QUOTE")
            if (
                quote.underlying_symbol.upper() != leg.underlying_symbol.upper()
                or quote.expiration != leg.expiration
                or quote.strike != leg.strike
                or quote.right != leg.right
            ):
                block("QUOTE_MISMATCH", f"Quote contract does not match {leg.option_symbol}")
                continue
            if quote.ask <= 0 or quote.ask < quote.bid or quote.mid <= 0:
                block("INVALID_QUOTE", f"Invalid bid/ask for {leg.option_symbol}")
                continue
            spread = quote.spread_pct
            if spread is None or spread < 0 or spread > self.config.max_spread_pct:
                block("SPREAD_LIMIT", f"Spread limit exceeded for {leg.option_symbol}")
            if quote.volume < self.config.min_volume or quote.open_interest < self.config.min_open_interest:
                block("LIQUIDITY_LIMIT", f"Liquidity minimum not met for {leg.option_symbol}")
        metrics["quoted_legs"] = len(intent.legs)

    def _check_capital(self, intent: TradeIntent, context: RiskContext, block, metrics) -> None:
        account = context.account
        assert account is not None
        config = self.config
        risk_amount = intent.max_loss
        capital = intent.capital_at_risk if intent.capital_at_risk is not None else intent.max_loss
        existing_exposure = sum(
            (p.capital_at_risk if p.capital_at_risk > 0 else p.market_value for p in context.positions),
            Decimal("0"),
        )
        projected_exposure = existing_exposure + capital
        working_capital_limit = account.working_capital * config.max_working_capital_pct
        projected_cash = account.cash - capital
        cash_buffer = account.equity * config.min_cash_buffer_pct
        metrics.update(
            {
                "risk_amount": risk_amount,
                "capital_at_risk": capital,
                "existing_exposure": existing_exposure,
                "projected_exposure": projected_exposure,
                "working_capital_limit": working_capital_limit,
                "projected_cash": projected_cash,
                "cash_buffer": cash_buffer,
            }
        )
        if risk_amount / account.equity > config.max_risk_per_trade_pct:
            block("TRADE_RISK_LIMIT", "Maximum risk per trade exceeded")
        if config.max_trade_risk_amount is not None and risk_amount > config.max_trade_risk_amount:
            block("TRADE_RISK_LIMIT", "Absolute maximum trade risk exceeded")
        if projected_exposure > working_capital_limit:
            block("WORKING_CAPITAL_LIMIT", "Working-capital cap exceeded")
        if projected_cash < cash_buffer or projected_cash < account.margin_used:
            block("CASH_BUFFER_LIMIT", "Cash/margin buffer would be violated")


def evaluate_risk(intent: TradeIntent, context: RiskContext, config: RiskConfig | None = None) -> RiskDecision:
    """Functional convenience API used by adapters and tests."""
    return RiskGate(config).evaluate(intent, context)
