"""Two-year benchmark: synthetic data generation, varied backtests, reports.

This module implements the reproducible 2-year backtest described in
``docs/BACKTEST_2Y.md``. It has three parts:

1. **Synthetic data generation** (:func:`generate_snapshots`): weekly Friday
   snapshots for liquid US ETFs (SPY, QQQ, IWM) from 2025-01-03 to
   2026-12-25. Underlying prices follow a two-regime geometric Brownian
   motion (calm/bull vs. stress/bear, Markov switching, seeded RNG);
   option chains are priced with Black-Scholes including an IV smile.
   The output uses the exact ``MarketSnapshot`` schema the backtest engine
   and risk gate consume, so real historical snapshots (e.g. from
   Polygon/Massive) can be dropped in without code changes.

2. **Varied backtests** (:func:`run_benchmark`): every registered strategy
   runs on every market in five variants — full-period baseline with
   costs, cost-free sensitivity, chronological train/test split
   (2025 train, 2026 test), and crash/spike stress shocks — plus a
   post-hoc regime and monthly analysis of the baseline trades.

3. **Reports** (:func:`write_reports`): ``summary.json`` (machine
   readable), ``summary.md`` (German tables), ``trades.csv`` and
   per-run equity-curve SVGs.

Honest framing: the generated data is **synthetic and illustrative**. It
validates the pipeline and allows relative strategy comparison under
identical, controlled conditions; it is not real market data and not a
performance claim. Real backtests require licensed historical option
data (see ``docs/BACKTEST_2Y.md``).
"""

from __future__ import annotations

import csv
import json
import math
import random
import statistics
from collections import Counter, defaultdict
from collections.abc import Mapping
from datetime import UTC, date, datetime, time, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

from app.backtest.models import BacktestResult
from app.backtest.stats import (
    annualized_sharpe,
    bootstrap_mean_ci,
    deflated_sharpe_ratio,
    percentile,
    periodic_returns,
    probability_of_backtest_overfitting,
    sharpe_ratio,
    summarize_distribution,
)
from app.backtest.suite import BacktestSuite, stress_result
from app.charts import line_chart
from app.research_agent import AntiOverfittingGuard
from app.risk_gate import RiskGate
from app.schemas import (
    DataQuality,
    MarketRegime,
    MarketSnapshot,
    OptionQuote,
    OptionRight,
    OrderAction,
    RegimeState,
    StrategyContext,
    TradeIntent,
)
from app.strategies.base import StrategyDecision
from app.strategies.common import deterministic_ids, leg_from_quote, net_premium
from app.strategies.factory import STRATEGY_NAMES, create_strategy

# ---------------------------------------------------------------------------
# Benchmark universe and calendar
# ---------------------------------------------------------------------------

#: Recommended benchmark markets (see docs/BACKTEST_2Y.md for the rationale):
#: SPY/QQQ/IWM are the most liquid US ETF options with weekly expirations.
MARKETS: dict[str, float] = {"SPY": 500.0, "QQQ": 550.0, "IWM": 220.0}

START_DATE = date(2025, 1, 3)  # first Friday of 2025
END_DATE = date(2026, 12, 31)  # last day of 2026
TRAIN_END = datetime(2025, 12, 31, 23, 59, 59, tzinfo=UTC)
TEST_START = datetime(2026, 1, 1, tzinfo=UTC)

SNAPSHOT_TIME = time(16, 0, tzinfo=UTC)
RISK_FREE_RATE = 0.04

#: Expirations are anchored on real Fridays (US equity options expire on
#: Fridays), not on "days since snapshot". Files: a contract entered on any
#: day keeps existing until its Friday, so the engine can close it at the
#: next snapshot. A relative grid would shift every day and break persistence.
EXPIRY_MAX_DAYS = 105
#: Fixed absolute strike grid (multiples of STRIKE_STEP within
#: [STRIKE_WINDOW_LOW, STRIKE_WINDOW_HIGH] x spot), like a real chain.
#: Moneyness-relative strikes would shift with spot and break contract
#: persistence across snapshots.
STRIKE_STEP = 5.0
STRIKE_WINDOW_LOW = 0.85
STRIKE_WINDOW_HIGH = 1.15
#: Snapshot granularity. ``daily`` is the default for execution realism:
#: with weekly snapshots a 35 % profit target or a stop can only be checked
#: once a week, so intraweek exits are invisible.
FREQUENCIES = ("daily", "weekly")

SOURCE = "synthetic-benchmark"

# Two-regime GBM parameters (annualised). Stress is *rare and clustered*
# (asymmetric switching): an even 50/50 split would build a permanent bear
# market and make every put-selling strategy look broken. Stationary
# distribution: ~9 % stress, expected drift ~7.7 %/yr, vol ~16.5 % — roughly
# long-run US equity index characteristics.
_CALM_DRIFT, _CALM_VOL = 0.12, 0.14
_STRESS_DRIFT, _STRESS_VOL = -0.35, 0.32
_CALM_TO_STRESS_PROB = 0.015  # per week (~9 % of all weeks in stress)
_STRESS_TO_CALM_PROB = 0.15  # per week (~7 weeks average stress episode)

# Default run parameters (documented in docs/BACKTEST_2Y.md).
DEFAULT_INITIAL_EQUITY = Decimal("10000000")
DEFAULT_RISK_BUDGET = Decimal("200000")
DEFAULT_FEE_PER_LEG = Decimal("0.65")
DEFAULT_SLIPPAGE_BPS = Decimal("2")
DEFAULT_SHOCK_PCT = Decimal("0.01")
#: Hard cap on holding time (~175 days) so pathological cases still close.
MAX_HOLDING_BARS = 25
#: Exit policy used by the primary benchmark variant. The strategy intents
#: carry their own book-derived ``profit_target_pct``, so the engine only
#: adds stop loss (full defined risk), expiry and the holding cap.
EXIT_KWARGS: dict[str, Any] = {
    "exit_policy": "hold_until_exit",
    "stop_loss_pct": Decimal("1"),
    "close_at_expiry_dte": 0,
    "max_holding_bars": MAX_HOLDING_BARS,
}


# ---------------------------------------------------------------------------
# Black-Scholes (deterministic, dependency-free)
# ---------------------------------------------------------------------------


def _norm_cdf(value: float) -> float:
    return 0.5 * (1.0 + math.erf(value / math.sqrt(2.0)))


def black_scholes(
    spot: float, strike: float, years: float, iv: float, rate: float, right: OptionRight
) -> tuple[float, float]:
    """Return (price, delta) for a European option without dividends."""
    if years <= 0 or iv <= 0:
        intrinsic = max(spot - strike, 0.0) if right == OptionRight.CALL else max(strike - spot, 0.0)
        delta = 1.0 if (right == OptionRight.CALL and spot > strike) else (
            -1.0 if (right == OptionRight.PUT and spot < strike) else 0.0
        )
        return intrinsic, delta
    sqrt_t = math.sqrt(years)
    d1 = (math.log(spot / strike) + (rate + 0.5 * iv * iv) * years) / (iv * sqrt_t)
    d2 = d1 - iv * sqrt_t
    discount = math.exp(-rate * years)
    if right == OptionRight.CALL:
        return spot * _norm_cdf(d1) - strike * discount * _norm_cdf(d2), _norm_cdf(d1)
    return strike * discount * _norm_cdf(-d2) - spot * _norm_cdf(-d1), _norm_cdf(d1) - 1.0


# ---------------------------------------------------------------------------
# Synthetic data generation
# ---------------------------------------------------------------------------


def fridays(start: date = START_DATE, end: date = END_DATE) -> list[date]:
    """All Fridays in [start, end] for weekly snapshots."""
    days = []
    current = start
    while current <= end:
        days.append(current)
        current += timedelta(days=7)
    return days


def trading_days(start: date = START_DATE, end: date = END_DATE) -> list[date]:
    """All weekdays in [start, end] (US holidays are not modelled)."""
    days = []
    current = start
    while current <= end:
        if current.weekday() < 5:
            days.append(current)
        current += timedelta(days=1)
    return days


def snapshot_days(frequency: str, start: date = START_DATE, end: date = END_DATE) -> list[date]:
    if frequency not in FREQUENCIES:
        raise ValueError(f"frequency must be one of {FREQUENCIES}")
    return trading_days(start, end) if frequency == "daily" else fridays(start, end)


def _third_friday(year: int, month: int) -> date:
    first = date(year, month, 1)
    offset = (4 - first.weekday()) % 7
    return first + timedelta(days=offset + 14)


def expirations_for(
    as_of: date,
    *,
    max_days: int = EXPIRY_MAX_DAYS,
    weekly_horizon: int = 28,
) -> list[date]:
    """Realistic expiry ladder: near-term weeklies plus monthlies.

    US equity chains quote every Friday only in the near term; further out
    they quote the standard monthly (third Friday). Expiries are anchored on
    fixed calendar dates, so a contract (expiry + strike) is quoted in every
    snapshot until it expires — required for the engine to close a campaign.
    """
    expiries: set[date] = set()
    current = as_of + timedelta(days=(4 - as_of.weekday()) % 7)
    while (current - as_of).days <= weekly_horizon:
        expiries.add(current)
        current += timedelta(days=7)
    cursor = as_of
    for _ in range(6):
        monthly = _third_friday(cursor.year, cursor.month)
        if monthly >= as_of:
            expiries.add(monthly)
        if (monthly - as_of).days > max_days:
            break
        cursor = date(cursor.year + (cursor.month == 12), cursor.month % 12 + 1, 1)
    return sorted(item for item in expiries if (item - as_of).days <= max_days)


