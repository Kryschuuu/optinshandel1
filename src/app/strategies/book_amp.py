"""Domm/Ahrens book strategy: "All Market Trading Profits" (AMP 1-2-2).

Implements the exact construction from Ch. 7.1 (not the older
``amp122`` reference template, which uses 1 long + 4 shorts):

- Underlying: SPX (or /ES); book prefers SPX for liquidity, Section
  1256 tax treatment and 1/10th the commissions of 10x SPY (Ch. 7.1).
- Legs (1 tranche): BUY 1x 30-delta put, SELL 2x 18-delta puts,
  BUY 2x 3-delta puts ("teenies" crash hedge). Net delta = 0.
- Expiration: ~150 DTE; structure 100-250 SPX points OTM; widths are
  delta-based (dynamic), not fixed strikes (Ch. 7.1).
- Execution: single ticket order; GTC profit target (Ch. 7.4).
- Campaign: 4 layers, each 1/4 of max allocation (Ch. 7.4).
- Sizing: planned capital = max margin requirement / 0.80 (Ch. 7.3).

The book does not define a numeric profit-target percentage, a delta
adjustment threshold, or a VIX threshold (Ch. 7.5 table is blank in
the PDF). Those are [NICHT DEFINIERT] and must be configured; the
defaults below are conservative sandbox values, not book values.
"""
from __future__ import annotations

from datetime import timedelta
from decimal import Decimal

from app.schemas import (
    DataQuality,
    OptionRight,
    OrderAction,
    StrategyContext,
    TimeInForce,
    TradeIntent,
)
from app.strategies.base import StrategyDecision
from app.strategies.book_rules import (
    AMP_DTE,
    AMP_LOWER_LONG_DELTA,
    AMP_MIDDLE_SHORT_DELTA,
    AMP_UPPER_LONG_DELTA,
    amp_position_delta,
    select_quote_by_dte_and_delta,
)
from app.strategies.common import deterministic_ids, leg_from_quote, net_premium


class Amp122BookStrategy:
    """Book-faithful AMP 1-2-2 tranche builder (Ch. 7.1)."""

    name = "amp122book"

    def __init__(
        self,
        *,
        dte_target: int = AMP_DTE,
        max_delta_deviation: Decimal = Decimal("0.05"),
        risk_budget_pct: Decimal = Decimal("0.05"),
    ) -> None:
        self.dte_target = dte_target
        self.max_delta_deviation = max_delta_deviation
        self.risk_budget_pct = risk_budget_pct

    def _skip(self, reason: str, **checks: str) -> StrategyDecision:
        return StrategyDecision(strategy=self.name, reason=reason, checks=checks)

    def build_decision(self, context: StrategyContext) -> StrategyDecision:
        regime = context.regime
        if regime is None or regime.data_quality != DataQuality.COMPLETE:
            return self._skip("MISSING_OR_INCOMPLETE_REGIME")
        as_of = context.as_of or regime.as_of
        underlying = regime.symbol
        upper = select_quote_by_dte_and_delta(
            context.quotes,
            underlying=underlying,
            right=OptionRight.PUT,
            target_dte=self.dte_target,
            target_delta=AMP_UPPER_LONG_DELTA,
        )
        if upper is None:
            return self._skip("MISSING_UPPER_LONG_30_DELTA")
        middle = select_quote_by_dte_and_delta(
            context.quotes,
            underlying=underlying,
            right=OptionRight.PUT,
            target_dte=self.dte_target,
            target_delta=AMP_MIDDLE_SHORT_DELTA,
            excluded={upper.option_symbol},
        )
        if middle is None:
            return self._skip("MISSING_MIDDLE_SHORT_18_DELTA")
        lower = select_quote_by_dte_and_delta(
            context.quotes,
            underlying=underlying,
            right=OptionRight.PUT,
            target_dte=self.dte_target,
            target_delta=AMP_LOWER_LONG_DELTA,
            excluded={upper.option_symbol, middle.option_symbol},
        )
        if lower is None:
            return self._skip("MISSING_LOWER_LONG_3_DELTA")
        # Delta-neutrality check (Ch. 7.1): +30 -2x18 +2x3 = 0.
        net_delta = amp_position_delta(
            abs(upper.delta or Decimal("0")),
            abs(middle.delta or Decimal("0")),
            abs(lower.delta or Decimal("0")),
        )
        if abs(net_delta) > self.max_delta_deviation:
            return self._skip("DELTA_NOT_NEUTRAL", net_delta=str(net_delta))
        quantity = context.base_quantity
        legs = [
            leg_from_quote(upper, OrderAction.BUY, quantity),
            leg_from_quote(middle, OrderAction.SELL, quantity * Decimal("2")),
            leg_from_quote(lower, OrderAction.BUY, quantity * Decimal("2")),
        ]
        premium = net_premium(legs)
        # Sandbox risk cap only; a live adapter must replace this with
        # broker margin / worst-case loss (same caveat as amp122).
        risk_cap = (
            min(context.risk_budget, context.account.equity * self.risk_budget_pct)
            if context.account
            else context.risk_budget
        )
        intent_id, key = deterministic_ids(
            strategy=self.name, context=context, legs=legs, suffix="book"
        )
        intent = TradeIntent(
            intent_id=intent_id,
            strategy=self.name,
            account_id=context.account.account_id if context.account else "sandbox",
            legs=legs,
            time_in_force=TimeInForce.GTC,
            max_loss=risk_cap,
            capital_at_risk=risk_cap,
            expected_premium=premium,
            created_at=as_of,
            expires_at=as_of + timedelta(days=1),
            idempotency_key=key,
            metadata={
                "book": "Domm/Ahrens All Market Trading Profits",
                "structure": "AMP_1_2_2_BOOK",
                "single_ticket": True,
                "dte_target": self.dte_target,
                "net_delta": str(net_delta),
                "campaign_step": context.campaign_step,
                "max_loss_basis": "RISK_BUDGET_CAP_SANDBOX_ONLY",
                "profit_target_pct": "NICHT_DEFINIERT_IM_BUCH",
            },
        )
        return StrategyDecision(
            strategy=self.name,
            intent=intent,
            checks={
                "legs": len(legs),
                "net_delta": str(net_delta),
                "expected_premium": str(premium),
            },
        )

    def build_intent(self, context: StrategyContext) -> TradeIntent | None:
        return self.build_decision(context).intent
