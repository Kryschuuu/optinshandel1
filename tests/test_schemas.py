from __future__ import annotations

from datetime import datetime, timedelta
from decimal import Decimal

import pytest
from pydantic import ValidationError

from app.schemas import (
    MarketRegime,
    OptionQuote,
    OrderAction,
    OrderLeg,
    TradeIntent,
)


def test_naive_market_datetime_is_rejected():
    with pytest.raises(ValidationError):
        MarketRegime(symbol="ABC", as_of=datetime(2026, 1, 15))


def test_intent_defaults_capital_at_risk_to_conservative_max_loss(intent: TradeIntent):
    intent.capital_at_risk = None
    # Assignment validation does not run the model validator on every assignment in
    # all pydantic versions, so construct a fresh intent for the contract test.
    data = intent.model_dump()
    data["capital_at_risk"] = None
    rebuilt = TradeIntent.model_validate(data)
    assert rebuilt.capital_at_risk == rebuilt.max_loss


def test_intent_rejects_expiration_before_creation(intent: TradeIntent):
    data = intent.model_dump()
    data["expires_at"] = intent.created_at - timedelta(seconds=1)
    with pytest.raises(ValidationError):
        TradeIntent.model_validate(data)


def test_leg_requires_positive_quantity_and_multiplier(quote: OptionQuote):
    values = dict(
        option_symbol=quote.option_symbol,
        underlying_symbol=quote.underlying_symbol,
        expiration=quote.expiration,
        strike=quote.strike,
        right=quote.right,
        action=OrderAction.SELL,
        quantity=Decimal("0"),
        limit_price=quote.bid,
    )
    with pytest.raises(ValidationError):
        OrderLeg(**values)
    values["quantity"] = Decimal("1")
    values["multiplier"] = 0
    with pytest.raises(ValidationError):
        OrderLeg(**values)


def test_quote_spread_is_derived_not_trusted(quote: OptionQuote):
    assert quote.spread_pct == (quote.ask - quote.bid) / quote.mid
    assert quote.mid == Decimal("1.89")
