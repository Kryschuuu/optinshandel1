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
from collections import Counter, defaultdict
from datetime import UTC, date, datetime, time, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

from app.backtest.models import BacktestResult
from app.backtest.suite import BacktestSuite, stress_result
from app.charts import line_chart
from app.schemas import (
    DataQuality,
    MarketRegime,
    MarketSnapshot,
    OptionQuote,
    OptionRight,
    RegimeState,
)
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

#: Weekly expiration grid (days from snapshot), like a real chain. A full
#: weekly grid is required so contracts entered in week N still exist in
#: week N+1 — the backtest engine closes at the next available quote.
#: The 0-DTE expiry lets 7-DTE contracts close at expiry week. Covers the
#: book DTE targets 8/14/30/35/100/120/150 via nearest-expiry selection.
EXPIRY_DTDS = tuple(range(0, 106, 7))
#: Fixed absolute strike grid (multiples of STRIKE_STEP within
#: [STRIKE_WINDOW_LOW, STRIKE_WINDOW_HIGH] x spot), like a real chain.
#: Moneyness-relative strikes would shift with spot and break contract
#: persistence across weeks.
STRIKE_STEP = 5.0
STRIKE_WINDOW_LOW = 0.80
STRIKE_WINDOW_HIGH = 1.20

SOURCE = "synthetic-benchmark"

# Two-regime GBM parameters (annualised).
_CALM_DRIFT, _CALM_VOL = 0.08, 0.13
_STRESS_DRIFT, _STRESS_VOL = -0.18, 0.30
_SWITCH_PROB = 0.02  # per week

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
    """All Fridays in [start, end] (start must be a Friday)."""
    days = []
    current = start
    while current <= end:
        days.append(current)
        current += timedelta(days=7)
    return days


def _price_path(
    start_price: float, weeks: int, rng: random.Random
) -> list[tuple[float, str, float]]:
    """Weekly GBM path with Markov regime switching.

    Returns one ``(spot, regime, weekly_return)`` tuple per week, where
    ``regime`` is ``"calm"`` or ``"stress"`` and ``weekly_return`` is the
    log return that produced this week's spot (0.0 for the first week).
    """
    spot = start_price
    regime = "calm"
    path: list[tuple[float, str, float]] = []
    for week in range(weeks):
        if week > 0 and rng.random() < _SWITCH_PROB:
            regime = "stress" if regime == "calm" else "calm"
        drift, vol = (
            (_CALM_DRIFT, _CALM_VOL) if regime == "calm" else (_STRESS_DRIFT, _STRESS_VOL)
        )
        weekly_return = (drift - 0.5 * vol * vol) / 52.0 + vol / math.sqrt(52.0) * rng.gauss(0.0, 1.0)
        spot *= math.exp(weekly_return)
        path.append((spot, regime, weekly_return if week > 0 else 0.0))
    return path


