"""Small deterministic demo dataset; not market data or a performance claim."""
from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from decimal import Decimal

from app.schemas import (
    MarketRegime,
    MarketSnapshot,
    OptionQuote,
    OptionRight,
)


def make_demo_snapshots() -> list[MarketSnapshot]:
    start = datetime(2026, 1, 15, 12, 0, tzinfo=UTC)
    expiration = date(2026, 2, 20)
    snapshots = []
    put_prices = [(Decimal("1.80"), Decimal("1.98")), (Decimal("1.20"), Decimal("1.30")), (Decimal("0.60"), Decimal("0.70"))]
    for index in range(3):
        as_of = start + timedelta(days=index)
        regime = MarketRegime(
            symbol="ABC",
            as_of=as_of,
            source="demo",
            iv_20d_hv_ratio=Decimal("1.20"),
            tail_risk_score=Decimal("0.20"),
            red_day=False,
        )
        bid, ask = put_prices[index]
        quotes = [
            OptionQuote(
                option_symbol="ABC_20260220_P100",
                underlying_symbol="ABC",
                expiration=expiration,
                strike=Decimal("100"),
                right=OptionRight.PUT,
                bid=bid,
                ask=ask,
                delta=Decimal("-0.35"),
                iv=Decimal("0.30"),
                volume=100,
                open_interest=200,
                underlying_price=Decimal("100"),
                as_of=as_of,
                source="demo",
            )
        ]
        # Long leg of the put spread (playbook3535 still picks the 35-delta put above).
        long_bid, long_ask = (
            (Decimal("0.75"), Decimal("0.80")),
            (Decimal("0.55"), Decimal("0.58")),
            (Decimal("0.40"), Decimal("0.43")),
        )[index]
        quotes.append(
            quotes[0].model_copy(
                update={
                    "option_symbol": "ABC_20260220_P95",
                    "strike": Decimal("95"),
                    "bid": long_bid,
                    "ask": long_ask,
                    "delta": Decimal("-0.20"),
                }
            )
        )
        for delta, strike in ((Decimal("0.35"), 100), (Decimal("0.20"), 90), (Decimal("0.30"), 95), (Decimal("0.40"), 105), (Decimal("0.50"), 110)):
            quotes.append(
                OptionQuote(
                    option_symbol=f"ABC_20260220_C{strike}",
                    underlying_symbol="ABC",
                    expiration=expiration,
                    strike=Decimal(strike),
                    right=OptionRight.CALL,
                    bid=Decimal("1.80") - Decimal(index) * Decimal("0.20"),
                    ask=Decimal("1.90") - Decimal(index) * Decimal("0.20"),
                    delta=delta,
                    iv=Decimal("0.30"),
                    volume=100,
                    open_interest=200,
                    underlying_price=Decimal("100"),
                    as_of=as_of,
                    source="demo",
                )
            )
        snapshots.append(
            MarketSnapshot(
                symbol="ABC", as_of=as_of, regime=regime, quotes=quotes, source="demo"
            )
        )
    return snapshots
