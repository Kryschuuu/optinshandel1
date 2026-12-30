"""Deterministic GTC profit-target exit planning."""
from __future__ import annotations

from datetime import datetime, timedelta
from decimal import Decimal

from app.schemas import OrderAction, TimeInForce, TradeIntent
from app.utils import canonical_json, sha256_text


class ProfitTargetPlanner:
    """Plan a buy-to-close/sell-to-close ticket at a explicit remaining premium.

    For a net-credit intent, ``profit_target_pct=0.65`` means a target exit cost
    of 35% of the entry credit.  Reference prices are required; no market data is
    invented.  The reference basket is scaled uniformly to the target cost.  A
    non-credit intent requires an explicit positive ``target_exit_cost``.
    """

    def build_exit_intent(
        self,
        original: TradeIntent,
        reference_prices: dict[str, Decimal],
        *,
        as_of: datetime,
        target_exit_cost: Decimal | None = None,
    ) -> TradeIntent:
        if original.profit_target_pct is None and target_exit_cost is None:
            raise ValueError("A profit target or explicit target_exit_cost is required")
        if target_exit_cost is None:
            if original.expected_premium <= 0:
                raise ValueError("Credit target requires a positive original expected_premium")
            target_exit_cost = original.expected_premium * (Decimal("1") - original.profit_target_pct)
        if target_exit_cost <= 0:
            raise ValueError("target_exit_cost must be positive")
        exit_legs = []
        reference_cost = Decimal("0")
        for leg in original.legs:
            if leg.option_symbol not in reference_prices:
                raise ValueError(f"Missing reference price for {leg.option_symbol}")
            reference_price = reference_prices[leg.option_symbol]
            if reference_price < 0:
                raise ValueError("Reference prices cannot be negative")
            action = OrderAction.BUY if leg.action == OrderAction.SELL else OrderAction.SELL
            reference_leg = leg.model_copy(
                update={"action": action, "limit_price": reference_price}
            )
            reference_cost += (
                reference_leg.notional
                if action == OrderAction.BUY
                else -reference_leg.notional
            )
            exit_legs.append((leg, action, reference_price))
        if reference_cost <= 0:
            raise ValueError("Reference exit basket must have a positive net cost")
        scale = target_exit_cost / reference_cost
        legs = []
        for leg, action, reference_price in exit_legs:
            legs.append(
                leg.model_copy(
                    update={
                        "action": action,
                        "limit_price": reference_price * scale,
                    }
                )
            )
        digest = sha256_text(
            canonical_json(
                {
                    "exit_for": original.intent_id,
                    "as_of": as_of.isoformat(),
                    "target": str(target_exit_cost),
                    "legs": [leg.option_symbol for leg in legs],
                }
            )
        )[:20]
        return TradeIntent(
            intent_id=f"gtc-exit-{digest}",
            strategy=original.strategy + "-gtc-exit",
            account_id=original.account_id,
            legs=legs,
            time_in_force=TimeInForce.GTC,
            max_loss=target_exit_cost,
            capital_at_risk=target_exit_cost,
            expected_premium=-target_exit_cost,
            created_at=as_of,
            expires_at=as_of + timedelta(days=1),
            idempotency_key=f"gtc-exit-{digest}-idempotency",
            metadata={
                "exit_for": original.intent_id,
                "gtc_profit_target": True,
                "target_exit_cost": str(target_exit_cost),
                "reference_prices": {key: str(value) for key, value in reference_prices.items()},
            },
        )
