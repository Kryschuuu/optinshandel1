"""Lawrence book strategies: "How to Turn Every Friday into Payday".

Implements the Weekly Cash KaChing Formula (Ch. 7) and the supersize
Bull Call Vertical Spread (Ch. 13) as deterministic intent builders.

Book values (see docs/BOOK_STRATEGY_RULEBOOK.md):
- Long insurance put: ~120 DTE (90-120), past next earnings, 25 delta
  (35-40 risk-on); roll if delta falls below 25% (Ch. 7).
- Short weekly put: 8 DTE (Thu -> next Fri), ATM 50 delta; conservative
  variants 27 delta / 38 delta (Ch. 7).
- Risk: <=5% per trade, mostly 3% (Ch. 7/11). Max loss per contract
  = (short strike - long strike - weekly credit) * 100.
- Profit taking: bank 80% of premium (40-50% in volatile markets)
  (Ch. 11). Close long put 30 days before expiry (Ch. 8).
- Never trade through earnings; re-enter 2-3 days after (Ch. 11).
- Bull call spread supersize: net debit, max profit = width - debit,
  exit at -35% (Ch. 13). The -35% stop is a management rule encoded
  in metadata (TradeIntent has no stop field).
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
    KACHING_LONG_DELTA,
    KACHING_LONG_DTE,
    KACHING_SHORT_DELTA,
    KACHING_SHORT_DTE,
    KACHING_SPREAD_STOP_PCT,
    KACHING_TAKE_PROFIT_PCT,
    KACHING_TYPICAL_RISK_PCT,
    earnings_conflict,
    kaching_contracts_for_risk,
    kaching_max_loss_per_contract,
    select_quote_by_dte_and_delta,
)
from app.strategies.common import deterministic_ids, leg_from_quote, net_premium


class KachingStrategy:
    """Two-leg KaChing: long insurance put + short weekly put (Ch. 7).

    Both legs are built in one intent (single ticket). The long put
    must expire past the next earnings date; if an earnings event is
    known and the long put does not clear it, the decision fails
    closed. The short leg must expire before earnings.
    """

    name = "kaching"

    def __init__(
        self,
        *,
        long_delta: Decimal = KACHING_LONG_DELTA,
        short_delta: Decimal = KACHING_SHORT_DELTA,
        risk_pct: Decimal = KACHING_TYPICAL_RISK_PCT,
        take_profit_pct: Decimal = KACHING_TAKE_PROFIT_PCT,
    ) -> None:
        self.long_delta = long_delta
        self.short_delta = short_delta
        self.risk_pct = risk_pct
        self.take_profit_pct = take_profit_pct

    def _skip(self, reason: str, **checks: str) -> StrategyDecision:
        return StrategyDecision(strategy=self.name, reason=reason, checks=checks)

    def build_decision(self, context: StrategyContext) -> StrategyDecision:
        regime = context.regime
        if regime is None or regime.data_quality != DataQuality.COMPLETE:
            return self._skip("MISSING_OR_INCOMPLETE_REGIME")
        if context.account is None:
            return self._skip("MISSING_ACCOUNT")
        as_of = context.as_of or regime.as_of
        long_quote = select_quote_by_dte_and_delta(
            context.quotes,
            underlying=regime.symbol,
            right=OptionRight.PUT,
            target_dte=KACHING_LONG_DTE,
            target_delta=self.long_delta,
        )
        short_quote = select_quote_by_dte_and_delta(
            context.quotes,
            underlying=regime.symbol,
            right=OptionRight.PUT,
            target_dte=KACHING_SHORT_DTE,
            target_delta=self.short_delta,
        )
        if long_quote is None or short_quote is None:
            return self._skip(
                "MISSING_KACHING_LEGS",
                has_long=long_quote is not None,
                has_short=short_quote is not None,
            )
        if long_quote.option_symbol == short_quote.option_symbol:
            return self._skip("KACHING_LEGS_COLLIDE")
        if long_quote.strike >= short_quote.strike:
            return self._skip(
                "LONG_STRIKE_NOT_BELOW_SHORT",
                long_strike=str(long_quote.strike),
                short_strike=str(short_quote.strike),
            )
        dates = [
            e.earnings_date
            for e in context.earnings_events
            if e.symbol.upper() == regime.symbol.upper()
        ]
        # Long put must expire past the next earnings date (Ch. 7).
        if dates:
            nxt = min(d for d in dates if d > as_of.date())
            if long_quote.expiration <= nxt:
                return self._skip("LONG_PUT_NOT_PAST_EARNINGS")
        # Short leg must expire before earnings (Ch. 11).
        if earnings_conflict(dates, as_of=as_of.date(), expiration=short_quote.expiration):
            return self._skip("EARNINGS_SKIP_SHORT_LEG")
        weekly_credit = short_quote.bid
        max_loss_per_contract = kaching_max_loss_per_contract(
            short_quote.strike, long_quote.strike, weekly_credit
        )
        quantity = kaching_contracts_for_risk(
            context.account.equity, max_loss_per_contract, risk_pct=self.risk_pct
        )
        if quantity < 1:
            return self._skip(
                "RISK_BUDGET",
                max_loss_per_contract=str(max_loss_per_contract),
            )
        legs = [
            leg_from_quote(long_quote, OrderAction.BUY, quantity),
            leg_from_quote(short_quote, OrderAction.SELL, quantity),
        ]
        max_loss = quantity * max_loss_per_contract
        intent_id, key = deterministic_ids(
            strategy=self.name, context=context, legs=legs, suffix="book"
        )
        intent = TradeIntent(
            intent_id=intent_id,
            strategy=self.name,
            account_id=context.account.account_id,
            legs=legs,
            time_in_force=TimeInForce.GTC,
            max_loss=max_loss,
            capital_at_risk=max_loss,
            expected_premium=net_premium(legs),
            created_at=as_of,
            expires_at=as_of + timedelta(days=1),
            idempotency_key=key,
            profit_target_pct=self.take_profit_pct,
            metadata={
                "book": "Lawrence Weekly KaChing",
                "long_delta_target": str(self.long_delta),
                "long_dte_target": KACHING_LONG_DTE,
                "short_delta_target": str(self.short_delta),
                "short_dte_target": KACHING_SHORT_DTE,
                "risk_pct": str(self.risk_pct),
                "max_loss_per_contract": str(max_loss_per_contract),
                "close_long_put_dte": 30,
                "exit": "BANK_80_PCT_OF_WEEKLY_PREMIUM",
            },
        )
        return StrategyDecision(
            strategy=self.name,
            intent=intent,
            checks={
                "quantity": str(quantity),
                "max_loss": str(max_loss),
            },
        )

    def build_intent(self, context: StrategyContext) -> TradeIntent | None:
        return self.build_decision(context).intent


class KachingBullCallSpreadStrategy:
    """Ch. 13 supersize: bull call vertical spread (net debit).

    Buys the lower-strike call, sells the higher-strike call, same
    expiration. Max profit = width - debit; max loss = debit. The
    book's -35% stop is encoded in metadata for the managing session.
    """

    name = "kachingspread"

    def __init__(self, *, width: Decimal = Decimal("5")) -> None:
        self.width = width

    def _skip(self, reason: str, **checks: str) -> StrategyDecision:
        return StrategyDecision(strategy=self.name, reason=reason, checks=checks)

    def build_decision(self, context: StrategyContext) -> StrategyDecision:
        regime = context.regime
        if regime is None or regime.data_quality != DataQuality.COMPLETE:
            return self._skip("MISSING_OR_INCOMPLETE_REGIME")
        if context.account is None:
            return self._skip("MISSING_ACCOUNT")
        as_of = context.as_of or regime.as_of
        calls = [
            q
            for q in context.quotes
            if q.right == OptionRight.CALL
            and q.underlying_symbol.upper() == regime.symbol.upper()
        ]
        if len(calls) < 2:
            return self._skip("INSUFFICIENT_CALL_QUOTES")
        # Long leg: nearest to ATM (50 delta); short leg: width above.
        long_quote = select_quote_by_dte_and_delta(
            calls,
            underlying=regime.symbol,
            right=OptionRight.CALL,
            target_dte=30,
            target_delta=Decimal("0.50"),
        )
        if long_quote is None:
            return self._skip("MISSING_LONG_CALL")
        upper = [
            q
            for q in calls
            if q.expiration == long_quote.expiration
            and q.strike > long_quote.strike
            and q.option_symbol != long_quote.option_symbol
        ]
        if not upper:
            return self._skip("MISSING_SHORT_CALL")
        target = long_quote.strike + self.width
        short_quote = min(upper, key=lambda q: (abs(q.strike - target), q.strike))
        debit = long_quote.ask - short_quote.bid
        width = short_quote.strike - long_quote.strike
        if debit <= 0 or debit >= width:
            return self._skip("NO_VALID_DEBIT", debit=str(debit), width=str(width))
        max_loss_per_contract = debit * Decimal("100")
        quantity = (context.risk_budget / max_loss_per_contract).to_integral_value(
            rounding="ROUND_FLOOR"
        )
        if quantity < 1:
            return self._skip("RISK_BUDGET")
        legs = [
            leg_from_quote(long_quote, OrderAction.BUY, quantity),
            leg_from_quote(short_quote, OrderAction.SELL, quantity),
        ]
        intent_id, key = deterministic_ids(
            strategy=self.name, context=context, legs=legs, suffix="book"
        )
        intent = TradeIntent(
            intent_id=intent_id,
            strategy=self.name,
            account_id=context.account.account_id,
            legs=legs,
            max_loss=quantity * max_loss_per_contract,
            capital_at_risk=quantity * max_loss_per_contract,
            expected_premium=net_premium(legs),
            created_at=as_of,
            expires_at=as_of + timedelta(days=1),
            idempotency_key=key,
            metadata={
                "book": "Lawrence Weekly KaChing",
                "structure": "BULL_CALL_VERTICAL_SPREAD",
                "width": str(width),
                "debit_per_share": str(debit),
                "max_profit_per_contract": str((width - debit) * Decimal("100")),
                "stop_pct": str(KACHING_SPREAD_STOP_PCT),
                "stop_basis": "EXIT_AT_MINUS_35_PCT_OF_DEBIT",
            },
        )
        return StrategyDecision(
            strategy=self.name,
            intent=intent,
            checks={"quantity": str(quantity)},
        )

    def build_intent(self, context: StrategyContext) -> TradeIntent | None:
        return self.build_decision(context).intent
