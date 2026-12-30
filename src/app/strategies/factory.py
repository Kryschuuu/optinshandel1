from __future__ import annotations

from app.strategies.amp122 import Amp122CampaignStrategy
from app.strategies.base import Strategy
from app.strategies.playbook3535 import Playbook3535Strategy


def create_strategy(name: str) -> Strategy:
    normalized = name.strip().lower().replace("-", "").replace("_", "")
    if normalized in {"amp122", "amp1222"}:
        return Amp122CampaignStrategy()
    if normalized in {"playbook3535", "3535"}:
        return Playbook3535Strategy()
    raise ValueError(f"Unknown strategy '{name}'. Choose amp122 or playbook3535.")


STRATEGY_NAMES = ("amp122", "playbook3535")
