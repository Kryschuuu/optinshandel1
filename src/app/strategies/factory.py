from __future__ import annotations

from app.strategies.amp122 import Amp122CampaignStrategy
from app.strategies.base import Strategy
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
    raise ValueError(f"Unknown strategy '{name}'. Choose amp122, playbook3535 or putspread.")


STRATEGY_NAMES = ("amp122", "playbook3535", "putspread")
