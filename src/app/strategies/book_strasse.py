"""Strasse book strategies: "Options Trading Income Backed by 5 Years of Data".

Implements Ch. 11 (Monthly ETF Put), Ch. 12 (Covered Calls), Ch. 13
(Wheel), Ch. 14 (Weekly Puts), Ch. 16 (Set and Forget 100 Days) and
Ch. 18 (Small-Account Put) as deterministic intent builders.

Book values (see docs/BOOK_STRATEGY_RULEBOOK.md for citations):
- IV/RV filter: sell only when IV >= 20-day realized vol (Ch. 7).
- Red-day sizing: 3 units after a red day, else 1 (Ch. 7).
- Units: 1% of equity in cash collateral (Ch. 14-16); Friday-only
  variants use 5% / 15% (Ch. 14). Whole contracts only (Ch. 18).
- Exits: weekly 14 DTE holds to expiry (Ch. 5/14); 35 DTE takes 35%
  (Ch. 15, already in ``playbook3535``); 100 DTE takes 20% (Ch. 16);
  small-account takes 50% (Ch. 18).
- Earnings inside the trade always block (Ch. 19; backtests could not
  model earnings, live rules must skip).

The existing ``playbook3535`` strategy is the Ch. 15 playbook with a
deliberately conservative adaptation (red-day multiplier 0.5 instead
of the book's 3x, 25% cash cap). It is kept unchanged; this module
implements the book-faithful 3x sizing via ``weekly14``/``setforget100``.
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
    DTE_LONG,
    DTE_MONTHLY,
    DTE_WEEKLY,
    FRIDAY_RED_DAY_MULTIPLIER,
    FRIDAY_UNIT_PCT,
    RED_DAY_MULTIPLIER,
    TP_100D,
    TP_SMALL_ACCOUNT,
    UNIT_PCT,
    earnings_conflict,
    iv_rv_filter_passes,
    red_day_units,
    select_quote_by_dte_and_delta,
    short_put_max_loss_per_contract,
    whole_contracts_for_cash,
)
from app.strategies.common import deterministic_ids, leg_from_quote


class _CashSecuredPutBase:
    """Shared cash-secured short-put builder (Strasse Ch. 14-16, 18)."""

    name = "book-put"
    target_delta = Decimal("0.35")
    target_dte = DTE_WEEKLY
    take_profit_pct: Decimal | None = None
    unit_pct = UNIT_PCT
    red_day_multiplier = RED_DAY_MULTIPLIER
    require_iv_filter = True
    require_earnings_block = True

    def _skip(self, reason: str, **checks: str) -> StrategyDecision:
        return StrategyDecision(strategy=self.name, reason=reason, checks=checks)

    def build_decision(self, context: StrategyContext) -> StrategyDecision:
        regime = context.regime
        if regime is None or regime.data_quality != DataQuality.COMPLETE:
            return self._skip("MISSING_OR_INCOMPLETE_REGIME")
        if self.require_iv_filter:
            if regime.iv_20d_hv_ratio is None:
                return self._skip("MISSING_IV_HV_DATA")
            if not iv_rv_filter_passes(regime.iv_20d_hv_ratio):
                return self._skip(
                    "IV_BELOW_20D_HV", iv_20d_hv_ratio=str(regime.iv_20d_hv_ratio)
                )
        if context.account is None:
            return self._skip("MISSING_ACCOUNT")
        as_of = context.as_of or regime.as_of
        quote = select_quote_by_dte_and_delta(
            context.quotes,
            underlying=regime.symbol,
            right=OptionRight.PUT,
            target_dte=self.target_dte,
            target_delta=self.target_delta,
        )
        if quote is None:
            return self._skip("MISSING_TARGET_PUT")
        if self.require_earnings_block:
            dates = [
                e.earnings_date
                for e in context.earnings_events
                if e.symbol.upper() == regime.symbol.upper()
            ]
            if earnings_conflict(dates, as_of=as_of.date(), expiration=quote.expiration):
                return self._skip("EARNINGS_SKIP", option=quote.option_symbol)
        units = red_day_units(regime.red_day, multiplier=self.red_day_multiplier)
        cash = context.account.equity * self.unit_pct * units
        quantity = whole_contracts_for_cash(cash, quote.strike)
        if quantity < 1:
            return self._skip(
                "UNIT_BELOW_ONE_CONTRACT",
                cash=str(cash),
                strike=str(quote.strike),
            )
        leg = leg_from_quote(quote, OrderAction.SELL, quantity)
        credit = quote.bid
        max_loss = quantity * short_put_max_loss_per_contract(quote.strike, credit)
        capital_at_risk = quantity * quote.strike * Decimal("100")
        intent_id, key = deterministic_ids(
            strategy=self.name, context=context, legs=[leg], suffix="book"
        )
        intent = TradeIntent(
            intent_id=intent_id,
            strategy=self.name,
            account_id=context.account.account_id,
            legs=[leg],
            time_in_force=TimeInForce.GTC if self.take_profit_pct else TimeInForce.DAY,
            max_loss=max_loss,
            capital_at_risk=capital_at_risk,
            expected_premium=leg.notional,
            created_at=as_of,
            expires_at=as_of + timedelta(days=1),
            idempotency_key=key,
            profit_target_pct=self.take_profit_pct,
            metadata={
                "book": "Strasse Income (5 Years of Data)",
                "delta_target": str(self.target_delta),
                "dte_target": self.target_dte,
                "iv_20d_hv_ratio": str(regime.iv_20d_hv_ratio),
                "red_day": regime.red_day,
                "units": str(units),
                "unit_pct": str(self.unit_pct),
                "exit": "HOLD_TO_EXPIRY" if self.take_profit_pct is None else "GTC_TAKE_PROFIT",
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
            },
        )

    def build_intent(self, context: StrategyContext) -> TradeIntent | None:
        return self.build_decision(context).intent


class Weekly14Strategy(_CashSecuredPutBase):
    """Ch. 14: 35-delta, ~14 DTE, hold to expiry, 1% units (3x red day)."""

    name = "weekly14"
    target_delta = Decimal("0.35")
    target_dte = DTE_WEEKLY
    take_profit_pct = None


class Weekly14FridayStrategy(_CashSecuredPutBase):
    """Ch. 14 Friday-only variant: 5% units, 15% after a red day."""

    name = "weekly14friday"
    target_delta = Decimal("0.35")
    target_dte = DTE_WEEKLY
    take_profit_pct = None
    unit_pct = FRIDAY_UNIT_PCT
    red_day_multiplier = FRIDAY_RED_DAY_MULTIPLIER


class SetForget100Strategy(_CashSecuredPutBase):
    """Ch. 16: 30-delta, ~100 DTE, GTC buyback at 20% profit, 1% units."""

    name = "setforget100"
    target_delta = Decimal("0.30")
    target_dte = DTE_LONG
    take_profit_pct = TP_100D


class MonthlyEtfPutStrategy(_CashSecuredPutBase):
    """Ch. 11: 30-delta, ~30 DTE, hold to expiry, one contract per month.

    Sizing differs from the six-name strategies: the whole account is
    cash collateral for a single position (no borrowing). Implemented
    as one contract per signal; the caller decides the cadence.
    """

    name = "monthlyetf"
    target_delta = Decimal("0.30")
    target_dte = DTE_MONTHLY
    take_profit_pct = None
    unit_pct = Decimal("1")

    def build_decision(self, context: StrategyContext) -> StrategyDecision:
        # One contract at a time: cap quantity at 1 regardless of equity.
        decision = super().build_decision(context)
        if decision.intent is not None:
            decision.intent.legs[0].quantity = Decimal("1")
            decision.intent.max_loss = short_put_max_loss_per_contract(
                decision.intent.legs[0].strike, decision.intent.legs[0].limit_price
            )
            decision.intent.capital_at_risk = (
                decision.intent.legs[0].strike * Decimal("100")
            )
        return decision


class SmallAccountPutStrategy(_CashSecuredPutBase):
    """Ch. 18 small-account put: 30-delta, 30 DTE, take 50%, whole contracts.

    One put at a time with the IV filter. Quantity is capped by the
    risk budget (whole contracts); the caller enforces one-at-a-time.
    """

    name = "smallaccount"
    target_delta = Decimal("0.30")
    target_dte = DTE_MONTHLY
    take_profit_pct = TP_SMALL_ACCOUNT
    unit_pct = Decimal("1")


class CoveredCallStrategy:
    """Ch. 12: sell one ~20-delta call per 100 shares, ~45 DTE.

    Requires ``context.metadata = {"shares": N, "cost_basis": X}``.
    The strike must be at or above cost basis (Book 5 rule, Ch. 12/13);
    otherwise the decision fails closed. Conservative variant: 15 delta
    (``delta_target=0.15``). No IV filter is defined for this strategy
    in the book, so none is enforced.
    """

    name = "coveredcall"

    def __init__(self, *, delta_target: Decimal = Decimal("0.20"), target_dte: int = 45) -> None:
        self.delta_target = delta_target
        self.target_dte = target_dte

    def _skip(self, reason: str, **checks: str) -> StrategyDecision:
        return StrategyDecision(strategy=self.name, reason=reason, checks=checks)

    def build_decision(self, context: StrategyContext) -> StrategyDecision:
        regime = context.regime
        if regime is None or regime.data_quality != DataQuality.COMPLETE:
            return self._skip("MISSING_OR_INCOMPLETE_REGIME")
        shares = context.metadata.get("shares")
        basis = context.metadata.get("cost_basis")
        if shares is None or basis is None:
            return self._skip("MISSING_SHARES_OR_BASIS")
        shares_dec = Decimal(str(shares))
        basis_dec = Decimal(str(basis))
        contracts = (shares_dec / Decimal("100")).to_integral_value(rounding="ROUND_FLOOR")
        if contracts < 1:
            return self._skip("LESS_THAN_100_SHARES")
        as_of = context.as_of or regime.as_of
        quote = select_quote_by_dte_and_delta(
            context.quotes,
            underlying=regime.symbol,
            right=OptionRight.CALL,
            target_dte=self.target_dte,
            target_delta=self.delta_target,
        )
        if quote is None:
            return self._skip("MISSING_TARGET_CALL")
        if quote.strike < basis_dec:
            return self._skip(
                "STRIKE_BELOW_COST_BASIS",
                strike=str(quote.strike),
                cost_basis=str(basis_dec),
            )
        dates = [
            e.earnings_date
            for e in context.earnings_events
            if e.symbol.upper() == regime.symbol.upper()
        ]
        if earnings_conflict(dates, as_of=as_of.date(), expiration=quote.expiration):
            return self._skip("EARNINGS_SKIP", option=quote.option_symbol)
        leg = leg_from_quote(quote, OrderAction.SELL, contracts)
        intent_id, key = deterministic_ids(
            strategy=self.name, context=context, legs=[leg], suffix="book"
        )
        intent = TradeIntent(
            intent_id=intent_id,
            strategy=self.name,
            account_id=context.account.account_id if context.account else "sandbox",
            legs=[leg],
            max_loss=Decimal("1"),
            capital_at_risk=Decimal("1"),
            expected_premium=leg.notional,
            created_at=as_of,
            expires_at=as_of + timedelta(days=1),
            idempotency_key=key,
            metadata={
                "book": "Strasse Income (5 Years of Data)",
                "delta_target": str(self.delta_target),
                "dte_target": self.target_dte,
                "shares": str(shares_dec),
                "cost_basis": str(basis_dec),
                "max_loss_basis": "COVERED_BY_SHARES_MAX_LOSS_IS_SHARES_DOWNSIDE",
            },
        )
        return StrategyDecision(
            strategy=self.name,
            intent=intent,
            checks={"quantity": str(contracts)},
        )

    def build_intent(self, context: StrategyContext) -> TradeIntent | None:
        return self.build_decision(context).intent


class WheelPutStrategy:
    """Ch. 13 Wheel legs: 30-delta put (~30 DTE) or call above cost basis.

    ``context.metadata["wheel_mode"]`` selects the leg:
    - ``"PUT"`` (default): sell 30-delta put, hold to expiry; assignment
      starts the call leg.
    - ``"CALL"``: sell a 30-day call at ``max(30-delta, cost basis)``;
      requires ``cost_basis`` in metadata. Never below basis (Ch. 13:
      won on 45/52 names).
    """

    name = "wheelput"

    def _skip(self, reason: str, **checks: str) -> StrategyDecision:
        return StrategyDecision(strategy=self.name, reason=reason, checks=checks)

    def build_decision(self, context: StrategyContext) -> StrategyDecision:
        regime = context.regime
        if regime is None or regime.data_quality != DataQuality.COMPLETE:
            return self._skip("MISSING_OR_INCOMPLETE_REGIME")
        mode = str(context.metadata.get("wheel_mode", "PUT")).upper()
        if mode not in {"PUT", "CALL"}:
            return self._skip("UNKNOWN_WHEEL_MODE", mode=mode)
        if context.account is None:
            return self._skip("MISSING_ACCOUNT")
        as_of = context.as_of or regime.as_of
        right = OptionRight.PUT if mode == "PUT" else OptionRight.CALL
        quote = select_quote_by_dte_and_delta(
            context.quotes,
            underlying=regime.symbol,
            right=right,
            target_dte=30,
            target_delta=Decimal("0.30"),
        )
        if quote is None:
            return self._skip("MISSING_TARGET_OPTION")
        if mode == "CALL":
            basis = context.metadata.get("cost_basis")
            if basis is None:
                return self._skip("MISSING_COST_BASIS")
            if quote.strike < Decimal(str(basis)):
                return self._skip(
                    "STRIKE_BELOW_COST_BASIS",
                    strike=str(quote.strike),
                    cost_basis=str(basis),
                )
        dates = [
            e.earnings_date
            for e in context.earnings_events
            if e.symbol.upper() == regime.symbol.upper()
        ]
        if earnings_conflict(dates, as_of=as_of.date(), expiration=quote.expiration):
            return self._skip("EARNINGS_SKIP", option=quote.option_symbol)
        quantity = Decimal("1")
        leg = leg_from_quote(quote, OrderAction.SELL, quantity)
        if mode == "PUT":
            max_loss = short_put_max_loss_per_contract(quote.strike, quote.bid)
            capital = quote.strike * Decimal("100")
        else:
            # Covered by shares; placeholder cap keeps the intent valid.
            max_loss = Decimal("1")
            capital = Decimal("1")
        intent_id, key = deterministic_ids(
            strategy=self.name, context=context, legs=[leg], suffix="book"
        )
        intent = TradeIntent(
            intent_id=intent_id,
            strategy=self.name,
            account_id=context.account.account_id,
            legs=[leg],
            max_loss=max_loss,
            capital_at_risk=capital,
            expected_premium=leg.notional,
            created_at=as_of,
            expires_at=as_of + timedelta(days=1),
            idempotency_key=key,
            metadata={
                "book": "Strasse Income (5 Years of Data)",
                "wheel_mode": mode,
                "delta_target": "0.30",
                "dte_target": 30,
                "exit": "HOLD_TO_EXPIRY",
            },
        )
        return StrategyDecision(
            strategy=self.name,
            intent=intent,
            checks={"quantity": str(quantity)},
        )

    def build_intent(self, context: StrategyContext) -> TradeIntent | None:
        return self.build_decision(context).intent
