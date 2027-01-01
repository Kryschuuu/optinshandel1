from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from decimal import Decimal

import pytest

from app.schemas import (
    AccountState,
    AgentLoopState,
    MarketRegime,
    OptionQuote,
    OptionRight,
    OrderAction,
    OrderLeg,
    RiskContext,
    StrategyContext,
    TradeIntent,
)

NOW = datetime(2026, 1, 15, 12, 0, tzinfo=UTC)
EXPIRATION = date(2026, 2, 20)


@pytest.fixture
def market_time() -> datetime:
    return NOW


@pytest.fixture
def account() -> AccountState:
    return AccountState(
        account_id="sandbox",
        equity=Decimal("100000"),
        cash=Decimal("90000"),
        margin_used=Decimal("0"),
        working_capital=Decimal("100000"),
        daily_pnl=Decimal("0"),
        day_start_equity=Decimal("100000"),
        peak_equity=Decimal("100000"),
        as_of=NOW,
    )


@pytest.fixture
def regime() -> MarketRegime:
    return MarketRegime(
        symbol="ABC",
        as_of=NOW,
        iv_20d_hv_ratio=Decimal("1.20"),
        tail_risk_score=Decimal("0.20"),
        red_day=False,
    )


@pytest.fixture
def quote() -> OptionQuote:
    return OptionQuote(
        option_symbol="ABC_20260220_P100",
        underlying_symbol="ABC",
        expiration=EXPIRATION,
        strike=Decimal("100"),
        right=OptionRight.PUT,
        bid=Decimal("1.80"),
        ask=Decimal("1.98"),
        delta=Decimal("-0.35"),
        iv=Decimal("0.30"),
        volume=100,
        open_interest=200,
        underlying_price=Decimal("100"),
        as_of=NOW,
    )


@pytest.fixture
def intent(quote: OptionQuote) -> TradeIntent:
    leg = OrderLeg(
        option_symbol=quote.option_symbol,
        underlying_symbol=quote.underlying_symbol,
        expiration=quote.expiration,
        strike=quote.strike,
        right=quote.right,
        action=OrderAction.SELL,
        quantity=Decimal("1"),
        limit_price=quote.bid,
    )
    return TradeIntent(
        intent_id="intent-1",
        strategy="test",
        account_id="sandbox",
        legs=[leg],
        max_loss=Decimal("1000"),
        capital_at_risk=Decimal("1000"),
        expected_premium=Decimal("180"),
        created_at=NOW,
        expires_at=NOW + timedelta(days=1),
        idempotency_key="intent-1-key",
    )


@pytest.fixture
def context(account: AccountState, regime: MarketRegime, quote: OptionQuote) -> RiskContext:
    return RiskContext(
        account=account,
        regime=regime,
        quotes=[quote],
        as_of=NOW,
        agent_loop=AgentLoopState(),
    )


@pytest.fixture
def research_context(account: AccountState, regime: MarketRegime, quote: OptionQuote) -> StrategyContext:
    large_account = account.model_copy(
        update={
            "equity": Decimal("1000000"),
            "cash": Decimal("900000"),
            "working_capital": Decimal("1000000"),
            "day_start_equity": Decimal("1000000"),
            "peak_equity": Decimal("1000000"),
        }
    )
    return StrategyContext(
        account=large_account,
        regime=regime,
        quotes=[quote],
        as_of=NOW,
        risk_budget=Decimal("20000"),
        base_quantity=Decimal("1"),
    )


@pytest.fixture(autouse=True)
def _isolate_settings_cache():
    """get_settings() is process-cached; reset it so env-driven tests stay independent."""
    from app.config import get_settings

    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


_VENDOR_ENV_NAMES = (
    "MASSIVE_API_KEY",
    "OPTINSHANDEL_MASSIVE_API_KEY",
    "POLYGON_API_KEY",
    "OPTINSHANDEL_POLYGON_API_KEY",
    "ALPACA_PAPER_API_KEY",
    "OPTINSHANDEL_ALPACA_PAPER_API_KEY",
    "ALPACA_PAPER_API_SECRET",
    "OPTINSHANDEL_ALPACA_PAPER_API_SECRET",
)


@pytest.fixture(autouse=True)
def _hermetic_settings(monkeypatch, tmp_path):
    """Tests must not read a developer's real .env or inherit vendor keys from the shell.

    Tests that need a .env read it explicitly via ``Settings(_env_file=path)``.
    """
    from app.config import Settings

    monkeypatch.setitem(Settings.model_config, "env_file", None)
    for name in _VENDOR_ENV_NAMES:
        monkeypatch.delenv(name, raising=False)
    # Only Massive by default: the fallback sources (Sugra, Yahoo) are reached only by tests
    # that set the order explicitly, so no test contacts Yahoo or Sugra by accident.
    monkeypatch.setenv("OPTINSHANDEL_DATA_PROVIDER_ORDER", "massive")
    # The older paper tests use the large demo account and the cash-secured strategy.
    monkeypatch.setenv("OPTINSHANDEL_PAPER_INITIAL_EQUITY", "1000000")
    monkeypatch.setenv("OPTINSHANDEL_PAPER_RISK_BUDGET", "20000")
    monkeypatch.setenv("OPTINSHANDEL_PAPER_STRATEGY", "playbook3535")
    # The dashboard kill switch must not leak between tests through the shared file.
    monkeypatch.setenv("OPTINSHANDEL_KILL_SWITCH_PATH", str(tmp_path / "kill_switch.json"))
    # Never touch the developer's real paper session or radar report in var/.
    monkeypatch.setenv("OPTINSHANDEL_PAPER_STATE_PATH", str(tmp_path / "paper_state.json"))
    monkeypatch.setenv("OPTINSHANDEL_RADAR_PATH", str(tmp_path / "radar.json"))
    monkeypatch.setenv("OPTINSHANDEL_JOURNAL_PATH", str(tmp_path / "journal.html"))