def _price_path(
    start_price: float, steps: int, steps_per_year: int, rng: random.Random
) -> list[tuple[float, str, float]]:
    """GBM path with Markov regime switching, in ``steps`` per year.

    Returns one ``(spot, regime, log_return)`` tuple per step, where
    ``regime`` is ``"calm"`` or ``"stress"`` and ``log_return`` is the return
    that produced this step's spot (0.0 for the first step). Drift and vol
    are annualised, so daily and weekly runs share the same market
    characteristics and only the observation frequency differs.
    """
    spot = start_price
    regime = "calm"
    per_year = float(steps_per_year)
    steps_per_week = per_year / 52.0
    # Weekly switch probabilities, expressed per observation step.
    calm_to_stress = 1.0 - (1.0 - _CALM_TO_STRESS_PROB) ** (1.0 / steps_per_week)
    stress_to_calm = 1.0 - (1.0 - _STRESS_TO_CALM_PROB) ** (1.0 / steps_per_week)
    path: list[tuple[float, str, float]] = []
    for step in range(steps):
        roll = rng.random()
        if step > 0:
            if regime == "calm" and roll < calm_to_stress:
                regime = "stress"
            elif regime == "stress" and roll < stress_to_calm:
                regime = "calm"
        drift, vol = (
            (_CALM_DRIFT, _CALM_VOL) if regime == "calm" else (_STRESS_DRIFT, _STRESS_VOL)
        )
        step_return = (drift - 0.5 * vol * vol) / per_year + vol / math.sqrt(per_year) * rng.gauss(0.0, 1.0)
        spot *= math.exp(step_return)
        path.append((spot, regime, step_return if step > 0 else 0.0))
    return path


def _realized_vol(returns: list[float], steps_per_year: int) -> float:
    """Annualised realised vol from log returns (needs >= 2 samples)."""
    if len(returns) < 2:
        return _CALM_VOL
    mean = sum(returns) / len(returns)
    variance = sum((r - mean) ** 2 for r in returns) / (len(returns) - 1)
    return math.sqrt(variance * steps_per_year)


def _regime_state(vix_level: float) -> RegimeState:
    if vix_level >= 40:
        return RegimeState.CRASH
    if vix_level >= 30:
        return RegimeState.STRESS
    if vix_level >= 20:
        return RegimeState.ELEVATED
    return RegimeState.NEUTRAL


def _build_chain(
    *,
    symbol: str,
    as_of: datetime,
    spot: float,
    base_iv: float,
    rng: random.Random,
) -> list[OptionQuote]:
    """Full call/put chain: Friday expirations x fixed strikes, BS-priced."""
    quotes: list[OptionQuote] = []
    low = math.floor(STRIKE_WINDOW_LOW * spot / STRIKE_STEP) * STRIKE_STEP
    high = math.ceil(STRIKE_WINDOW_HIGH * spot / STRIKE_STEP) * STRIKE_STEP
    strikes = [low + i * STRIKE_STEP for i in range(int((high - low) / STRIKE_STEP) + 1)]
    for expiration in expirations_for(as_of.date()):
        dte = (expiration - as_of.date()).days
        years = dte / 365.0
        for strike in strikes:
            log_moneyness = abs(math.log(strike / spot))
            for right in (OptionRight.CALL, OptionRight.PUT):
                iv = base_iv * (1.0 + 0.8 * log_moneyness)
                if right == OptionRight.PUT:
                    iv *= 1.05  # mild put skew
                iv = min(max(iv, 0.08), 0.85)
                price, delta = black_scholes(
                    spot, strike, years, iv, RISK_FREE_RATE, right
                )
                mid = max(price, 0.05)
                spread_pct = min(0.02 + 0.05 * log_moneyness, 0.08)
                bid = max(round(mid * (1.0 - spread_pct / 2.0), 2), 0.01)
                ask = max(round(mid * (1.0 + spread_pct / 2.0), 2), bid + 0.01)
                liquidity = math.exp(-3.0 * log_moneyness)
                volume = max(int(6000 * liquidity * rng.uniform(0.5, 1.5)), 25)
                open_interest = max(int(30000 * math.exp(-2.5 * log_moneyness) * rng.uniform(0.5, 1.5)), 100)
                quotes.append(
                    OptionQuote(
                        option_symbol=f"{symbol}_{expiration:%Y%m%d}_"
                        f"{'C' if right == OptionRight.CALL else 'P'}{int(strike)}",
                        underlying_symbol=symbol,
                        expiration=expiration,
                        strike=Decimal(str(strike)),
                        right=right,
                        bid=Decimal(str(bid)),
                        ask=Decimal(str(ask)),
                        delta=Decimal(f"{delta:.4f}"),
                        iv=Decimal(f"{iv:.4f}"),
                        volume=volume,
                        open_interest=open_interest,
                        underlying_price=Decimal(f"{spot:.2f}"),
                        as_of=as_of,
                        source=SOURCE,
                    )
                )
    return quotes


def generate_snapshots(
    symbol: str,
    *,
    start_price: float | None = None,
    seed: int = 42,
    start: date = START_DATE,
    end: date = END_DATE,
    frequency: str = "daily",
) -> list[MarketSnapshot]:
    """Generate deterministic weekly snapshots for one market.

    Same ``seed`` always produces identical snapshots. Each snapshot is a
    complete, point-in-time-consistent ``MarketSnapshot`` (all timestamps
    equal) that passes the production risk gate's data requirements.
    """
    if symbol not in MARKETS and start_price is None:
        raise ValueError(f"Unknown market {symbol!r}; pass start_price for custom symbols")
    rng = random.Random(f"{seed}:{symbol}")
    days = snapshot_days(frequency, start, end)
    # Drift and vol are annualised, so only the observation frequency changes.
    steps_per_year = 252 if frequency == "daily" else 52
    path = _price_path(start_price or MARKETS[symbol], len(days), steps_per_year, rng)

    snapshots: list[MarketSnapshot] = []
    returns: list[float] = []
    lookback = 20 if frequency == "daily" else 20
    for day, (spot, regime_name, step_return) in zip(days, path, strict=True):
        if step_return != 0.0:
            returns.append(step_return)
        realized = _realized_vol(returns[-lookback:], steps_per_year)
        # IV tracks realised vol with noise, so the IV/RV filter (book
        # Ch. 7) passes on roughly two thirds of weeks.
        base_iv = min(max(realized * rng.uniform(0.85, 1.30), 0.10), 0.60)
        vix_level = base_iv * 100.0
        tail_risk = rng.uniform(0.35, 0.60) if regime_name == "stress" else rng.uniform(0.08, 0.22)
        as_of = datetime.combine(day, SNAPSHOT_TIME, tzinfo=UTC)
        regime = MarketRegime(
            symbol=symbol,
            as_of=as_of,
            source=SOURCE,
            data_quality=DataQuality.COMPLETE,
            regime=_regime_state(vix_level),
            vix_level=Decimal(f"{vix_level:.2f}"),
            iv_20d_hv_ratio=Decimal(f"{base_iv / realized:.4f}") if realized > 0 else None,
            red_day=step_return < -0.01,
            tail_risk_score=Decimal(f"{tail_risk:.4f}"),
            metadata={
                "synthetic_regime": regime_name,
                "step_return": f"{step_return:.6f}",
                "realized_vol": f"{realized:.4f}",
                "base_iv": f"{base_iv:.4f}",
            },
        )
        snapshots.append(
            MarketSnapshot(
                symbol=symbol,
                as_of=as_of,
                regime=regime,
                quotes=_build_chain(symbol=symbol, as_of=as_of, spot=spot, base_iv=base_iv, rng=rng),
                earnings_events=[],
                source=SOURCE,
                data_quality=DataQuality.COMPLETE,
            )
        )
    return snapshots


def save_snapshots(snapshots: list[MarketSnapshot], path: str | Path) -> Path:
    """Persist snapshots as JSON (same format ``load_snapshots`` reads)."""
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(
        json.dumps({"snapshots": [s.model_dump(mode="json") for s in snapshots]}, indent=1),
        encoding="utf-8",
    )
    return target


# ---------------------------------------------------------------------------
# Varied backtests
# ---------------------------------------------------------------------------


def _metrics(result: BacktestResult) -> dict[str, Any]:
    return {
        "initial_equity": str(result.initial_equity),
        "final_equity": str(result.final_equity),
        "net_pnl": str(result.net_pnl),
        "net_expectancy": str(result.net_expectancy),
        "expectancy_pct": str(result.expectancy_pct),
        "win_rate": str(result.win_rate),
        "max_drawdown_pct": str(result.max_drawdown_pct),
        "recovery_time_bars": result.recovery_time_bars,
        "tail_loss": str(result.tail_loss),
        "fees": str(result.fees),
        "slippage": str(result.slippage),
        "total_trades": result.total_trades,
        "winning_trades": result.winning_trades,
        "losing_trades": result.losing_trades,
    }


