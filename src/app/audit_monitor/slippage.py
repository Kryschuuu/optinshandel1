"""Expected-versus-actual fill and adverse-slippage accounting."""
from __future__ import annotations

from decimal import Decimal

from pydantic import BaseModel, ConfigDict, Field

from app.schemas import Fill, OrderAction, TradeIntent


class SlippageReport(BaseModel):
    model_config = ConfigDict(extra="forbid")

    expected_notional: Decimal = Decimal("0")
    actual_notional: Decimal = Decimal("0")
    # Both values are costs relative to the original intent limit price.
    # Positive = adverse, negative = price improvement.
    expected_slippage: Decimal = Decimal("0")
    actual_slippage: Decimal = Decimal("0")
    # Incremental adverse movement after the expected fill price.
    adverse_slippage: Decimal = Decimal("0")
    fills: int = Field(default=0, ge=0)


def _adverse_cost(action: OrderAction, baseline: Decimal, fill: Decimal, quantity: Decimal, multiplier: int) -> Decimal:
    difference = fill - baseline
    if action == OrderAction.SELL:
        difference = -difference
    return difference * quantity * Decimal(multiplier)


def calculate_slippage(intent: TradeIntent, fills: list[Fill]) -> SlippageReport:
    """Compare expected and actual fills without hiding incomplete fills.

    ``expected_slippage`` is the cost from the intent limit to the broker's
    expected fill price. ``actual_slippage`` is the cost from that same limit to
    the actual fill. ``adverse_slippage`` is their difference. Unfilled legs are
    visible through expected/actual notional and must be reconciled separately.
    """
    expected_notional = Decimal("0")
    actual_notional = Decimal("0")
    expected_slippage = Decimal("0")
    actual_slippage = Decimal("0")
    for leg in intent.legs:
        matching = [
            fill
            for fill in fills
            if fill.option_symbol == leg.option_symbol and fill.action == leg.action
        ]
        expected_notional += leg.limit_price * leg.quantity * Decimal(leg.multiplier)
        for fill in matching:
            expected_price = fill.expected_price if fill.expected_price is not None else leg.limit_price
            actual_notional += fill.price * fill.quantity * Decimal(leg.multiplier)
            expected_slippage += _adverse_cost(
                leg.action, leg.limit_price, expected_price, fill.quantity, leg.multiplier
            )
            actual_slippage += _adverse_cost(
                leg.action, leg.limit_price, fill.price, fill.quantity, leg.multiplier
            )
    return SlippageReport(
        expected_notional=expected_notional,
        actual_notional=actual_notional,
        expected_slippage=expected_slippage,
        actual_slippage=actual_slippage,
        adverse_slippage=actual_slippage - expected_slippage,
        fills=len(fills),
    )
