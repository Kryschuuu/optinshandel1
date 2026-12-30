from __future__ import annotations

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