def _exit_reason_counts(result: BacktestResult) -> dict[str, int]:
    """Count how each campaign was closed (PROFIT_TARGET, EXPIRY, ...)."""
    return dict(Counter(trade.exit_reason for trade in result.trades).most_common())


def _reason_counts(result: BacktestResult) -> dict[str, int]:
    """Count strategy skip reasons and risk-gate block codes."""
    counts: Counter[str] = Counter()
    for entry in result.metadata.get("skipped", []):
        counts[f"SKIP:{entry.get('reason', 'UNKNOWN')}"] += 1
    for entry in result.metadata.get("risk_blocks", []):
        for code in entry.get("codes", []):
            counts[f"BLOCK:{code}"] += 1
    return dict(counts.most_common())


def _regime_analysis(
    snapshots: list[MarketSnapshot], result: BacktestResult
) -> dict[str, dict[str, Any]]:
    """Aggregate baseline trades by the synthetic regime of the entry week."""
    regime_by_time = {
        s.as_of: s.regime.metadata.get("synthetic_regime", "unknown") for s in snapshots
    }
    buckets: dict[str, list[Decimal]] = defaultdict(list)
    for trade in result.trades:
        buckets[regime_by_time.get(trade.entry_time, "unknown")].append(trade.net_pnl)
    analysis: dict[str, dict[str, Any]] = {}
    for regime, pnls in sorted(buckets.items()):
        wins = sum(1 for p in pnls if p > 0)
        total = sum(pnls, Decimal("0"))
        analysis[regime] = {
            "trades": len(pnls),
            "win_rate": str(Decimal(wins) / Decimal(len(pnls))),
            "net_pnl": str(total),
            "expectancy": str(total / Decimal(len(pnls))),
        }
    return analysis


def _monthly_pnl(result: BacktestResult) -> dict[str, str]:
    """Net PnL per exit month (YYYY-MM)."""
    buckets: dict[str, Decimal] = defaultdict(lambda: Decimal("0"))
    for trade in result.trades:
        buckets[trade.exit_time.strftime("%Y-%m")] += trade.net_pnl
    return {month: str(buckets[month]) for month in sorted(buckets)}


def _add_months(day: date, months: int) -> date:
    month = day.month - 1 + months
    year = day.year + month // 12
    return date(year, month % 12 + 1, min(day.day, 28))


def walk_forward_windows(
    snapshots: list[MarketSnapshot], *, train_months: int = 6, test_months: int = 3
) -> list[tuple[date, date]]:
    """Consecutive out-of-sample test windows after an initial training span.

    The strategies have no fitted parameters, so the training span is not used
    for fitting: each window is an independent out-of-sample period. This
    measures *stability across time* (does the edge survive every quarter?),
    which a single 2025/2026 split cannot show.
    """
    if not snapshots:
        return []
    first = snapshots[0].as_of.date()
    last = snapshots[-1].as_of.date()
    windows: list[tuple[date, date]] = []
    start = _add_months(first, train_months)
    while start <= last:
        stop = min(_add_months(start, test_months), last + timedelta(days=1))
        if stop <= start:
            break
        windows.append((start, stop))
        start = stop
    return windows


def run_walk_forward(
    snapshots: list[MarketSnapshot],
    strategy_name: str,
    *,
    suite_factory,
    run_kwargs: dict[str, Any],
    train_months: int = 6,
    test_months: int = 3,
) -> dict[str, Any]:
    """Run one strategy in every out-of-sample window and summarise stability."""
    windows = walk_forward_windows(snapshots, train_months=train_months, test_months=test_months)
    rows: list[dict[str, Any]] = []
    for start, stop in windows:
        subset = [snapshot for snapshot in snapshots if start <= snapshot.as_of.date() < stop]
        if len(subset) < 2:
            continue
        result = suite_factory(strategy_name).run(subset, **run_kwargs)
        rows.append(
            {
                "start": start.isoformat(),
                "end": (stop - timedelta(days=1)).isoformat(),
                "trades": result.total_trades,
                "net_pnl": str(result.net_pnl),
                "win_rate": str(result.win_rate),
            }
        )
    traded = [row for row in rows if row["trades"] > 0]
    positive = sum(1 for row in traded if float(row["net_pnl"]) > 0)
    nets = [float(row["net_pnl"]) for row in traded]
    return {
        "windows": rows,
        "windows_with_trades": len(traded),
        "positive_windows": positive,
        "total_net_pnl": str(sum(Decimal(row["net_pnl"]) for row in traded)),
        "median_net_pnl": str(Decimal(str(statistics.median(nets)))) if nets else "0",
        "worst_window": str(Decimal(str(min(nets)))) if nets else "0",
        "consistency": (positive / len(traded)) if traded else 0.0,
    }


class RandomEntryStrategy:
    """Seeded random baseline: sell one near-the-money put, same cost model.

    A strategy that only looks profitable next to a random-entry baseline is
    not an edge. This one has no filters, no delta target and no timing — the
    engine's exit policy is the same, so the comparison is fair.
    """

    name = "random_entry"

    def __init__(self, seed: int = 0) -> None:
        self._rng = random.Random(seed)

    def build_decision(self, context: StrategyContext) -> StrategyDecision:
        regime = context.regime
        if regime is None or context.account is None:
            return StrategyDecision(strategy=self.name, reason="MISSING_CONTEXT")
        as_of = context.as_of or regime.as_of
        expiries = sorted({quote.expiration for quote in context.quotes})
        if not expiries:
            return StrategyDecision(strategy=self.name, reason="NO_QUOTES")
        target = as_of.date() + timedelta(days=30)
        expiry = min(expiries, key=lambda item: abs((item - target).days))
        pool = [
            quote
            for quote in context.quotes
            if quote.expiration == expiry
            and quote.right == OptionRight.PUT
            and Decimal("0.15") <= abs(quote.delta) <= Decimal("0.60")
        ]
        if not pool:
            return StrategyDecision(strategy=self.name, reason="NO_PUTS")
        quote = self._rng.choice(pool)
        legs = [leg_from_quote(quote, OrderAction.SELL, context.base_quantity)]
        intent_id, key = deterministic_ids(
            strategy=self.name, context=context, legs=legs, suffix="random"
        )
        max_loss = quote.strike * Decimal("100") * context.base_quantity
        return StrategyDecision(
            strategy=self.name,
            intent=TradeIntent(
                intent_id=intent_id,
                strategy=self.name,
                account_id=context.account.account_id,
                legs=legs,
                max_loss=max_loss,
                capital_at_risk=max_loss,
                expected_premium=net_premium(legs),
                created_at=as_of,
                expires_at=as_of + timedelta(days=1),
                idempotency_key=key,
                metadata={"baseline": "RANDOM_ENTRY"},
            ),
        )


def _benchmarks(snapshots: list[MarketSnapshot], initial_equity: Decimal) -> dict[str, Any]:
    """Passive reference points every strategy has to beat."""
    spots = [float(snapshot.quotes[0].underlying_price) for snapshot in snapshots if snapshot.quotes]
    years = max((snapshots[-1].as_of - snapshots[0].as_of).days / 365.0, 1e-9) if snapshots else 0.0
    buy_and_hold = (spots[-1] / spots[0] - 1.0) if len(spots) >= 2 else 0.0
    cash = (1.0 + RISK_FREE_RATE) ** years - 1.0
    return {
        "buy_and_hold_pct": buy_and_hold,
        "buy_and_hold_pnl": str(initial_equity * Decimal(str(buy_and_hold))),
        "cash_pct": cash,
        "cash_pnl": str(initial_equity * Decimal(str(cash))),
    }


def _run_stats(
    equity: list[float],
    trade_pnls: list[float],
    periods_per_year: int,
    trial_sharpes: list[float],
) -> dict[str, Any]:
    """Sharpe, bootstrap CI of the expectancy and the deflated Sharpe.

    ``trial_sharpes`` must contain *every* variant that was tried, so this is
    only meaningful in a second pass once all runs are known.
    """
    returns = periodic_returns(equity)
    annual = annualized_sharpe(equity, periods_per_year)
    per_period = sharpe_ratio(returns, 1)
    ci_low, ci_high = bootstrap_mean_ci(trade_pnls) if len(trade_pnls) >= 2 else (0.0, 0.0)
    dsr = deflated_sharpe_ratio(per_period, trial_sharpes, returns) if len(returns) > 2 else {}
    return {
        "sharpe_annual": annual,
        "sharpe_per_period": per_period,
        "expectancy_ci95": [ci_low, ci_high],
        "deflated_sharpe": dsr.get("deflated_sharpe"),
        "expected_max_sharpe": dsr.get("expected_max_sharpe"),
        "trades": len(trade_pnls),
    }


