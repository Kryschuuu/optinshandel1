from __future__ import annotations

from decimal import Decimal

import pytest

from app.config import Settings
from app.schemas import ExecutionMode


def test_execution_mode_default_is_shadow(monkeypatch):
    monkeypatch.delenv("EXECUTION_MODE", raising=False)
    monkeypatch.delenv("OPTINSHANDEL_EXECUTION_MODE", raising=False)
    assert Settings(_env_file=None).execution_mode == ExecutionMode.SHADOW_PAPER


def test_plain_execution_mode_env_is_supported(monkeypatch):
    monkeypatch.delenv("OPTINSHANDEL_EXECUTION_MODE", raising=False)
    monkeypatch.setenv("EXECUTION_MODE", "PAPER")
    assert Settings(_env_file=None).execution_mode == ExecutionMode.PAPER


def test_max_trade_risk_amount_is_wired_into_risk_config():
    """Fix: the absolute per-trade cap documented in docs/RISK_GATE.md was not
    configurable via Settings — risk_config() silently dropped it."""
    from decimal import Decimal

    default = Settings(_env_file=None).risk_config()
    assert default.max_trade_risk_amount is None

    settings = Settings(_env_file=None, risk_max_trade_risk_amount=Decimal("250"))
    assert settings.risk_config().max_trade_risk_amount == Decimal("250")


def test_max_trade_risk_amount_env_var_is_accepted(monkeypatch):
    monkeypatch.setenv("OPTINSHANDEL_RISK_MAX_TRADE_RISK_AMOUNT", "500")
    settings = Settings(_env_file=None)
    assert settings.risk_config().max_trade_risk_amount == Decimal("500")


def test_max_trade_risk_amount_rejects_non_positive(monkeypatch):
    monkeypatch.setenv("OPTINSHANDEL_RISK_MAX_TRADE_RISK_AMOUNT", "0")
    with pytest.raises(ValueError):
        Settings(_env_file=None)
