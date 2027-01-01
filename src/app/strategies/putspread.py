"""Defined-risk bull put spread for small paper accounts."""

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
from app.strategies.common import (
    deterministic_ids,
    leg_from_quote,
    nearest_delta_quote,
    whole_contracts,
)


class PutSpreadStrategy:
    """Sell the ~35-delta put, buy a put ``width`` points lower, take 65 % of the credit.

    Same regime conditions as ``playbook3535`` (IV/HV >= 1, tail-risk limit). The maximum
    loss is ``(width - credit) * 100`` per contract, so it fits accounts that could never
    secure a cash-secured put.
    """

    name = "putspread"

    def __init__(
        self,
        *,
        width: Decimal = Decimal("5"),
        min_iv_hv_ratio: Decimal = Decimal("1"),
        max_tail_risk_score: Decimal = Decimal("0.80"),
        profit_target_pct: Decimal = Decimal("0.65"),
    ) -> None:
        if width <= 0:
            raise ValueError("Spread width must be positive")
        self.width = width
        self.min_iv_hv_ratio = min_iv_hv_ratio
        self.max_tail_risk_score = max_tail_risk_score
        self.profit_target_pct = profit_target_pct

    def _skip(self, reason: str, **checks: str) -> StrategyDecision:
        return StrategyDecision(strategy=self.name, reason=reason, checks=checks)

    def build_decision(self, context: StrategyContext) -> StrategyDecision:
        regime = context.regime
        if regime is None or regime.data_quality != DataQuality.COMPLETE:
            return self._skip("MISSING_OR_INCOMPLETE_REGIME")
        if regime.iv_20d_hv_ratio is None or regime.tail_risk_score is None:
            return self._skip("MISSING_IV_HV_OR_TAIL_DATA")
        if regime.iv_20d_hv_ratio < self.min_iv_hv_ratio:
            return self._skip("IV_BELOW_20D_HV", iv_20d_hv_ratio=str(regime.iv_20d_hv_ratio))
        if regime.tail_risk_score > self.max_tail_risk_score:
            return self._skip("TAIL_RISK_BLOCK")
        quotes = [
            q for q in context.quotes if q.underlying_symbol.upper() == regime.symbol.upper()
        ]
        short = nearest_delta_quote(quotes, right=OptionRight.PUT, target_delta=Decimal("0.35"))
        if short is None:
            return self._skip("MISSING_35_DELTA_PUT")
        lower = [
            q
            for q in quotes
            if q.right == OptionRight.PUT
            and q.expiration == short.expiration
            and q.strike < short.strike
        ]
        if not lower:
            return self._skip("MISSING_LONG_PUT")
        target = short.strike - self.width
        long = min(lower, key=lambda q: (abs(q.strike - target), q.strike))
        if context.account is None:
            return self._skip("MISSING_ACCOUNT")
        credit = short.bid - long.ask
        width = short.strike - long.strike
        if credit <= 0 or credit >= width:
            return self._skip("NO_NET_CREDIT", credit=str(credit), width=str(width))
        loss_per_contract = (width - credit) * 100
        quantity = min(
            whole_contracts(context.base_quantity),
            whole_contracts(context.risk_budget / loss_per_contract),
            whole_contracts(context.account.cash / loss_per_contract),
        )
        if quantity < 1:
            return self._skip(
                "RISK_BUDGET",
                loss_per_contract=str(loss_per_contract),
                risk_budget=str(context.risk_budget),
            )
        legs = [
            leg_from_quote(short, OrderAction.SELL, quantity),
            leg_from_quote(long, OrderAction.BUY, quantity),
        ]
        max_loss = quantity * loss_per_contract
        created_at = context.as_of or regime.as_of
        intent_id, key = deterministic_ids(
            strategy=self.name, context=context, legs=legs, suffix="gtc"
        )
        intent = TradeIntent(
            intent_id=intent_id,
            strategy=self.name,
            account_id=context.account.account_id,
            legs=legs,
            time_in_force=TimeInForce.GTC,
            max_loss=max_loss,
            capital_at_risk=max_loss,
            expected_premium=quantity * credit * 100,
            created_at=created_at,
            expires_at=created_at + timedelta(days=1),
            idempotency_key=key,
            profit_target_pct=self.profit_target_pct,
            metadata={"width": str(width), "delta_target": "0.35"},
        )
        return StrategyDecision(
            strategy=self.name,
            intent=intent,
            checks={"quantity": str(quantity), "max_loss": str(max_loss)},
        )

    def build_intent(self, context: StrategyContext) -> TradeIntent | None:
        return self.build_decision(context).intent