def _import_assumptions(data_dir: str | Path | None) -> dict[str, Any]:
    """Merge the assumptions the importer wrote next to the snapshot files."""
    if not data_dir:
        return {}
    merged: dict[str, Any] = {}
    for path in sorted(Path(data_dir).glob("*.manifest.json")):
        try:
            manifest = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        for key, value in (manifest.get("assumptions") or {}).items():
            merged.setdefault(key, value)
        merged.setdefault("snapshots_per_symbol", {})[path.stem.removesuffix(".manifest")] = (
            manifest.get("snapshots")
        )
    return merged


def _data_disclaimer(data: Mapping[str, Any]) -> str:
    """Honest scope statement that follows the actual data source."""
    if data.get("data_source") != "imported":
        return (
            "> **Wichtiger Hinweis:** Die Daten sind synthetisch (Black-Scholes-Chains auf "
            f"einem Zwei-Regime-GBM-Pfad, Seed {data['seed']}). Der Bericht validiert die "
            "Pipeline und erlaubt den relativen Strategievergleich unter identischen "
            "Bedingungen — er ist **keine Performance-Aussage** und kein Ersatz für "
            "Backtests mit echten historischen Optionsdaten (siehe `docs/BACKTEST_2Y.md`)."
        )
    assumptions = data.get("data_assumptions") or {}
    modelled = "bid_ask" in assumptions
    return (
        "> **Wichtiger Hinweis:** Die Kurse stammen aus einem Alpaca-Import "
        f"(`{data.get('data_dir')}`), die Optionspreise sind also echte "
        "Tagesschlusskurse. **Nicht** echt sind Spanne und Open Interest"
        + (" (Spanne modelliert, Open Interest nicht enthalten)" if modelled else "")
        + "; die implizite Volatilität ist aus dem Close zurückgerechnet und der "
        "VIX-Wert ein ATM-IV-Proxy. Der Bericht ist damit näher an der Realität als "
        "der synthetische Lauf, aber weiterhin **keine Performance-Aussage** "
        "(Details im Manifest, siehe `docs/ALPACA_IMPORT.md`)."
    )


def run_benchmark(
    *,
    markets: dict[str, float] | None = None,
    strategies: tuple[str, ...] | list[str] | None = None,
    seed: int = 42,
    seeds: int = 3,
    frequency: str = "daily",
    walk_forward: bool = True,
    include_random_baseline: bool = True,
    initial_equity: Decimal = DEFAULT_INITIAL_EQUITY,
    risk_budget: Decimal = DEFAULT_RISK_BUDGET,
    fee_per_leg: Decimal = DEFAULT_FEE_PER_LEG,
    slippage_bps: Decimal = DEFAULT_SLIPPAGE_BPS,
    shock_pct: Decimal = DEFAULT_SHOCK_PCT,
    data_dir: str | Path | None = None,
    save_data: bool = False,
    risk_gate: RiskGate | None = None,
) -> dict[str, Any]:
    """Run all backtest variants, robustness layers and return the report.

    Variants per (market, strategy) on the primary seed: ``baseline`` (with
    costs, book exit rule), ``next_quote`` (exit sensitivity), ``no_costs``
    (cost sensitivity), ``train``/``test`` (chronological split),
    ``stress_crash``/``stress_spike`` (shocks).

    Robustness layers: ``monte_carlo`` (baseline across ``seeds`` independent
    synthetic market worlds), ``walk_forward`` (consecutive out-of-sample
    quarters), ``benchmarks`` (buy-and-hold, cash, random entry) and
    ``stats`` (Sharpe, bootstrap CI, deflated Sharpe, PBO).
    """
    if seeds < 1:
        raise ValueError("seeds must be at least 1")
    markets = markets or MARKETS
    strategies = tuple(strategies or STRATEGY_NAMES)
    periods_per_year = 252 if frequency == "daily" else 52
    run_kwargs: dict[str, Any] = {
        "initial_equity": initial_equity,
        "risk_budget": risk_budget,
        "base_quantity": Decimal("1"),
    }

    def suite(name: str) -> BacktestSuite:
        return BacktestSuite(
            create_strategy(name),
            risk_gate=risk_gate,
            slippage_bps=slippage_bps,
            fee_per_leg=fee_per_leg,
            **EXIT_KWARGS,
        )

    def legacy(name: str) -> BacktestSuite:
        return BacktestSuite(
            create_strategy(name),
            risk_gate=risk_gate,
            slippage_bps=slippage_bps,
            fee_per_leg=fee_per_leg,
        )

    data_cache: dict[tuple[str, int], list[MarketSnapshot]] = {}

    def data_for(symbol: str, data_seed: int, start_price: float) -> list[MarketSnapshot]:
        key = (symbol, data_seed)
        if key not in data_cache:
            if data_dir is not None:
                from app.backtest.loader import load_snapshots

                data_cache[key] = load_snapshots(Path(data_dir) / f"{symbol}.json")
            else:
                data_cache[key] = generate_snapshots(
                    symbol,
                    start_price=start_price or None,
                    seed=data_seed,
                    frequency=frequency,
                )
                if save_data and data_seed == seed:
                    save_snapshots(data_cache[key], Path("var/backtests/data") / f"{symbol}.json")
        return data_cache[key]

    results: list[dict[str, Any]] = []
    benchmarks: dict[str, Any] = {}
    walk_forward_report: dict[str, Any] = {}
    monte_carlo: dict[str, list[dict[str, Any]]] = defaultdict(list)
    pbo_inputs: dict[str, list[list[float]]] = {}

    for symbol, start_price in markets.items():
        snapshots = data_for(symbol, seed, start_price)
        benchmarks[symbol] = _benchmarks(snapshots, initial_equity)
        market_returns: list[list[float]] = [[] for _ in strategies]

        for index, name in enumerate(strategies):
            baseline = suite(name).run(snapshots, **run_kwargs)
            next_quote = legacy(name).run(snapshots, **run_kwargs)
            no_costs = BacktestSuite(
                create_strategy(name), risk_gate=risk_gate, **EXIT_KWARGS
            ).run(snapshots, **run_kwargs)
            # Short imports (e.g. three months of real data) cannot fill both
            # partitions; report the one they cover instead of aborting the run.
            split = suite(name).run_split(
                snapshots,
                train_end=TRAIN_END,
                test_start=TEST_START,
                allow_empty=True,
                **run_kwargs,
            )
            returns = periodic_returns([float(point.equity) for point in baseline.equity_curve])
            market_returns[index] = returns
            results.append(
                {
                    "market": symbol,
                    "strategy": name,
                    "snapshots": len(snapshots),
                    "period": {
                        "start": snapshots[0].as_of.isoformat(),
                        "end": snapshots[-1].as_of.isoformat(),
                    },
                    "baseline": _metrics(baseline),
                    "next_quote": _metrics(next_quote),
                    "no_costs": _metrics(no_costs),
                    "train": _metrics(split["train"]),
                    "test": _metrics(split["test"]),
                    "stress_crash": _metrics(
                        stress_result(baseline, scenario="crash", shock_pct=shock_pct)
                    ),
                    "stress_spike": _metrics(
                        stress_result(baseline, scenario="spike", shock_pct=shock_pct)
                    ),
                    "exit_reasons": _exit_reason_counts(baseline),
                    "reasons": _reason_counts(baseline),
                    "regime_analysis": _regime_analysis(snapshots, baseline),
                    "monthly_pnl": _monthly_pnl(baseline),
                    "stats": {},
                    "trades": [
                        {
                            "entry_time": t.entry_time.isoformat(),
                            "exit_time": t.exit_time.isoformat(),
                            "net_pnl": str(t.net_pnl),
                            "fees": str(t.fees),
                            "slippage": str(t.slippage),
                            "max_loss": str(t.max_loss),
                            "exit_reason": t.exit_reason,
                            "missing_exit_quotes": t.missing_exit_quotes,
                        }
                        for t in baseline.trades
                    ],
                    "equity_curve": [
                        {"timestamp": p.timestamp.isoformat(), "equity": str(p.equity)}
                        for p in baseline.equity_curve
                    ],
                }
            )
            if walk_forward:
                walk_forward_report.setdefault(symbol, {})[name] = run_walk_forward(
                    snapshots, name, suite_factory=suite, run_kwargs=run_kwargs
                )

        if include_random_baseline:
            random_result = BacktestSuite(
                RandomEntryStrategy(seed=seed),
                risk_gate=risk_gate,
                slippage_bps=slippage_bps,
                fee_per_leg=fee_per_leg,
                **EXIT_KWARGS,
            ).run(snapshots, **run_kwargs)
            benchmarks[symbol]["random_entry"] = _metrics(random_result)

        # Period-aligned return matrix for the overfitting estimate: the
        # shortest series defines the common length.
        shared = min(len(row) for row in market_returns) if market_returns else 0
        if shared >= 16:
            pbo_inputs[symbol] = [row[:shared] for row in market_returns]

        # Monte Carlo: the same strategy in independent market worlds.
        for data_seed in range(seed, seed + seeds):
            world = data_for(symbol, data_seed, start_price)
            benchmarks[symbol].setdefault("worlds", []).append(
                {"seed": data_seed, **_benchmarks(world, initial_equity)}
            )
            for name in strategies:
                monte_carlo[name].append(
                    {
                        "market": symbol,
                        "seed": data_seed,
                        "baseline": _metrics(suite(name).run(world, **run_kwargs)),
                    }
                )
            if data_seed != seed:
                # Memory guard: a daily 2-year world is ~400 MB of Pydantic
                # models. Holding every world at once thrashes the machine.
                data_cache.pop((symbol, data_seed), None)

    # Second pass: the deflated Sharpe corrects for the number of variants that
    # were actually tried, so it can only be computed once all runs exist.
    trial_sharpes = [
        sharpe_ratio(periodic_returns([float(point["equity"]) for point in entry["equity_curve"]]), 1)
        for entry in results
    ]
    for entry in results:
        equity = [float(point["equity"]) for point in entry["equity_curve"]]
        entry["stats"] = _run_stats(
            equity,
            [float(trade["net_pnl"]) for trade in entry["trades"]],
            periods_per_year,
            trial_sharpes,
        )

    # Release the cached market worlds: the report below works on plain dicts.
    data_cache.clear()

    def distribution(entries: list[dict[str, Any]], field: str) -> dict[str, Any]:
        values = [float(entry["baseline"][field]) for entry in entries]
        return summarize_distribution(values)

    monte_carlo_report = {
        name: {
            "runs": len(entries),
            "net_pnl": distribution(entries, "net_pnl"),
            "win_rate": distribution(entries, "win_rate"),
            "max_drawdown_pct": distribution(entries, "max_drawdown_pct"),
            "expectancy": distribution(entries, "net_expectancy"),
            "detail": entries,
        }
        for name, entries in monte_carlo.items()
    }

    pbo_report: dict[str, Any] = {}
    for symbol, matrix in pbo_inputs.items():
        periods = len(matrix[0])
        aligned = [[matrix[column][row] for column in range(len(matrix))] for row in range(periods)]
        try:
            pbo_report[symbol] = probability_of_backtest_overfitting(aligned, n_splits=8)
        except ValueError as exc:  # too few periods for 8 blocks
            pbo_report[symbol] = {"error": str(exc)}
    if pbo_inputs:
        values = [entry["pbo"] for entry in pbo_report.values() if "pbo" in entry]
        pbo_report["overall"] = {"pbo": statistics.fmean(values) if values else None, "markets": len(values)}

    guard_errors: list[str] = []
    guard = AntiOverfittingGuard(max_parameter_combinations=200)
    guard_errors.extend(
        guard.validate_backtest_spec(
            {
                "train_start": START_DATE.isoformat(),
                "train_end": TRAIN_END.date().isoformat(),
                "test_start": TEST_START.date().isoformat(),
                "test_end": END_DATE.isoformat(),
                "out_of_sample": True,
                "parameter_grid": {"strategy": list(strategies), "market": list(markets)},
                "stress_tests": ["crash", "spike"],
            }
        )
    )

    return {
        "generated_at": datetime.now(UTC).isoformat(),
        "data": {
            "kind": "synthetic",
            "source": SOURCE,
            "note": (
                "Synthetic Black-Scholes chains on a two-regime GBM path; "
                "illustrative pipeline benchmark, not real market data."
            ),
            "seed": seed,
            "seeds": seeds,
            "frequency": frequency,
            "data_source": "imported" if data_dir else "synthetic",
            "data_dir": str(data_dir) if data_dir else None,
            "data_assumptions": _import_assumptions(data_dir),
            "markets": list(markets),
            "start": START_DATE.isoformat(),
            "end": END_DATE.isoformat(),
            "expirations": "Friday-anchored: near-term weeklies + monthlies out to 105 days",
        },
        "parameters": {
            "initial_equity": str(initial_equity),
            "risk_budget": str(risk_budget),
            "fee_per_leg": str(fee_per_leg),
            "slippage_bps": str(slippage_bps),
            "shock_pct": str(shock_pct),
            "exit_policy": EXIT_KWARGS["exit_policy"],
            "close_at_expiry_dte": EXIT_KWARGS["close_at_expiry_dte"],
            "max_holding_bars": EXIT_KWARGS["max_holding_bars"],
            "train_end": TRAIN_END.isoformat(),
            "test_start": TEST_START.isoformat(),
            "risk_gate": (
                "custom (see risk_profile)"
                if risk_gate is not None
                else "production default (unchanged)"
            ),
            "risk_profile": (
                "custom_gate"
                if risk_gate is not None
                else "production"
            ),
            "walk_forward": walk_forward,
            "random_baseline": include_random_baseline,
        },
        "guard": {"errors": guard_errors, "max_parameter_combinations": 200},
        "benchmarks": benchmarks,
        "walk_forward": walk_forward_report,
        "monte_carlo": monte_carlo_report,
        "pbo": pbo_report,
        "results": results,
    }