def _realized_vol(returns: list[float]) -> float:
    """Annualised realised vol from weekly log returns (needs >= 2)."""
    if len(returns) < 2:
        return _CALM_VOL
    mean = sum(returns) / len(returns)
    variance = sum((r - mean) ** 2 for r in returns) / (len(returns) - 1)
    return math.sqrt(variance * 52.0)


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
    """Full call/put chain: weekly expirations x fixed strikes, BS-priced."""
    quotes: list[OptionQuote] = []
    low = math.floor(STRIKE_WINDOW_LOW * spot / STRIKE_STEP) * STRIKE_STEP
    high = math.ceil(STRIKE_WINDOW_HIGH * spot / STRIKE_STEP) * STRIKE_STEP
    strikes = [low + i * STRIKE_STEP for i in range(int((high - low) / STRIKE_STEP) + 1)]
    for dte in EXPIRY_DTDS:
        expiration = as_of.date() + timedelta(days=dte)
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
) -> list[MarketSnapshot]:
    """Generate deterministic weekly snapshots for one market.

    Same ``seed`` always produces identical snapshots. Each snapshot is a
    complete, point-in-time-consistent ``MarketSnapshot`` (all timestamps
    equal) that passes the production risk gate's data requirements.
    """
    if symbol not in MARKETS and start_price is None:
        raise ValueError(f"Unknown market {symbol!r}; pass start_price for custom symbols")
    rng = random.Random(f"{seed}:{symbol}")
    days = fridays(start, end)
    path = _price_path(start_price or MARKETS[symbol], len(days), rng)

    snapshots: list[MarketSnapshot] = []
    returns: list[float] = []
    for day, (spot, regime_name, weekly_return) in zip(days, path, strict=True):
        if weekly_return != 0.0:
            returns.append(weekly_return)
        realized = _realized_vol(returns[-20:])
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
            red_day=weekly_return < -0.01,
            tail_risk_score=Decimal(f"{tail_risk:.4f}"),
            metadata={
                "synthetic_regime": regime_name,
                "weekly_return": f"{weekly_return:.6f}",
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


def run_benchmark(
    *,
    markets: dict[str, float] | None = None,
    strategies: tuple[str, ...] | list[str] | None = None,
    seed: int = 42,
    initial_equity: Decimal = DEFAULT_INITIAL_EQUITY,
    risk_budget: Decimal = DEFAULT_RISK_BUDGET,
    fee_per_leg: Decimal = DEFAULT_FEE_PER_LEG,
    slippage_bps: Decimal = DEFAULT_SLIPPAGE_BPS,
    shock_pct: Decimal = DEFAULT_SHOCK_PCT,
    data_dir: str | Path | None = None,
    save_data: bool = False,
) -> dict[str, Any]:
    """Run all backtest variants and return the full report structure.

    Variants per (market, strategy): ``baseline`` (full 2 years, with
    costs), ``no_costs`` (cost sensitivity), ``train``/``test``
    (chronological out-of-sample split), ``stress_crash`` and
    ``stress_spike`` (trade-outcome shocks on the baseline).
    """
    markets = markets or MARKETS
    strategies = tuple(strategies or STRATEGY_NAMES)
    run_kwargs: dict[str, Any] = {
        "initial_equity": initial_equity,
        "risk_budget": risk_budget,
        "base_quantity": Decimal("1"),
    }

    results: list[dict[str, Any]] = []
    for symbol, start_price in markets.items():
        if data_dir is not None:
            from app.backtest.loader import load_snapshots

            snapshots = load_snapshots(Path(data_dir) / f"{symbol}.json")
        else:
            snapshots = generate_snapshots(symbol, start_price=start_price, seed=seed)
            if save_data:
                save_snapshots(snapshots, Path("var/backtests/data") / f"{symbol}.json")

        for name in strategies:
            suite = BacktestSuite(
                create_strategy(name),
                slippage_bps=slippage_bps,
                fee_per_leg=fee_per_leg,
                **EXIT_KWARGS,
            )
            baseline = suite.run(snapshots, **run_kwargs)
            # Exit-policy sensitivity: legacy one-snapshot mark-to-market.
            next_quote = BacktestSuite(
                create_strategy(name), slippage_bps=slippage_bps, fee_per_leg=fee_per_leg
            ).run(snapshots, **run_kwargs)
            no_costs = BacktestSuite(create_strategy(name), **EXIT_KWARGS).run(
                snapshots, **run_kwargs
            )
            split = suite.run_split(
                snapshots, train_end=TRAIN_END, test_start=TEST_START, **run_kwargs
            )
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
                    "exit_reasons": _exit_reason_counts(baseline),
                    "train": _metrics(split["train"]),
                    "test": _metrics(split["test"]),
                    "stress_crash": _metrics(
                        stress_result(baseline, scenario="crash", shock_pct=shock_pct)
                    ),
                    "stress_spike": _metrics(
                        stress_result(baseline, scenario="spike", shock_pct=shock_pct)
                    ),
                    "reasons": _reason_counts(baseline),
                    "regime_analysis": _regime_analysis(snapshots, baseline),
                    "monthly_pnl": _monthly_pnl(baseline),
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
            "markets": list(markets),
            "start": START_DATE.isoformat(),
            "end": END_DATE.isoformat(),
            "frequency": "weekly (Friday 16:00 UTC)",
            "expirations_dte": list(EXPIRY_DTDS),
        },
        "parameters": {
            "initial_equity": str(initial_equity),
            "risk_budget": str(risk_budget),
            "fee_per_leg": str(fee_per_leg),
            "slippage_bps": str(slippage_bps),
            "shock_pct": str(shock_pct),
            "exit_policy": EXIT_KWARGS["exit_policy"],
            "close_at_expiry_dte": EXIT_KWARGS["close_at_expiry_dte"],
            "max_holding_bars": MAX_HOLDING_BARS,
            "train_end": TRAIN_END.isoformat(),
            "test_start": TEST_START.isoformat(),
            "risk_gate": "production default (unchanged)",
        },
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

    lines = [
        "# 2-Jahres-Backtest — Bericht",
        "",
        f"Erzeugt: {report['generated_at']}",
        "",
        "> **Wichtiger Hinweis:** Die Daten sind synthetisch (Black-Scholes-Chains auf "
        f"einem Zwei-Regime-GBM-Pfad, Seed {data['seed']}). Der Bericht validiert die "
        "Pipeline und erlaubt den relativen Strategievergleich unter identischen "
        "Bedingungen — er ist **keine Performance-Aussage** und kein Ersatz für "
        "Backtests mit echten historischen Optionsdaten (siehe `docs/BACKTEST_2Y.md`).",
        "",
        "## Überblick",
        "",
        f"- Läufe: {len(results)} ({len(traded)} mit Trades, {len(untraded)} ohne)",
        f"- Baseline-Trades gesamt: {total_trades}; Summe Netto-PnL: {_fmt(str(total_net))}",
        f"- Handelszeitraum: {first} bis {last}",
        "",
        "## Parameter",
        "",
        f"- Snapshot-Frequenz: {data['frequency']}; Expirations (DTE): "
        f"{', '.join(str(dte) for dte in data['expirations_dte'])}",
        f"- Märkte: {', '.join(data['markets'])}",
        f"- Startkapital je Lauf: {_fmt(params['initial_equity'])}; "
        f"Risk Budget je Trade: {_fmt(params['risk_budget'])}",
        f"- Kosten: {_fmt(params['fee_per_leg'])} pro Leg, Slippage {params['slippage_bps']} bps "
        "(ungünstig auf Entry und Exit)",
        f"- Exit-Policy: `{params['exit_policy']}` — Profit-Ziel und Stop kommen aus dem "
        f"Intent, Verfall bei {params['close_at_expiry_dte']} Tagen Restlaufzeit, "
        f"Halte-Cap {params['max_holding_bars']} Bars",
        f"- Out-of-Sample: Train bis {params['train_end'][:10]}, Test ab {params['test_start'][:10]}",
        f"- Stress-Schock: {_pct(params['shock_pct'])} des Startkapitals pro Trade",
        "- Risk-Gate: Produktions-Defaults (unverändert)",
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

    lines += ["", "## Baseline-Detail (2 Jahre, mit Kosten)", "",
              _ranking_table(traded, "baseline")]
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
        "alte Engine-Verhalten: Schließen beim nächsten Snapshot, also Mark-to-Market nach "
        "einer Woche ohne Theta-Ertrag. Die Differenz zeigt, wie stark das Ergebnis von der "
        "Exit-Logik abhängt — ein zentraler Befund für die Bewertung der Buchstrategien.",
        "",
        "| Strategie | Markt | Netto halten | Netto 1 Woche | Differenz |",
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
        "Markov-Wechsel 2 %/Woche), deterministisch aus dem Seed. Optionsscheine werden mit "
        "Black-Scholes inkl. Volatilitäts-Smile und Put-Skew bepreist; Bid/Ask-Spread wächst mit "
        "der Entfernung vom Geld, Open Interest und Volumen nehmen nach außen ab.",
        "2. **Snapshots**: jede Woche ein vollständiger, punktgenauer `MarketSnapshot` "
        "(alle Zeitstempel identisch, `data_quality=COMPLETE`), damit das Risk-Gate "
        "wie in Produktion prüft (Frische, Spread, Liquidität, Kapital).",
        "3. **Ausführung**: Engine mit ungunstiger Slippage und Gebühr je Leg; Ausstieg "
        "immer auf der ungunstigen Seite (Verkauf zum Bid, Kauf zum Ask).",
        "4. **Varianten**: Baseline, Exit-Policy-Vergleich, Kosten-Sensitivität, "
        "chronologischer Train/Test-Split und zwei Schock-Szenarien.",
        "5. **Kein Look-ahead**: Entscheidungen sehen nur den aktuellen Snapshot; "
        "Train und Test sind disjunkt und werden mit eigenem Startkapital gerechnet.",
        "",
        "## Grenzen",
        "",
        "- Die Daten sind **synthetisch**. Sie prüfen Konsistenz, Verhalten und relative "
        "Unterschiede, nicht die historische Rendite.",
        "- Das Volatilitätsniveau der Chains folgt der realisierten Volatilität mit Rauschen; "
        "echte Earnings-Events, Dividenden, Zinsänderungen und Ausübungszuweisungen fehlen.",
        "- Eine offene Campaign zur Zeit: Kapital ist nie parallel investiert, was die "
        "realisierte Rendite systematisch unterschätzt.",
        "- Der Stop-Loss greift beim vollen definierten Maximalverlust des Intents, "
        "nicht bei einem Teil davon (konservativ, keine willkürlichen Schwellen).",
        "- Strategien mit langer Laufzeit haben bei 104 Wochen wenige Trades; die "
        "Kennzahlen sind dann statistisch schwach.",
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
