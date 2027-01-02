from __future__ import annotations

from app.strategies.amp122 import Amp122CampaignStrategy
from app.strategies.base import Strategy
from app.strategies.book_amp import Amp122BookStrategy
from app.strategies.book_kaching import KachingBullCallSpreadStrategy, KachingStrategy
from app.strategies.book_royal import RoyalVerticalSpreadStrategy
from app.strategies.book_strasse import (
    CoveredCallStrategy,
    MonthlyEtfPutStrategy,
    SetForget100Strategy,
    SmallAccountPutStrategy,
    Weekly14FridayStrategy,
    Weekly14Strategy,
    WheelPutStrategy,
)
from app.strategies.playbook3535 import Playbook3535Strategy
from app.strategies.putspread import PutSpreadStrategy


def create_strategy(name: str) -> Strategy:
    normalized = name.strip().lower().replace("-", "").replace("_", "")
    if normalized in {"amp122", "amp1222"}:
        return Amp122CampaignStrategy()
    if normalized in {"playbook3535", "3535"}:
        return Playbook3535Strategy()
    if normalized == "putspread":
        return PutSpreadStrategy()
    # Book-faithful strategies (docs/BOOK_STRATEGY_RULEBOOK.md).
    if normalized == "amp122book":
        return Amp122BookStrategy()
    if normalized == "weekly14":
        return Weekly14Strategy()
    if normalized == "weekly14friday":
        return Weekly14FridayStrategy()
    if normalized == "setforget100":
        return SetForget100Strategy()
    if normalized == "monthlyetf":
        return MonthlyEtfPutStrategy()
    if normalized == "smallaccount":
        return SmallAccountPutStrategy()
    if normalized == "coveredcall":
        return CoveredCallStrategy()
    if normalized == "wheelput":
        return WheelPutStrategy()
    if normalized == "kaching":
        return KachingStrategy()
    if normalized == "kachingspread":
        return KachingBullCallSpreadStrategy()
    if normalized == "royalbullput":
        return RoyalVerticalSpreadStrategy(spread_type="bull_put")
    if normalized == "royalbearcall":
        return RoyalVerticalSpreadStrategy(spread_type="bear_call")
    if normalized == "royalbullcall":
        return RoyalVerticalSpreadStrategy(spread_type="bull_call")
    if normalized == "royalbearput":
        return RoyalVerticalSpreadStrategy(spread_type="bear_put")
    raise ValueError(
        f"Unknown strategy '{name}'. Choose from {', '.join(STRATEGY_NAMES)}."
    )


STRATEGY_NAMES = (
    "amp122",
    "amp122book",
    "coveredcall",
    "kaching",
    "kachingspread",
    "monthlyetf",
    "playbook3535",
    "putspread",
    "royalbearcall",
    "royalbearput",
    "royalbullcall",
    "royalbullput",
    "setforget100",
    "smallaccount",
    "weekly14",
    "weekly14friday",
    "wheelput",
)