# ---------------------------------------------------------------------------
# Reports
# ---------------------------------------------------------------------------


def _fmt(value: str | int, digits: int = 2) -> str:
    """German number format for a decimal string."""
    number = float(value)
    text = f"{round(number, digits) + 0.0:,.{digits}f}"
    return text.replace(",", "\u0000").replace(".", ",").replace("\u0000", ".")


def _pct(value: str) -> str:
    return f"{_fmt(str(float(value) * 100.0))} %"


def _ranking_table(results: list[dict[str, Any]], variant: str) -> str:
    rows = sorted(results, key=lambda r: float(r[variant]["net_pnl"]), reverse=True)
    if not rows:
        return "_Keine Läufe mit Trades._"
    lines = [
        "| Rang | Strategie | Markt | Trades | Win-Rate | Expectancy | Netto-PnL | Max-DD |",
        "|---:|---|---|---:|---:|---:|---:|---:|",
    ]
    for rank, entry in enumerate(rows, start=1):
        m = entry[variant]
        lines.append(
            f"| {rank} | `{entry['strategy']}` | {entry['market']} | {m['total_trades']} "
            f"| {_pct(m['win_rate'])} | {_fmt(m['net_expectancy'])} | {_fmt(m['net_pnl'])} "
            f"| {_pct(m['max_drawdown_pct'])} |"
        )
    return "\n".join(lines)


