"""35-35-35 premium-selling reference playbook."""
from __future__ import annotations

from datetime import date, timedelta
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
from app.strategies.common import (
    deterministic_ids,
    leg_from_quote,
    nearest_delta_quote,
    whole_contracts,
)


class Playbook3535Strategy:
    """Build a cash-capped, 35-delta short-put intent with a 65% GTC target.

    Assumptions (deliberately explicit): IV/HV >= 1 is required; red days scale
    the base unit by 0.5 and can skip when less than one whole contract remains;
    the 65% target means exiting when only 35% of the original credit remains.
    The short-put loss estimate is strike * multiplier minus entry credit, which
    is conservative at zero underlying price and excludes fees/assignment costs.
    """

    name = "playbook3535"

    def __init__(
        self,
        *,
        expiration: date | None = None,
        min_iv_hv_ratio: Decimal = Decimal("1"),
        max_tail_risk_score: Decimal = Decimal("0.80"),
        red_day_multiplier: Decimal = Decimal("0.5"),
        cash_cap_pct: Decimal = Decimal("0.25"),
        earnings_block_window_days: int = 7,
        earnings_blackout_days: int = 1,
        profit_target_pct: Decimal = Decimal("0.65"),
    ) -> None:
        self.expiration = expiration
        self.min_iv_hv_ratio = min_iv_hv_ratio
        self.max_tail_risk_score = max_tail_risk_score
        self.red_day_multiplier = red_day_multiplier
        self.cash_cap_pct = cash_cap_pct
        self.earnings_block_window_days = earnings_block_window_days
        self.earnings_blackout_days = earnings_blackout_days
        self.profit_target_pct = profit_target_pct

    def _earnings_conflict(self, context: StrategyContext, symbol: str, expiration: date) -> bool:
        as_of = context.as_of or (context.regime.as_of if context.regime else None)
        if as_of is None:
            return True
        for event in context.earnings_events:
            if event.symbol.upper() != symbol.upper():
                continue
            days_to_expiration = (expiration - event.earnings_date).days
            if 0 <= days_to_expiration <= self.earnings_block_window_days:
                return True
            if (
                event.earnings_date <= expiration
                and abs((as_of.date() - event.earnings_date).days) <= self.earnings_blackout_days
            ):
                return True
        return False

    def build_decision(self, context: StrategyContext) -> StrategyDecision:
        regime = context.regime
        if regime is None or regime.data_quality != DataQuality.COMPLETE:
            return StrategyDecision(strategy=self.name, reason="MISSING_OR_INCOMPLETE_REGIME")
        if regime.iv_20d_hv_ratio is None or regime.tail_risk_score is None:
            return StrategyDecision(strategy=self.name, reason="MISSING_IV_HV_OR_TAIL_DATA")
        if regime.iv_20d_hv_ratio < self.min_iv_hv_ratio:
            return StrategyDecision(
                strategy=self.name,
                reason="IV_BELOW_20D_HV",
                checks={"iv_20d_hv_ratio": str(regime.iv_20d_hv_ratio)},
            )
        if regime.tail_risk_score > self.max_tail_risk_score:
            return StrategyDecision(strategy=self.name, reason="TAIL_RISK_BLOCK")
        underlying_quotes = [
            item for item in context.quotes if item.underlying_symbol.upper() == regime.symbol.upper()
        ]
        quote = nearest_delta_quote(
            underlying_quotes,
            right=OptionRight.PUT,
            target_delta=Decimal("0.35"),
            expiration=self.expiration,
        )
        if quote is None:
            return StrategyDecision(strategy=self.name, reason="MISSING_35_DELTA_PUT")
        if self._earnings_conflict(context, quote.underlying_symbol, quote.expiration):
            return StrategyDecision(
                strategy=self.name, reason="EARNINGS_SKIP", checks={"option": quote.option_symbol}
            )
        if context.account is None:
            return StrategyDecision(strategy=self.name, reason="MISSING_ACCOUNT")
        scaled_unit = context.base_quantity * (
            self.red_day_multiplier if regime.red_day else Decimal("1")
        )
        scaled_unit = whole_contracts(scaled_unit)
        if scaled_unit < 1:
            return StrategyDecision(
                strategy=self.name,
                reason="RED_DAY_UNIT_BELOW_ONE_CONTRACT",
                checks={"scaled_unit": str(scaled_unit)},
            )
        multiplier = Decimal("100")
        cash_per_contract = quote.strike * multiplier
        cash_cap = min(context.account.cash, context.account.working_capital) * self.cash_cap_pct
        max_by_cash = whole_contracts(cash_cap / cash_per_contract)
        # Worst-case short-put loss at zero underlying, less the entry credit.
        loss_per_contract = max(cash_per_contract - quote.bid * multiplier, Decimal("0"))
        max_by_risk = (
            whole_contracts(context.risk_budget / loss_per_contract)
            if loss_per_contract > 0
            else Decimal("0")
        )
        quantity = min(scaled_unit, max_by_cash, max_by_risk)
        if quantity < 1:
            reason = "CASH_CAP" if max_by_cash < 1 else "RISK_BUDGET"
            return StrategyDecision(
                strategy=self.name,
                reason=reason,
                checks={
                    "cash_cap": str(cash_cap),
                    "cash_per_contract": str(cash_per_contract),
                    "loss_per_contract": str(loss_per_contract),
                },
            )
        leg = leg_from_quote(quote, OrderAction.SELL, quantity)
        credit = leg.notional
        max_loss = quantity * loss_per_contract
        capital_at_risk = quantity * cash_per_contract
        created_at = context.as_of or regime.as_of
        intent_id, idempotency_key = deterministic_ids(
            strategy=self.name, context=context, legs=[leg], suffix="gtc"
        )
        intent = TradeIntent(
            intent_id=intent_id,
            strategy=self.name,
            account_id=context.account.account_id,
            legs=[leg],
            time_in_force=TimeInForce.GTC,
            max_loss=max_loss,
            capital_at_risk=capital_at_risk,
            expected_premium=credit,
            created_at=created_at,
            expires_at=created_at + timedelta(days=1),
            idempotency_key=idempotency_key,
            profit_target_pct=self.profit_target_pct,
            metadata={
                "playbook": "35-35-35",
                "delta_target": "0.35",
                "iv_20d_hv_ratio": str(regime.iv_20d_hv_ratio),
                "red_day": regime.red_day,
                "unit_scale": str(self.red_day_multiplier if regime.red_day else Decimal("1")),
                "cash_cap": str(cash_cap),
                "gtc_exit": "EXIT_WHEN_35_PERCENT_OF_ENTRY_CREDIT_REMAINS",
                "profit_target_pct": str(self.profit_target_pct),
                "loss_basis": "SHORT_PUT_AT_ZERO_MINUS_ENTRY_CREDIT_EXCLUDES_FEES",
            },
        )
        return StrategyDecision(
            strategy=self.name,
            intent=intent,
            checks={
                "quantity": str(quantity),
                "max_loss": str(max_loss),
                "capital_at_risk": str(capital_at_risk),
                "profit_target_pct": str(self.profit_target_pct),
            },
        )

    def build_intent(self, context: StrategyContext) -> TradeIntent | None:
        return self.build_decision(context).intent
