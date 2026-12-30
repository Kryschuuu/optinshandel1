"""Shared deterministic quote selection and intent construction helpers."""
from __future__ import annotations

from collections.abc import Iterable
from datetime import date
from decimal import ROUND_FLOOR, Decimal

from app.schemas import (
    OptionQuote,
    OptionRight,
    OrderAction,
    OrderLeg,
    StrategyContext,
)
from app.utils import canonical_json, sha256_text


def whole_contracts(value: Decimal) -> Decimal:
    return (value).to_integral_value(rounding=ROUND_FLOOR)


def nearest_delta_quote(
    quotes: Iterable[OptionQuote],
    *,
    right: OptionRight,
    target_delta: Decimal,
    expiration: date | None = None,
    excluded: set[str] | None = None,
) -> OptionQuote | None:
    excluded = excluded or set()
    candidates = [
        quote
        for quote in quotes
        if quote.right == right
        and quote.option_symbol not in excluded
        and quote.delta is not None
        and (expiration is None or quote.expiration == expiration)
    ]
    if not candidates:
        return None
    return min(
        candidates,
        key=lambda quote: (
            abs(abs(quote.delta) - target_delta),
            quote.expiration,
            quote.strike,
            quote.option_symbol,
        ),
    )


def leg_from_quote(
    quote: OptionQuote, action: OrderAction, quantity: Decimal, *, price: Decimal | None = None
) -> OrderLeg:
    # Crossing the spread is conservatively charged at entry: buy at ask, sell at bid.
    limit_price = price if price is not None else (quote.ask if action == OrderAction.BUY else quote.bid)
    return OrderLeg(
        option_symbol=quote.option_symbol,
        underlying_symbol=quote.underlying_symbol,
        expiration=quote.expiration,
        strike=quote.strike,
        right=quote.right,
        action=action,
        quantity=quantity,
        limit_price=limit_price,
        multiplier=100,
    )


def net_premium(legs: list[OrderLeg]) -> Decimal:
    """Positive means a net credit; negative means a net debit."""
    return sum(
        (
            leg.notional if leg.action == OrderAction.SELL else -leg.notional
            for leg in legs
        ),
        Decimal("0"),
    )


def deterministic_ids(
    *, strategy: str, context: StrategyContext, legs: list[OrderLeg], suffix: str = ""
) -> tuple[str, str]:
    payload = {
        "strategy": strategy,
        "symbol": context.regime.symbol if context.regime else "unknown",
        "as_of": context.as_of.isoformat() if context.as_of else None,
        "campaign_step": context.campaign_step,
        "legs": [
            {
                "symbol": leg.option_symbol,
                "action": leg.action.value,
                "quantity": str(leg.quantity),
                "limit": str(leg.limit_price),
            }
            for leg in legs
        ],
        "suffix": suffix,
    }
    digest = sha256_text(canonical_json(payload))[:20]
    return f"{strategy}-{digest}", f"{strategy}-{digest}-idempotency"


def base_decision(strategy: str, reason: str, **checks) -> dict:
    return {"strategy": strategy, "reason": reason, "checks": checks}