def _aggregate_by_strategy(results: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Per-strategy totals across markets (weighted win rate)."""
    buckets: dict[str, dict[str, Any]] = {}
    for entry in results:
        m = entry["baseline"]
        agg = buckets.setdefault(
            entry["strategy"],
            {"strategy": entry["strategy"], "markets": [], "trades": 0, "wins": 0,
             "net": 0.0, "fees": 0.0, "worst_dd": 0.0, "test_net": 0.0, "test_trades": 0},
        )
        agg["markets"].append(entry["market"])
        agg["trades"] += m["total_trades"]
        agg["wins"] += m["winning_trades"]
        agg["net"] += float(m["net_pnl"])
        agg["fees"] += float(m["fees"])
        agg["worst_dd"] = max(agg["worst_dd"], float(m["max_drawdown_pct"]))
        agg["test_net"] += float(entry["test"]["net_pnl"])
        agg["test_trades"] += entry["test"]["total_trades"]
    return sorted(buckets.values(), key=lambda item: item["net"], reverse=True)


def _mc_table(report: dict[str, Any]) -> list[str]:
    monte_carlo = report.get("monte_carlo") or {}
    if not monte_carlo:
        return ["_Keine Monte-Carlo-Läufe._"]
    rows = sorted(
        monte_carlo.items(),
        key=lambda item: item[1]["net_pnl"].get("median", 0.0),
        reverse=True,
    )
    lines = [
        "| Strategie | Welten | Trades | Median Netto | 5 %–95 % | Anteil positiv | Schlechtester |",
        "|---|---:|---:|---:|---|---:|---:|",
    ]
    for name, entry in rows:
        net = entry["net_pnl"]
        trades = sum(
            run["baseline"]["total_trades"] for run in entry.get("detail", [])
        )
        if not net.get("runs"):
            lines.append(f"| `{name}` | 0 | 0 | — | — | — | — |")
            continue
        if trades == 0:
            # A run without trades is fail-closed behaviour, not a zero result.
            lines.append(
                f"| `{name}` | {net['runs']} | 0 | — (keine Trades) | — | — | — |"
            )
            continue
        lines.append(
            f"| `{name}` | {net['runs']} | {trades} | {_fmt(str(net['median']))} "
            f"| {_fmt(str(net['p05']))} … {_fmt(str(net['p95']))} "
            f"| {net['share_positive_count']}/{net['runs']} | {_fmt(str(net['worst']))} |"
        )
    return lines


def _walk_forward_table(report: dict[str, Any]) -> list[str]:
    walk = report.get("walk_forward") or {}
    if not walk:
        return ["_Walk-Forward nicht aktiviert._"]
    aggregate: dict[str, dict[str, Any]] = {}
    for _symbol, per_strategy in walk.items():
        for name, entry in per_strategy.items():
            bucket = aggregate.setdefault(
                name, {"windows": 0, "positive": 0, "nets": []}
            )
            for row in entry["windows"]:
                if row["trades"] > 0:
                    bucket["windows"] += 1
                    bucket["nets"].append(float(row["net_pnl"]))
                    if float(row["net_pnl"]) > 0:
                        bucket["positive"] += 1
    if not aggregate:
        return ["_Keine Fenster mit Trades._"]
    lines = [
        "| Strategie | Fenster mit Trades | davon positiv | Median je Fenster | Schlechtestes Fenster |",
        "|---|---:|---:|---:|---:|",
    ]
    for name, bucket in sorted(
        aggregate.items(), key=lambda item: item[1]["positive"] / max(item[1]["windows"], 1),
        reverse=True,
    ):
        if not bucket["nets"]:
            continue
        lines.append(
            f"| `{name}` | {bucket['windows']} | {bucket['positive']} "
            f"| {_fmt(str(statistics.median(bucket['nets'])))} "
            f"| {_fmt(str(min(bucket['nets'])))} |"
        )
    return lines


def _benchmark_table(report: dict[str, Any], results: list[dict[str, Any]]) -> list[str]:
    benchmarks = report.get("benchmarks") or {}
    if not benchmarks:
        return ["_Keine Benchmarks._"]
    lines = [
        "| Markt | Buy & Hold (Median, 5–95 %) | Cash (4 % p. a.) | Zufallseinstieg | Bester Lauf |",
        "|---|---|---:|---:|---|",
    ]
    for symbol, entry in sorted(benchmarks.items()):
        worlds = [float(world["buy_and_hold_pnl"]) for world in entry.get("worlds", [])]
        if worlds:
            buy_hold = (
                f"{_fmt(str(statistics.median(worlds)))} "
                f"({_fmt(str(percentile(worlds, 0.05)))} … {_fmt(str(percentile(worlds, 0.95)))})"
            )
        else:
            buy_hold = _fmt(entry["buy_and_hold_pnl"])
        best = max(
            (item for item in results if item["market"] == symbol),
            key=lambda item: float(item["baseline"]["net_pnl"]),
            default=None,
        )
        random_entry = entry.get("random_entry", {}).get("net_pnl", None)
        best_pnl = _fmt(best["baseline"]["net_pnl"]) if best else "—"
        best_name = f"`{best['strategy']}`" if best else "—"
        lines.append(
            f"| {symbol} | {buy_hold} | {_fmt(entry['cash_pnl'])} "
            f"| {_fmt(random_entry) if random_entry is not None else '—'} "
            f"| {best_pnl} ({best_name}) |"
        )
    return lines


def _stats_table(results: list[dict[str, Any]]) -> list[str]:
    traded = [entry for entry in results if entry["baseline"]["total_trades"] > 0]
    if not traded:
        return ["_Keine Läufe mit Trades._"]
    lines = [
        "| Strategie | Markt | Sharpe (p. a.) | Deflated Sharpe | 95 %-CI der Expectancy |",
        "|---|---|---:|---:|---|",
    ]
    for entry in sorted(traded, key=lambda item: item["stats"].get("sharpe_annual", 0.0), reverse=True):
        stats = entry["stats"]
        ci = stats.get("expectancy_ci95", [0.0, 0.0])
        dsr = stats.get("deflated_sharpe")
        lines.append(
            f"| `{entry['strategy']}` | {entry['market']} | {_fmt(str(stats.get('sharpe_annual', 0.0)), 3)} "
            f"| {_fmt(str(dsr), 3) if dsr is not None else '—'} "
            f"| {_fmt(str(ci[0]))} … {_fmt(str(ci[1]))} |"
        )
    return lines


def _pending_shape(pbo: float | None) -> str:
    if pbo is None:
        return "ohne PBO (zu wenige Strategien)"
    if pbo <= 0.20:
        return "robust"
    if pbo <= 0.40:
        return "grenzwertig"
    return "nicht von Zufall zu unterscheiden"


def summary_abstract(report: dict[str, Any]) -> list[str]:
    """Short prose summary placed at the very top of the report.

    Answers in four sentences: what was tested, what came out, how reliable the
    ranking is and how much of it is synthetic.  Deliberately no table: it has to
    be readable as a paragraph, including in the PDF.
    """
    data = report.get("data") or {}
    params = report.get("parameters") or {}
    results = report.get("results") or []
    strategies = list(dict.fromkeys(entry.get("strategy") for entry in results))
    markets = list(data.get("markets") or [])
    seeds = data.get("seeds")
    trades = sum(entry.get("baseline", {}).get("total_trades", 0) for entry in results)
    total_net = sum(float(entry.get("baseline", {}).get("net_pnl", 0) or 0) for entry in results)
    imported = data.get("data_source") == "imported"

    per_strategy: dict[str, float] = {}
    for entry in results:
        name = str(entry.get("strategy"))
        per_strategy[name] = per_strategy.get(name, 0.0) + float(
            entry.get("baseline", {}).get("net_pnl", 0) or 0
        )
    ranked = sorted(per_strategy.items(), key=lambda item: item[1], reverse=True)
    positive = [name for name, value in per_strategy.items() if value > 0]
    pbo = ((report.get("pbo") or {}).get("overall") or {}).get("pbo")
    sharpes = [
        float(entry["stats"]["deflated_sharpe"])
        for entry in results
        if isinstance(entry.get("stats"), dict) and entry["stats"].get("deflated_sharpe") is not None
    ]
    best_sharpe = max(sharpes) if sharpes else None
    period = [
        (entry.get("period") or {}).get("start", "")[:10]
        for entry in results
        if entry.get("period")
    ]
    period_end = [
        (entry.get("period") or {}).get("end", "")[:10]
        for entry in results
        if entry.get("period")
    ]

    period_text = (
        f"{min(period)} bis {max(period_end)}" if period and period_end else "unbekannt"
    )
    scope = (
        f"{len(strategies)} {'Strategie' if len(strategies) == 1 else 'Strategien'} auf "
        f"{len(markets)} {'Markt' if len(markets) == 1 else 'Märkten'} "
        f"({', '.join(markets) or '—'}) über {period_text}, Auflösung "
        f"{data.get('frequency', 'unbekannt')}"
    )
    if seeds:
        scope += (
            f", {seeds} unabhängige "
            f"{'Marktwelt' if seeds == 1 else 'Marktwelten'}"
        )

    if imported:
        origin = (
            "Grundlage sind **importierte Tagesschlusskurse** "
            f"aus `{data.get('data_dir')}`. Echt sind die Optionspreise, **nicht** "
            "echt sind Spanne und Open Interest (modelliert bzw. nicht verfügbar); "
            "die IV ist aus dem Close zurückgerechnet."
        )
    else:
        origin = (
            "Grundlage sind **synthetische** Optionsketten (Black-Scholes auf einem "
            f"Zwei-Regime-Pfad, Seed {data.get('seed')}): Sie prüfen Verhalten und "
            "relative Unterschiede, nicht die historische Rendite."
        )

    if trades == 0:
        verdict = (
            "Es kam **kein einziger Trade** zustande. Entweder blockte das Risk-Gate "
            "alle Vorschläge (z. B. fehlendes Open Interest) oder das Zeitfenster ist "
            "zu kurz. Das ist kein Ergebnis über die Strategie, sondern über die "
            "Prüfung — die Gründe stehen unten unter „Skip- und Block-Gründe“."
        )
    else:
        best_name, best_value = ranked[0]
        worst_name, worst_value = ranked[-1] if len(ranked) > 1 else ranked[0]
        verdict = (
            f"Ergebnis: **{trades} {'Trade' if trades == 1 else 'Trades'}**, Summe Netto "
            f"**{_fmt(str(round(total_net, 2)))}** bei "
            f"{_fmt(str(round(float(params.get('initial_equity') or 0), 2)))} "
            "Startkapital je Lauf. "
            f"Beste Strategie: `{best_name}` ({_fmt(str(round(best_value, 2)))}), "
            f"schwächste: `{worst_name}` ({_fmt(str(round(worst_value, 2)))}). "
            f"{len(positive)} von {len(per_strategy)} "
            f"{'Strategie ist' if len(per_strategy) == 1 else 'Strategien sind'} über "
            "alle Märkte und Welten positiv."
        )

    if pbo is None:
        reliability = (
            "Ein Overfitting-Risiko (PBO) lässt sich hier nicht berechnen — dafür "
            "braucht es mindestens zwei Strategien mit Trades."
        )
    else:
        reliability = (
            f"Das Overfitting-Risiko (PBO) liegt bei {_fmt_pbo_text(pbo)} — "
            f"{_pending_shape(pbo)}."
        )
    if best_sharpe is not None:
        reliability += (
            " Bester Deflated Sharpe: "
            f"{_fmt(str(round(best_sharpe, 3)))} (bereits um die Zahl der Versuche "
            "korrigiert)."
        )
    reliability += (
        " Ein Ranking über wenige Trades ist Rauschen; belastbar wird es erst mit "
        "mehreren Marktwelten und mindestens einem Handelsjahr."
    )

    return [
        "## Kurzfassung",
        "",
        f"Dieser Lauf prüft {scope}.",
        "",
        origin,
        "",
        verdict,
        "",
        reliability,
        "",
    ]


def _fmt_pbo_text(pbo: float | None) -> str:
    return "—" if pbo is None else f"**{_fmt(str(round(pbo * 100, 1)), 1)} %**"


def _summary_markdown(report: dict[str, Any]) -> str:
    params = report["parameters"]
    data = report["data"]
    results = report["results"]
    traded = [entry for entry in results if entry["baseline"]["total_trades"] > 0]
    untraded = [entry for entry in results if entry["baseline"]["total_trades"] == 0]
    total_trades = sum(entry["baseline"]["total_trades"] for entry in results)
    total_net = sum(float(entry["baseline"]["net_pnl"]) for entry in results)
    first = min(entry["period"]["start"] for entry in results)[:10]
    last = max(entry["period"]["end"] for entry in results)[:10]
    pbo = report.get("pbo") or {}
    pbo_overall = pbo.get("overall", {}).get("pbo")
    guard_errors = report.get("guard", {}).get("errors", [])

    run = report.get("run") or {}
    header = ["# 2-Jahres-Backtest — Bericht", ""]
    if run.get("id"):
        header.append(f"**Lauf:** `{run['id']}`")
        if run.get("label"):
            header.append(f"**Bezeichnung:** {run['label']}")
        header.append("")
    header.append(f"Erzeugt: {report['generated_at']}")
    header.append("")

    lines = [
        *header,
        *summary_abstract(report),
        _data_disclaimer(data),
        "",
        "## Überblick",
        "",
        f"- Läufe: {len(results)} ({len(traded)} mit Trades, {len(untraded)} ohne)",
        f"- Baseline-Trades gesamt: {total_trades}; Summe Netto-PnL: {_fmt(str(total_net))}",
        f"- Handelszeitraum: {first} bis {last}",
        f"- Auflösung: **{data['frequency']}** ({data['expirations']})",
        f"- Marktwelten: {data['seeds']} unabhängige Seeds für die Monte-Carlo-Verteilung",
    ]
    if pbo_overall is not None:
        lines.append(
            f"- Overfitting-Risiko (PBO, alle Märkte): **{_fmt(str(pbo_overall * 100), 1)} %** "
            "— Anteil der Splits, in denen der In-Sample-Sieger out-of-sample unter dem "
            "Median landet (0 % = robust, 50 % = Münzwurf)"
        )
    if guard_errors:
        lines.append(f"- AntiOverfittingGuard: ❌ {', '.join(guard_errors)}")
    else:
        lines.append("- AntiOverfittingGuard: ✅ Spec gültig (chronologischer Split, OOS, Grid-Größe)")

    lines += [
        "",
        "## Parameter",
        "",
        f"- Märkte: {', '.join(data['markets'])}",
        f"- Startkapital je Lauf: {_fmt(params['initial_equity'])}; "
        f"Risk Budget je Trade: {_fmt(params['risk_budget'])}",
        f"- Kosten: {_fmt(params['fee_per_leg'])} pro Leg, Slippage {params['slippage_bps']} bps "
        "(ungünstig auf Entry und Exit)",
        f"- Exit-Policy: `{params['exit_policy']}` — Profit-Ziel und Stop kommen aus dem "
        f"Intent, Verfall bei {params['close_at_expiry_dte']} Tagen Restlaufzeit, "
        f"Halte-Cap {params['max_holding_bars']} Bars",
        f"- Out-of-Sample: Train bis {params['train_end'][:10]}, Test ab {params['test_start'][:10]}",
        f"- Walk-Forward: {'aktiv' if params['walk_forward'] else 'aus'} "
        "(6 Monate Vorlauf, dann aufeinanderfolgende 3-Monats-Fenster)",
        f"- Stress-Schock: {_pct(params['shock_pct'])} des Startkapitals pro Trade",
        "- Risk-Gate: Produktions-Defaults (unverändert)",
        "",
        "## Benchmarks: was muss geschlagen werden?",
        "",
        "Ohne Referenz ist eine Zahl bedeutungslos. Buy & Hold misst das Marktbeta, "
        "Cash den Zins, der Zufallseinstieg das Können ohne Filter (gleiche Engine, "
        "gleiche Kosten, gleiche Exit-Regel).",
        "",
        *_benchmark_table(report, results),
        "",
        "## Gesamtsicht je Strategie (alle Märkte zusammen)",
        "",
        "| Strategie | Märkte mit Trades | Trades | Win-Rate | Netto-PnL | Gebühren | Schlechtester DD | Test-Netto |",
        "|---|---|---:|---:|---:|---:|---:|---:|",
    ]
    for agg in _aggregate_by_strategy(results):
        win_rate = _pct(str(agg["wins"] / agg["trades"])) if agg["trades"] else "—"
        lines.append(
            f"| `{agg['strategy']}` | {len(agg['markets'])} | {agg['trades']} | {win_rate} "
            f"| {_fmt(str(agg['net']))} | {_fmt(str(agg['fees']))} "
            f"| {_pct(str(agg['worst_dd']))} | {_fmt(str(agg['test_net']))} |"
        )

    lines += [
        "",
        "## Robustheit: mehrere Marktwelten (Monte-Carlo)",
        "",
        f"Jede Strategie läuft in {data['seeds']} unabhängigen synthetischen Welten je Markt. "
        "Eine einzelne Zahl ist ein Pfad durch einen Datensatz; die Verteilung zeigt, "
        "wie viel davon Zufall ist. `Anteil positiv` ist das belastbarste Kriterium.",
        "",
        *_mc_table(report),
        "",
        "## Robustheit: Walk-Forward (aufeinanderfolgende Quartale)",
        "",
        "Der 2025/2026-Split ist ein Testfenster. Hier laufen dieselben Strategien über "
        "alle aufeinanderfolgenden 3-Monats-Fenster: Eine Edge, die nur in einem Quartal "
        "existiert, ist keine Edge.",
        "",
        *_walk_forward_table(report),
        "",
        "## Statistik und Multiple Testing",
        "",
        f"Getestet wurden **{len(results)} Varianten**. Bei so vielen Versuchen ist ein "
        "scheinbarer Sieger fast garantiert. Der Deflated Sharpe (Bailey & López de Prado) "
        "gibt die Wahrscheinlichkeit an, dass der Sharpe **nach** Korrektur um die Anzahl "
        "der Versuche noch über null liegt; 95 %+ ist belastbar, unter 90 % ist es Rauschen.",
        "",
        *_stats_table(results),
    ]
    if pbo:
        lines += ["", "**PBO je Markt (CSCV, 8 Blöcke, alle Strategien):**", ""]
        for key, entry in sorted(pbo.items()):
            if key == "overall":
                continue
            if "pbo" in entry:
                lines.append(
                    f"- {key}: {_fmt(str(entry['pbo'] * 100), 1)} % "
                    f"({entry['splits']} Splits, {entry['strategies']} Strategien)"
                )
            else:
                lines.append(f"- {key}: nicht berechenbar ({entry.get('error')})")

    lines += ["", "## Baseline-Detail (2 Jahre, mit Kosten)", "", _ranking_table(traded, "baseline")]
    if untraded:
        lines += [
            "",
            "### Läufe ohne Trades (Fail-Closed, kein Fehler)",
            "",
            "| Strategie | Markt | Häufigster Grund |",
            "|---|---|---|",
        ]
        for entry in sorted(untraded, key=lambda r: r["strategy"]):
            reason = next(iter(entry["reasons"].items()), ("—", 0))
            lines.append(f"| `{entry['strategy']}` | {entry['market']} | {reason[0]} ({reason[1]}×) |")

    lines += [
        "",
        "## Exit-Policy-Vergleich",
        "",
        "`baseline` folgt der Buchregel (Profit-Ziel, Stop, Verfall). `next_quote` ist das "
        "alte Engine-Verhalten: Schließen beim nächsten Snapshot, also Mark-to-Market ohne "
        "Theta-Ertrag. Die Differenz zeigt, wie stark das Ergebnis von der Exit-Logik abhängt.",
        "",
        "| Strategie | Markt | Netto halten | Netto 1 Snapshot | Differenz |",
        "|---|---|---:|---:|---:|",
    ]
    for entry in sorted(traded, key=lambda r: r["strategy"]):
        hold = float(entry["baseline"]["net_pnl"])
        week = float(entry["next_quote"]["net_pnl"])
        lines.append(
            f"| `{entry['strategy']}` | {entry['market']} | {_fmt(str(hold))} "
            f"| {_fmt(str(week))} | {_fmt(str(hold - week))} |"
        )

    lines += [
        "",
        "## Exit-Gründe (Baseline)",
        "",
        "| Strategie | Markt | Profit-Ziel | Verfall | Stop-Loss | Halte-Cap | Letzter Snapshot |",
        "|---|---|---:|---:|---:|---:|---:|",
    ]
    for entry in sorted(traded, key=lambda r: r["strategy"]):
        reasons = entry["exit_reasons"]
        lines.append(
            f"| `{entry['strategy']}` | {entry['market']} "
            f"| {reasons.get('PROFIT_TARGET', 0)} | {reasons.get('EXPIRY', 0)} "
            f"| {reasons.get('STOP_LOSS', 0)} | {reasons.get('MAX_HOLDING_BARS', 0)} "
            f"| {reasons.get('FINAL_SNAPSHOT', 0)} |"
        )

    lines += ["", "## Out-of-Sample: Test 2026 (Strategie unverändert, nur andere Daten)", "",
              _ranking_table([e for e in traded if e["test"]["total_trades"] > 0], "test"),
              "", "## Kosten-Sensitivität", "",
              "| Strategie | Markt | Netto ohne Kosten | Netto mit Kosten | Kosten-Drag |",
              "|---|---|---:|---:|---:|"]
    for entry in sorted(traded, key=lambda r: r["strategy"]):
        no_cost = float(entry["no_costs"]["net_pnl"])
        with_cost = float(entry["baseline"]["net_pnl"])
        lines.append(
            f"| `{entry['strategy']}` | {entry['market']} | {_fmt(str(no_cost))} "
            f"| {_fmt(str(with_cost))} | {_fmt(str(no_cost - with_cost))} |"
        )

    lines += ["", "## Stresstests (Schock pro Trade)", "",
              "| Strategie | Markt | Baseline | Crash | Spike |", "|---|---|---:|---:|---:|"]
    for entry in sorted(traded, key=lambda r: r["strategy"]):
        lines.append(
            f"| `{entry['strategy']}` | {entry['market']} | {_fmt(entry['baseline']['net_pnl'])} "
            f"| {_fmt(entry['stress_crash']['net_pnl'])} | {_fmt(entry['stress_spike']['net_pnl'])} |"
        )

    lines += ["", "## Regime-Analyse (Baseline-Trades nach Entry-Regime)", ""]
    for entry in sorted(traded, key=lambda r: r["strategy"]):
        analysis = entry["regime_analysis"]
        if not analysis:
            continue
        lines += [f"### `{entry['strategy']}` / {entry['market']}", "",
                  "| Regime | Trades | Win-Rate | Expectancy | Netto-PnL |",
                  "|---|---:|---:|---:|---:|"]
        for regime, stats in analysis.items():
            lines.append(
                f"| {regime} | {stats['trades']} | {_pct(stats['win_rate'])} "
                f"| {_fmt(stats['expectancy'])} | {_fmt(stats['net_pnl'])} |"
            )
        lines.append("")

    lines += ["## Skip- und Block-Gründe (Baseline, Top 5 je Lauf)", "",
              "Zeigt, warum die Strategien nicht gehandelt haben — Filter, Sizing und "
              "Risk-Gate sind damit nachvollziehbar.", ""]
    for entry in sorted(traded, key=lambda r: r["strategy"]):
        top = list(entry["reasons"].items())[:5]
        if not top:
            continue
        lines += [f"### `{entry['strategy']}` / {entry['market']}", "",
                  "| Grund | Anzahl |", "|---|---:|"]
        for reason, count in top:
            lines.append(f"| {reason} | {count} |")
        lines.append("")

    lines += [
        "## Methodik",
        "",
        "1. **Daten**: Zwei-Regime-GBM (calm: 8 % Drift/13 % Vol; stress: −18 % Drift/30 % Vol, "
        f"Markov-Wechsel 2 %/Woche) mit {data['frequency']} Auflösung, deterministisch aus dem "
        "Seed. Optionsscheine werden mit Black-Scholes inkl. Volatilitäts-Smile und Put-Skew "
        "bepreist; Bid/Ask-Spread wächst mit der Entfernung vom Geld, Open Interest und "
        "Volumen nehmen nach außen ab. Verfälle sind auf echte Freitage verankert "
        "(kurzfristig Weeklies, danach Monthlies), damit Kontrakte über Snapshots hinweg "
        "existieren.",
        "2. **Snapshots**: jeder Zeitpunkt ein vollständiger, punktgenauer `MarketSnapshot` "
        "(alle Zeitstempel identisch, `data_quality=COMPLETE`), damit das Risk-Gate "
        "wie in Produktion prüft (Frische, Spread, Liquidität, Kapital).",
        "3. **Ausführung**: Engine mit ungünstiger Slippage und Gebühr je Leg; Ausstieg "
        "immer auf der ungünstigen Seite (Verkauf zum Bid, Kauf zum Ask).",
        "4. **Varianten**: Baseline, Exit-Policy-Vergleich, Kosten-Sensitivität, "
        "chronologischer Train/Test-Split, zwei Schock-Szenarien.",
        "5. **Robustheit**: Monte-Carlo über unabhängige Marktwelten, Walk-Forward über "
        "aufeinanderfolgende Quartale, Benchmark-Vergleich und Multiple-Testing-Korrektur.",
        "6. **Kein Look-ahead**: Entscheidungen sehen nur den aktuellen Snapshot; "
        "Train und Test sind disjunkt und werden mit eigenem Startkapital gerechnet.",
        "",
        "## Grenzen",
        "",
        (
            "- Die Daten sind **synthetisch**. Sie prüfen Konsistenz, Verhalten und relative "
            "Unterschiede, nicht die historische Rendite."
            if data.get("data_source") != "imported"
            else "- Die Optionspreise sind echte Schlusskurse, **Spanne und Open Interest "
            "nicht**: Spreads sind modelliert, Open Interest fehlt (Risk-Profil "
            "`no-open-interest`), die IV ist aus dem Close invertiert. Ausführungs- und "
            "Liquiditätsannahmen bleiben deshalb Näherungen."
        ),
        "- Das Volatilitätsniveau der Chains folgt der realisierten Volatilität mit Rauschen; "
        "echte Earnings-Events, Dividenden, Zinsänderungen und Ausübungszuweisungen fehlen.",
        "- Eine offene Campaign zur Zeit: Kapital ist nie parallel investiert, was die "
        "realisierte Rendite systematisch unterschätzt.",
        "- Der Stop-Loss greift beim vollen definierten Maximalverlust des Intents, "
        "nicht bei einem Teil davon (konservativ, keine willkürlichen Schwellen).",
        "- Strategien mit langer Laufzeit haben wenige Trades; die Kennzahlen sind dann "
        "statistisch schwach. Die Spalten Trades und Konfidenzintervall zeigen das.",
        "- Der Zufallseinstieg hat dieselbe Exit- und Kostenlogik, aber nur eine Ausprägung; "
        "er ist eine Untergrenze, kein vollständiger Zufallstest.",
        "- Walk-Forward misst Stabilität über Zeit; die Strategien haben keine gefitteten "
        "Parameter, daher wird kein Training verwendet.",
        "- Läufe ohne Trades sind Fail-Closed-Verhalten (z. B. `coveredcall` ohne "
        "Aktienposition, `smallaccount` unter Mindestkapital) und keine Fehler.",
        "",
    ]
    return "\n".join(lines)


def write_reports(report: dict[str, Any], output_dir: str | Path) -> dict[str, Path]:
    """Write summary.json, summary.md, trades.csv and equity SVGs."""
    target = Path(output_dir)
    target.mkdir(parents=True, exist_ok=True)

    json_path = target / "summary.json"
    json_path.write_text(
        json.dumps(report, indent=1, ensure_ascii=False), encoding="utf-8"
    )
    md_path = target / "summary.md"
    md_path.write_text(_summary_markdown(report), encoding="utf-8")

    csv_path = target / "trades.csv"
    with csv_path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.writer(handle)
        writer.writerow(
            ["strategy", "market", "entry_time", "exit_time", "net_pnl",
             "fees", "slippage", "max_loss", "exit_reason", "missing_exit_quotes"]
        )
        for entry in report["results"]:
            for trade in entry["trades"]:
                writer.writerow(
                    [entry["strategy"], entry["market"], trade["entry_time"],
                     trade["exit_time"], trade["net_pnl"], trade["fees"],
                     trade["slippage"], trade["max_loss"], trade["exit_reason"],
                     trade["missing_exit_quotes"]]
                )

    svg_paths: list[Path] = []
    for entry in report["results"]:
        curve = entry["equity_curve"]
        if not curve or entry["baseline"]["total_trades"] == 0:
            continue
        values = [float(p["equity"]) for p in curve]
        labels = [curve[0]["timestamp"][:10], curve[-1]["timestamp"][:10]]
        svg = line_chart(
            values,
            labels,
            label=f"Equity {entry['strategy']} {entry['market']}",
            reference=float(entry["baseline"]["initial_equity"]),
        )
        svg_path = target / f"equity_{entry['strategy']}_{entry['market']}.svg"
        svg_path.write_text(
            f"<!DOCTYPE html>\n<html><head><meta charset=\"utf-8\">"
            f"<title>{entry['strategy']} {entry['market']}</title></head>"
            f"<body><h1>{entry['strategy']} / {entry['market']}</h1>{svg}</body></html>",
            encoding="utf-8",
        )
        svg_paths.append(svg_path)

    return {
        "json": json_path,
        "markdown": md_path,
        "trades_csv": csv_path,
        "equity_svgs": svg_paths,  # type: ignore[dict-item]
    }
