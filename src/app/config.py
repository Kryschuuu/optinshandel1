"""Environment configuration with a deliberately conservative default."""

from __future__ import annotations

from decimal import Decimal
from functools import lru_cache
from pathlib import Path

from pydantic import AliasChoices, Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict

from app.risk_gate.config import RiskConfig
from app.schemas import ExecutionMode

# Repository root (src/app/config.py -> parents[2]). A .env there is read even when the
# process is started from a sub-directory; a .env in the current directory still wins.
REPO_ROOT = Path(__file__).resolve().parents[2]


def _env_files() -> tuple[str, ...]:
    candidates = [REPO_ROOT / ".env", Path.cwd() / ".env"]
    unique: list[str] = []
    for candidate in candidates:
        resolved = str(candidate.resolve())
        if resolved not in unique:
            unique.append(resolved)
    return tuple(unique)


def env_file_candidates() -> tuple[str, ...]:
    """``.env`` files read by :class:`Settings`: repo root first, cwd overrides."""
    return _env_files()


class Settings(BaseSettings):
    """Flat settings make .env and container configuration easy to audit."""

    model_config = SettingsConfigDict(
        env_prefix="OPTINSHANDEL_",
        env_file=_env_files(),
        extra="ignore",
        case_sensitive=False,
        # "NAME=" means unset: it must not crash number parsing or shadow a legacy alias.
        env_ignore_empty=True,
    )

    environment: str = "alpha"
    execution_mode: ExecutionMode = Field(
        default=ExecutionMode.SHADOW_PAPER,
        validation_alias=AliasChoices("OPTINSHANDEL_EXECUTION_MODE", "EXECUTION_MODE"),
    )
    account_id: str = "sandbox"
    data_adapter: str = "mock"
    broker_adapter: str = "mock"

    # Vendor credentials are read from the environment/secret manager only.
    # SecretStr masks them in repr() and str(); never log or serialize them.
    # Massive (früher Polygon.io): MASSIVE_API_KEY; POLYGON_API_KEY stays accepted.
    massive_api_key: SecretStr | None = Field(
        default=None,
        validation_alias=AliasChoices(
            "OPTINSHANDEL_MASSIVE_API_KEY",
            "MASSIVE_API_KEY",
            "OPTINSHANDEL_POLYGON_API_KEY",
            "POLYGON_API_KEY",
        ),
    )
    massive_base_url: str = Field(
        default="https://api.massive.com",
        validation_alias=AliasChoices(
            "OPTINSHANDEL_MASSIVE_BASE_URL", "OPTINSHANDEL_POLYGON_BASE_URL"
        ),
    )
    # Sugra API (https://sugra.systems): x-api-key header. Fallback source for `--feed auto`.
    sugra_api_key: SecretStr | None = Field(
        default=None,
        validation_alias=AliasChoices("OPTINSHANDEL_SUGRA_API_KEY", "SUGRA_API_KEY"),
    )
    sugra_base_url: str = Field(
        default="https://sugra.ai",
        validation_alias=AliasChoices("OPTINSHANDEL_SUGRA_BASE_URL"),
    )
    # Rotation order for `--feed auto`. Yahoo needs no key but the optional `yfinance` package.
    data_provider_order: str = Field(
        default="massive,sugra,yahoo",
        validation_alias=AliasChoices("OPTINSHANDEL_DATA_PROVIDER_ORDER"),
    )
    # A source that failed is skipped this long, protecting quotas (Sugra free: 50 requests/day).
    provider_cooldown_seconds: float = Field(
        default=300.0,
        ge=0,
        le=86400,
        validation_alias=AliasChoices("OPTINSHANDEL_PROVIDER_COOLDOWN_SECONDS"),
    )
    alpaca_paper_api_key: SecretStr | None = Field(
        default=None,
        validation_alias=AliasChoices("OPTINSHANDEL_ALPACA_PAPER_API_KEY", "ALPACA_PAPER_API_KEY"),
    )
    alpaca_paper_api_secret: SecretStr | None = Field(
        default=None,
        validation_alias=AliasChoices(
            "OPTINSHANDEL_ALPACA_PAPER_API_SECRET", "ALPACA_PAPER_API_SECRET"
        ),
    )
    # Hard paper-only allowlist; any live host is rejected by the broker adapter.
    alpaca_paper_base_url: str = "https://paper-api.alpaca.markets"
    vendor_timeout_seconds: float = Field(default=5.0, gt=0, le=60)
    vendor_max_retries: int = Field(default=3, ge=1, le=8)

    # Read-only dashboard source for the persisted paper session state.
    paper_state_path: str = "var/paper_state.json"
    # Written by the dashboard kill switch and obeyed by `python -m app bot`.
    kill_switch_path: str = "var/kill_switch.json"

    # Paper mode: capital and bot behaviour (OPTINSHANDEL_PAPER_*).
    paper_initial_equity: Decimal = Field(default=Decimal("10000"), gt=0)
    # Maximum loss per new trade; unset = equity * risk_max_risk_per_trade_pct.
    paper_risk_budget: Decimal | None = Field(default=None, gt=0)
    journal_path: str = "var/reports/journal.html"
    # Rewrite the journal file after every bot/radar account step.
    journal_auto: bool = True
    radar_path: str = "var/radar.json"
    radar_forex: str = (
        "EURUSD,GBPUSD,USDJPY,USDCHF,AUDUSD,USDCAD,NZDUSD,EURGBP,EURJPY,EURCHF"
    )
    radar_crypto: str = "BTC,ETH,SOL,XRP,ADA,DOGE"
    radar_stocks: str = "AAPL,MSFT,NVDA,AMZN,GOOGL,META,TSLA,SAP.DE,SIE.DE,ALV.DE"
    radar_indices: str = "^GSPC,^NDX,^DJI,^GDAXI,^STOXX50E,^N225,^VIX,GC=F,SI=F,CL=F"
    radar_option_symbols: str = "SPY,QQQ,IWM,DIA,GLD,TLT,XLK,XLV,XLI,SMH"
    paper_strategy: str = "putspread"
    paper_symbol: str = "SPY"
    paper_interval_seconds: int = Field(default=900, ge=60)
    paper_target_dte: int = Field(default=35, ge=1, le=365)
    paper_spread_width: Decimal = Field(default=Decimal("5"), gt=0)
    # Operator judgement 0..1. No feed delivers it; without it the bot does not trade.
    paper_tail_risk_score: Decimal | None = Field(default=None, ge=0, le=1)
    # Replaces the derived ATM-IV / 20-day-HV ratio when set.
    paper_iv_hv_ratio: Decimal | None = Field(default=None, gt=0)
    paper_risk_free_rate: Decimal = Field(default=Decimal("0.04"), ge=0, le=Decimal("0.25"))
    paper_max_data_age_seconds: int = Field(default=1800, ge=60)

    live_approved: bool = False
    live_approval_reference: str | None = None
    live_max_notional: Decimal = Field(default=Decimal("1000"), ge=0)

    # API/Dashboard: binds to the loopback interface by default. A non-loopback
    # host requires a token (`python -m app serve` refuses to start otherwise)
    # and should still sit behind an authenticating gateway.
    api_host: str = "127.0.0.1"
    api_port: int = Field(default=8000, ge=1, le=65535)
    # Optional shared-secret gate: when set, every endpoint except /health,
    # /health/ready, /metrics and the dashboard shell requires the
    # ``X-API-Token`` header (constant-time comparison).
    api_token: SecretStr | None = Field(
        default=None,
        validation_alias=AliasChoices("OPTINSHANDEL_API_TOKEN", "API_TOKEN"),
    )
    # Simple per-client-IP request budget for /api/* (429 beyond the limit).
    api_rate_limit_per_minute: int = Field(default=120, ge=1, le=10_000)
    # Hard cap on request bodies for state-changing endpoints (413 beyond it).
    api_max_body_bytes: int = Field(default=1_000_000, ge=1024)
    audit_path: str = "var/audit/events.jsonl"

    risk_max_risk_per_trade_pct: Decimal = Field(default=Decimal("0.05"), gt=0, le=Decimal("0.10"))
    risk_max_trade_risk_amount: Decimal | None = Field(default=None, gt=0)
    risk_max_working_capital_pct: Decimal = Field(default=Decimal("0.50"), gt=0, le=Decimal("1"))
    risk_min_cash_buffer_pct: Decimal = Field(default=Decimal("0.10"), ge=0, le=Decimal("1"))
    risk_max_daily_loss_pct: Decimal = Field(default=Decimal("0.03"), gt=0, le=Decimal("1"))
    risk_max_drawdown_pct: Decimal = Field(default=Decimal("0.10"), gt=0, le=Decimal("1"))
    risk_max_spread_pct: Decimal = Field(default=Decimal("0.10"), gt=0, le=Decimal("1"))
    risk_min_volume: int = Field(default=10, ge=0)
    risk_min_open_interest: int = Field(default=20, ge=0)
    risk_earnings_block_window_days: int = Field(default=7, ge=0)
    risk_earnings_blackout_days: int = Field(default=1, ge=0)
    risk_max_regime_age_seconds: int = Field(default=900, ge=0)
    risk_kelly_fraction: Decimal = Field(default=Decimal("0.25"), gt=0, le=Decimal("1"))
    risk_max_kelly_fraction: Decimal = Field(default=Decimal("1"), gt=0, le=Decimal("1"))

    def paper_risk_budget_value(self, equity: Decimal) -> Decimal:
        return self.paper_risk_budget or equity * self.risk_max_risk_per_trade_pct

    def massive_api_key_value(self) -> str | None:
        return self.massive_api_key.get_secret_value() if self.massive_api_key else None

    def sugra_api_key_value(self) -> str | None:
        return self.sugra_api_key.get_secret_value() if self.sugra_api_key else None

    def alpaca_paper_api_key_value(self) -> str | None:
        return self.alpaca_paper_api_key.get_secret_value() if self.alpaca_paper_api_key else None

    def alpaca_paper_api_secret_value(self) -> str | None:
        return (
            self.alpaca_paper_api_secret.get_secret_value()
            if self.alpaca_paper_api_secret
            else None
        )

    def api_token_value(self) -> str | None:
        return self.api_token.get_secret_value() if self.api_token else None

    def risk_config(self) -> RiskConfig:
        return RiskConfig(
            max_risk_per_trade_pct=self.risk_max_risk_per_trade_pct,
            max_trade_risk_amount=self.risk_max_trade_risk_amount,
            max_working_capital_pct=self.risk_max_working_capital_pct,
            min_cash_buffer_pct=self.risk_min_cash_buffer_pct,
            max_daily_loss_pct=self.risk_max_daily_loss_pct,
            max_drawdown_pct=self.risk_max_drawdown_pct,
            max_spread_pct=self.risk_max_spread_pct,
            min_volume=self.risk_min_volume,
            min_open_interest=self.risk_min_open_interest,
            earnings_block_window_days=self.risk_earnings_block_window_days,
            earnings_blackout_days=self.risk_earnings_blackout_days,
            max_regime_age_seconds=self.risk_max_regime_age_seconds,
            kelly_fraction=self.risk_kelly_fraction,
            max_kelly_fraction=self.risk_max_kelly_fraction,
        )


@lru_cache
def get_settings() -> Settings:
    return Settings()
