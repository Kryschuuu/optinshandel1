"""Clamped fractional-Kelly position sizing (deterministic and non-LLM)."""
from __future__ import annotations

from decimal import ROUND_FLOOR, Decimal, InvalidOperation

from pydantic import BaseModel, ConfigDict, Field


class KellyInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    win_rate: Decimal = Field(gt=0, lt=1)
    avg_win: Decimal = Field(gt=0)
    avg_loss: Decimal = Field(gt=0)
    equity: Decimal = Field(gt=0)
    max_risk_per_trade: Decimal = Field(gt=0)
    fractional: Decimal = Field(default=Decimal("0.25"), gt=0, le=1)
    kelly_cap: Decimal = Field(default=Decimal("1"), gt=0, le=1)
    contract_multiplier: Decimal = Field(default=Decimal("1"), gt=0)


class SizingResult(BaseModel):
    model_config = ConfigDict(extra="forbid")

    units: Decimal = Field(ge=0)
    risk_amount: Decimal = Field(ge=0)
    kelly_fraction: Decimal = Field(ge=0)
    fractional_kelly_fraction: Decimal = Field(ge=0)
    reason: str = "OK"


def fractional_kelly_sizer(
    *,
    win_rate: Decimal | float | str,
    avg_win: Decimal | float | str,
    avg_loss: Decimal | float | str,
    equity: Decimal | float | str,
    max_risk_per_trade: Decimal | float | str,
    fractional: Decimal | float | str = Decimal("0.25"),
    kelly_cap: Decimal | float | str = Decimal("1"),
    contract_multiplier: Decimal | float | str = Decimal("1"),
) -> SizingResult:
    """Return a whole-contract size, never a leveraged or negative size.

    avg_win and avg_loss are per contract in account currency.  Kelly is
    max(0, p - (1-p)/(avg_win/avg_loss)); the result is capped by kelly_cap,
    the fractional setting and the explicit trade risk budget.
    """
    try:
        data = KellyInput(
            win_rate=Decimal(str(win_rate)),
            avg_win=Decimal(str(avg_win)),
            avg_loss=Decimal(str(avg_loss)),
            equity=Decimal(str(equity)),
            max_risk_per_trade=Decimal(str(max_risk_per_trade)),
            fractional=Decimal(str(fractional)),
            kelly_cap=Decimal(str(kelly_cap)),
            contract_multiplier=Decimal(str(contract_multiplier)),
        )
        b = data.avg_win / data.avg_loss
        raw_kelly = data.win_rate - (Decimal("1") - data.win_rate) / b
        kelly = min(max(raw_kelly, Decimal("0")), data.kelly_cap)
        fractional_kelly = kelly * data.fractional
        risk_budget = min(
            data.equity * fractional_kelly,
            data.max_risk_per_trade,
        )
        risk_per_contract = data.avg_loss * data.contract_multiplier
        units = (risk_budget / risk_per_contract).to_integral_value(rounding=ROUND_FLOOR)
        units = max(Decimal("0"), units)
        return SizingResult(
            units=units,
            risk_amount=units * risk_per_contract,
            kelly_fraction=kelly,
            fractional_kelly_fraction=fractional_kelly,
        )
    except (InvalidOperation, ValueError, TypeError, ZeroDivisionError):
        # Sizing is fail-closed too: malformed statistics must not create a ticket.
        return SizingResult(
            units=Decimal("0"),
            risk_amount=Decimal("0"),
            kelly_fraction=Decimal("0"),
            fractional_kelly_fraction=Decimal("0"),
            reason="INVALID_INPUT_ZERO_SIZE",
        )


# Descriptive alias for callers that prefer a verb.
size_position = fractional_kelly_sizer
