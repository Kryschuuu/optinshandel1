"""AMP 1-2-2 reference campaign strategy (shadow/paper template)."""
from __future__ import annotations

from datetime import date, timedelta
from decimal import Decimal

from app.schemas import (
    DataQuality,
    OptionRight,
    OrderAction,
    RegimeState,
    StrategyContext,
    TradeIntent,
)
from app.strategies.base import StrategyDecision
from app.strategies.common import (
    deterministic_ids,
    leg_from_quote,
    nearest_delta_quote,
    net_premium,
)


class Amp122CampaignStrategy:
    """Build one 1-long/4-short ticket for each campaign stage.

    The reference structure uses five liquid quotes: one long near 35 delta and
    four short legs near 20/30/40/50 delta.  A stage changes *when* the ticket is
    built, never the size by doubling.  The structure is deliberately not a live
    recommendation: an adapter must validate margin and worst-case loss before any
    live use.  The intent carries an explicit risk-budget cap for sandbox use.
    """

    name = "amp122"

    def __init__(
        self,
        *,
        right: OptionRight = OptionRight.CALL,
        expiration: date | None = None,
        max_tail_risk_score: Decimal = Decimal("0.60"),
        max_campaign_stages: int = 3,
        risk_budget_pct: Decimal = Decimal("0.05"),
    ) -> None:
        self.right = right
        self.expiration = expiration
        self.max_tail_risk_score = max_tail_risk_score
        self.max_campaign_stages = max_campaign_stages
        self.risk_budget_pct = risk_budget_pct

    def build_decision(self, context: StrategyContext) -> StrategyDecision:
        regime = context.regime
        if regime is None or regime.data_quality != DataQuality.COMPLETE:
            return StrategyDecision(strategy=self.name, reason="MISSING_OR_INCOMPLETE_REGIME")
        if regime.tail_risk_score is None or regime.iv_20d_hv_ratio is None:
            return StrategyDecision(strategy=self.name, reason="MISSING_VOL_OR_TAIL_DATA")
        if regime.tail_risk_score > self.max_tail_risk_score or regime.regime in {
            RegimeState.STRESS,
            RegimeState.CRASH,
            RegimeState.SPIKE,
        }:
            return StrategyDecision(
                strategy=self.name,
                reason="VOL_OR_TAIL_CHECK_FAILED",
                checks={"tail_risk_score": str(regime.tail_risk_score), "regime": regime.regime.value},
            )
        if context.campaign_step >= self.max_campaign_stages:
            return StrategyDecision(strategy=self.name, reason="CAMPAIGN_STAGE_LIMIT")
        candidates = [
            quote
            for quote in context.quotes
            if quote.right == self.right
            and quote.underlying_symbol.upper() == regime.symbol.upper()
            and (self.expiration is None or quote.expiration == self.expiration)
        ]
        long_quote = nearest_delta_quote(
            candidates, right=self.right, target_delta=Decimal("0.35"), expiration=self.expiration
        )
        if long_quote is None:
            return StrategyDecision(strategy=self.name, reason="MISSING_LONG_35_DELTA_QUOTE")
        selected = [long_quote]
        short_quotes = []
        for target in (Decimal("0.20"), Decimal("0.30"), Decimal("0.40"), Decimal("0.50")):
            quote = nearest_delta_quote(
                candidates,
                right=self.right,
                target_delta=target,
                expiration=self.expiration,
                excluded={item.option_symbol for item in selected},
            )
            if quote is None:
                return StrategyDecision(strategy=self.name, reason="INSUFFICIENT_AMP_QUOTES")
            selected.append(quote)
            short_quotes.append(quote)
        quantity = context.base_quantity
        legs = [leg_from_quote(long_quote, OrderAction.BUY, quantity)]
        legs.extend(leg_from_quote(quote, OrderAction.SELL, quantity) for quote in short_quotes)
        premium = net_premium(legs)
        # This is an allocation cap, not a claim that a broker has calculated the
        # worst-case margin.  Live adapters must replace/validate this value.
        risk_cap = (
            min(context.risk_budget, context.account.equity * self.risk_budget_pct)
            if context.account
            else context.risk_budget
        )
        created_at = context.as_of or regime.as_of
        intent_id, idempotency_key = deterministic_ids(
            strategy=self.name, context=context, legs=legs, suffix="campaign"
        )
        intent = TradeIntent(
            intent_id=intent_id,
            strategy=self.name,
            account_id=context.account.account_id if context.account else "sandbox",
            legs=legs,
            max_loss=risk_cap,
            capital_at_risk=risk_cap,
            expected_premium=premium,
            created_at=created_at,
            expires_at=created_at + timedelta(days=1),
            idempotency_key=idempotency_key,
            metadata={
                "structure": "AMP_1_2_2",
                "campaign_step": context.campaign_step,
                "single_ticket": True,
                "max_loss_basis": "RISK_BUDGET_CAP_SANDBOX_ONLY",
                "iv_20d_hv_ratio": str(regime.iv_20d_hv_ratio),
                "tail_risk_score": str(regime.tail_risk_score),
            },
        )
        return StrategyDecision(
            strategy=self.name,
            intent=intent,
            checks={
                "legs": len(legs),
                "campaign_step": context.campaign_step,
                "expected_premium": str(premium),
                "risk_cap": str(risk_cap),
            },
        )

    def build_intent(self, context: StrategyContext) -> TradeIntent | None:
        return self.build_decision(context).intent
