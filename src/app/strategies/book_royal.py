"""Royal book strategies: "Options Trading 101" (Ch. 6 vertical spreads).

The book is a textbook: it defines payoff structures with illustrative
examples (XYZ/ABC, 1-6 months, $5-10 widths) but no deterministic
entry filters, position sizing, or exit rules. This module implements
the four vertical spreads as structure builders with explicit
[NICHT DEFINIERT] parameters (delta/DTE/credit minimums must be
configured by the caller). All other Royal strategies (single-leg,
straddles, butterflies, condors, calendars, diagonals) are
documented in docs/BOOK_STRATEGY_RULEBOOK.md as illustrative-only
and are not implemented as intent builders.
"""
from __future__ import annotations

from datetime import timedelta
from decimal import Decimal

from app.schemas import (
    DataQuality,
    OptionRight,
    OrderAction,
    StrategyContext,
    TradeIntent,
)
from app.strategies.base import StrategyDecision
from app.strategies.book_rules import select_quote_by_dte_and_delta
from app.strategies.common import deterministic_ids, leg_from_quote, net_premium


class RoyalVerticalSpreadStrategy:
    """One of the four Ch. 6 vertical spreads (same expiration).

    ``spread_type``: ``bull_put`` (credit), ``bear_call`` (credit),
    ``bull_call`` (debit), ``bear_put`` (debit). The leg nearest the
    target delta is picked first; the second leg is ``width`` points
    away on the same expiration. For credit spreads the delta leg is
    sold, for debit spreads it is bought. Credit spreads require a positive
    net credit; debit spreads require a positive net debit below the
    width. No IV filter, sizing, or exit is defined in the book.
    """

    def __init__(
        self,
        *,
        spread_type: str = "bull_put",
        width: Decimal = Decimal("5"),
        short_delta_target: Decimal = Decimal("0.35"),
        dte_target: int = 90,
    ) -> None:
        if spread_type not in {"bull_put", "bear_call", "bull_call", "bear_put"}:
            raise ValueError(f"Unknown spread_type '{spread_type}'")
        self.spread_type = spread_type
        self.width = width
        self.short_delta_target = short_delta_target
        self.dte_target = dte_target
        self.name = f"royal{spread_type.replace('_', '')}"

    @property
    def _right(self) -> OptionRight:
        return OptionRight.PUT if self.spread_type in {"bull_put", "bear_put"} else OptionRight.CALL

    @property
    def _is_credit(self) -> bool:
        return self.spread_type in {"bull_put", "bear_call"}

    def _skip(self, reason: str, **checks: str) -> StrategyDecision:
        return StrategyDecision(strategy=self.name, reason=reason, checks=checks)

    def build_decision(self, context: StrategyContext) -> StrategyDecision:
        regime = context.regime
        if regime is None or regime.data_quality != DataQuality.COMPLETE:
            return self._skip("MISSING_OR_INCOMPLETE_REGIME")
        if context.account is None:
            return self._skip("MISSING_ACCOUNT")
        as_of = context.as_of or regime.as_of
        short = select_quote_by_dte_and_delta(
            context.quotes,
            underlying=regime.symbol,
            right=self._right,
            target_dte=self.dte_target,
            target_delta=self.short_delta_target,
        )
        if short is None:
            return self._skip("MISSING_SHORT_LEG")
        # Long leg: same expiration, width points away (below for puts
        # in bull_put / above for calls in bear_call, etc.).
        if self.spread_type == "bull_put":
            candidates = [
                q
                for q in context.quotes
                if q.right == OptionRight.PUT
                and q.expiration == short.expiration
                and q.strike < short.strike
            ]
            target = short.strike - self.width
        elif self.spread_type == "bear_call":
            candidates = [
                q
                for q in context.quotes
                if q.right == OptionRight.CALL
                and q.expiration == short.expiration
                and q.strike > short.strike
            ]
            target = short.strike + self.width
        elif self.spread_type == "bull_call":
            candidates = [
                q
                for q in context.quotes
                if q.right == OptionRight.CALL
                and q.expiration == short.expiration
                and q.strike > short.strike
            ]
            target = short.strike + self.width
        else:  # bear_put
            candidates = [
                q
                for q in context.quotes
                if q.right == OptionRight.PUT
                and q.expiration == short.expiration
                and q.strike < short.strike
            ]
            target = short.strike - self.width
        if not candidates:
            return self._skip("MISSING_LONG_LEG")
        long = min(candidates, key=lambda q: (abs(q.strike - target), q.strike))
        quantity = context.base_quantity
        # The delta-selected leg is the *short* (sold) leg of a credit
        # spread, but the *long* (bought) leg of a debit spread: a bear put
        # buys the higher strike and sells the lower one, a bull call buys
        # the lower strike and sells the higher one. Buying the far leg
        # would invert both debit structures into net credits.
        if self._is_credit:
            legs = [
                leg_from_quote(short, OrderAction.SELL, quantity),
                leg_from_quote(long, OrderAction.BUY, quantity),
            ]
        else:
            legs = [
                leg_from_quote(short, OrderAction.BUY, quantity),
                leg_from_quote(long, OrderAction.SELL, quantity),
            ]
        premium = net_premium(legs)
        width = abs(short.strike - long.strike)
        if self._is_credit and (premium <= 0 or premium / Decimal("100") >= width):
            return self._skip("NO_NET_CREDIT", premium=str(premium), width=str(width))
        if not self._is_credit and (premium >= 0 or -premium / Decimal("100") >= width):
            return self._skip("NO_VALID_DEBIT", premium=str(premium), width=str(width))
        if self._is_credit:
            max_loss = (width - premium / Decimal("100")) * Decimal("100") * quantity
        else:
            max_loss = -premium
        intent_id, key = deterministic_ids(
            strategy=self.name, context=context, legs=legs, suffix="book"
        )
        intent = TradeIntent(
            intent_id=intent_id,
            strategy=self.name,
            account_id=context.account.account_id,
            legs=legs,
            max_loss=max_loss,
            capital_at_risk=max_loss,
            expected_premium=premium,
            created_at=as_of,
            expires_at=as_of + timedelta(days=1),
            idempotency_key=key,
            metadata={
                "book": "Royal Options Trading 101",
                "structure": self.spread_type.upper(),
                "width": str(width),
                "entry_filter": "NICHT_DEFINIERT_IM_BUCH",
                "exit": "NICHT_DEFINIERT_IM_BUCH",
            },
        )
        return StrategyDecision(
            strategy=self.name,
            intent=intent,
            checks={"quantity": str(quantity), "max_loss": str(max_loss)},
        )

    def build_intent(self, context: StrategyContext) -> TradeIntent | None:
        return self.build_decision(context).intent
