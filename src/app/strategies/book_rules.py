"""Deterministic rule helpers extracted from the five source books.

Pure functions only: no I/O, no invented prices. Every helper returns an
explicit value or ``None``/``False`` so callers can fail closed with a
reason code. Book values are cited in docstrings; parameters the books
do not define are marked ``[NICHT DEFINIERT]`` and must be supplied by
the caller (see ``docs/BOOK_STRATEGY_RULEBOOK.md``).
"""
from __future__ import annotations

from datetime import date
from decimal import Decimal

from app.schemas import OptionQuote, OptionRight

# --- Strasse, "Options Trading Income Backed by 5 Years of Data" ---

#: IV/RV filter (Ch. 7): sell only when 30-day IV >= 20-day realized vol.
#: Backtest: filter said yes on ~51% of days (35% in 2022).
IV_RV_MIN_RATIO = Decimal("1.0")

#: Red-day sizing (Ch. 7/14/15/16): 3 units after a red day, else 1.
RED_DAY_MULTIPLIER = Decimal("3")

#: Default unit size for the six-name strategies (Ch. 14-16, 18).
UNIT_PCT = Decimal("0.01")

#: Friday-only variants (Ch. 14/15): 5% per unit, 15% after a red day.
FRIDAY_UNIT_PCT = Decimal("0.05")
FRIDAY_RED_DAY_MULTIPLIER = Decimal("3")

#: Delta ladder (Ch. 3): 25-30 beginner, 35 sweet spot, 45-50 aggressive.
DELTA_BEGINNER = Decimal("0.25")
DELTA_SWEET_SPOT = Decimal("0.35")
DELTA_AGGRESSIVE = Decimal("0.50")

#: DTE ladder (Ch. 4): 30-35 days best balance; 14 for weekly; 100 long.
DTE_WEEKLY = 14
DTE_MONTHLY = 30
DTE_PLAYBOOK = 35
DTE_LONG = 100

#: Exit ladder (Ch. 5): short options hold to expiry, longer take profit.
TP_100D = Decimal("0.20")
TP_35D = Decimal("0.35")
TP_SMALL_ACCOUNT = Decimal("0.50")

#: Rolling overlay (Ch. 9): default is NO rolling. If used: trigger at
#: T-2 when in the money, same strike, +35 DTE, for a credit, max 3 rolls.
ROLL_TRIGGER_DTE = 2
ROLL_EXTENSION_DTE = 35
ROLL_MAX = 3

#: Sizing guardrails (Ch. 18): <=2% per put, <50% of account in open puts.
MAX_PCT_PER_PUT = Decimal("0.02")
MAX_PCT_OPEN_PUTS = Decimal("0.50")

# --- Lawrence, "How to Turn Every Friday into Payday" (KaChing) ---

#: Long insurance put (Ch. 7): ~120 DTE (90-120), past next earnings.
KACHING_LONG_DTE = 120
KACHING_LONG_DTE_MIN = 90
#: Long-put delta: 25% standard, 35-40% risk-on; roll if below 25%.
KACHING_LONG_DELTA = Decimal("0.25")
KACHING_LONG_DELTA_RISK_ON = Decimal("0.35")
KACHING_LONG_DELTA_MIN = Decimal("0.25")
#: Short weekly put (Ch. 7): 8 DTE (Thu -> next Fri), ATM 50 delta.
KACHING_SHORT_DTE = 8
KACHING_SHORT_DELTA = Decimal("0.50")
KACHING_SHORT_DELTA_CONSERVATIVE = Decimal("0.27")
KACHING_SHORT_DELTA_MID = Decimal("0.38")
#: Risk per trade (Ch. 7/11): <=5%, mostly 3%.
KACHING_MAX_RISK_PCT = Decimal("0.05")
KACHING_TYPICAL_RISK_PCT = Decimal("0.03")
#: Profit taking (Ch. 11): bank 80% of premium; 40-50% if volatile.
KACHING_TAKE_PROFIT_PCT = Decimal("0.80")
KACHING_TAKE_PROFIT_VOLATILE = Decimal("0.40")
#: Close the long put 30 days before expiry (Ch. 8).
KACHING_LONG_CLOSE_DTE = 30
#: Supersize bull-call spread stop (Ch. 13): exit at -35%.
KACHING_SPREAD_STOP_PCT = Decimal("0.35")
#: Supersize long call (Ch. 13): 50/50 intrinsic/time value, ~70 delta.
KACHING_SUPERSIZE_DELTA = Decimal("0.70")

# --- Domm/Ahrens, "All Market Trading Profits" (AMP 1-2-2) ---

#: Book construction (Ch. 7.1): +1x 30-delta, -2x 18-delta, +2x 3-delta.
AMP_UPPER_LONG_DELTA = Decimal("0.30")
AMP_MIDDLE_SHORT_DELTA = Decimal("0.18")
AMP_LOWER_LONG_DELTA = Decimal("0.03")
#: ~150 DTE, 100-250 SPX points OTM (Ch. 7.1).
AMP_DTE = 150
AMP_OTM_POINTS_MIN = 250
AMP_OTM_POINTS_MAX = 100
#: Campaign: 4 layers, each 1/4 of max allocation (Ch. 7.4).
AMP_CAMPAIGN_LAYERS = 4
#: Position sizing buffer (Ch. 7.3): worst-case margin <= 80% of NLV.
AMP_SIZING_BUFFER_PCT = Decimal("0.80")
#: Profit stacking with stocks: <=50% conservative (Ch. 7.2).
AMP_PROFIT_STACK_MAX_PCT = Decimal("0.50")


def iv_rv_filter_passes(iv_20d_hv_ratio: Decimal | None) -> bool:
    """Strasse Ch. 7 filter: sell only when IV >= 20-day realized vol.

    Missing data never passes (fail closed).
    """
    if iv_20d_hv_ratio is None:
        return False
    return iv_20d_hv_ratio >= IV_RV_MIN_RATIO


def red_day_units(red_day: bool, *, multiplier: Decimal = RED_DAY_MULTIPLIER) -> Decimal:
    """Units to sell: 3 after a red day, else 1 (Strasse Ch. 7)."""
    return multiplier if red_day else Decimal("1")


def unit_cash(account_equity: Decimal, unit_pct: Decimal = UNIT_PCT) -> Decimal:
    """Cash collateral for one unit: ``unit_pct`` of account equity."""
    return account_equity * unit_pct


def whole_contracts_for_cash(cash: Decimal, strike: Decimal) -> Decimal:
    """Whole cash-secured-put contracts affordable with ``cash``.

    ``cash_per_contract = strike * 100`` (Strasse Ch. 18/19). Returns 0
    when not even one contract fits; callers must skip (no fractions).
    """
    cash_per_contract = strike * Decimal("100")
    if cash_per_contract <= 0:
        return Decimal("0")
    return (cash / cash_per_contract).to_integral_value(rounding="ROUND_FLOOR")


def short_put_max_loss_per_contract(strike: Decimal, entry_credit: Decimal) -> Decimal:
    """Worst-case loss of a cash-secured short put at underlying = 0.

    ``strike * 100 - entry_credit * 100``. Excludes fees/assignment.
    """
    return max(strike * Decimal("100") - entry_credit * Decimal("100"), Decimal("0"))


def spread_max_loss_per_contract(width: Decimal, net_credit: Decimal) -> Decimal:
    """Max loss of a defined-risk vertical credit spread per contract."""
    return max((width - net_credit) * Decimal("100"), Decimal("0"))


def profit_target_price(entry_price: Decimal, take_profit_pct: Decimal) -> Decimal:
    """Buyback limit that realizes ``take_profit_pct`` of the entry price.

    Strasse Ch. 19: GTC limit = entry last trade * (1 - take_profit).
    E.g. 35% target on $6.47 -> $4.21. For a short put the entry price
    is the premium received; for a debit spread it is the debit paid.
    """
    return entry_price * (Decimal("1") - take_profit_pct)


def roll_triggered(*, dte: int, in_the_money: bool, profit_target_hit: bool) -> bool:
    """Strasse Ch. 9 roll trigger: ITM at T-2 without hitting the target."""
    return in_the_money and dte <= ROLL_TRIGGER_DTE and not profit_target_hit


def amp_position_delta(
    upper_long_delta: Decimal,
    middle_short_delta: Decimal,
    lower_long_delta: Decimal,
) -> Decimal:
    """Net delta of one AMP 1-2-2 tranche: +1x30 -2x18 +2x3 = 0 (Ch. 7.1)."""
    return (
        upper_long_delta
        - Decimal("2") * middle_short_delta
        + Decimal("2") * lower_long_delta
    )


def amp_planned_capital(max_margin_requirement: Decimal) -> Decimal:
    """Planned capital per tranche (Ch. 7.3): max margin / 0.80 buffer."""
    if max_margin_requirement <= 0:
        return Decimal("0")
    return max_margin_requirement / AMP_SIZING_BUFFER_PCT


def kaching_max_loss_per_contract(
    short_strike: Decimal, long_strike: Decimal, weekly_credit: Decimal
) -> Decimal:
    """KaChing max loss per contract: (short - long - weekly credit) * 100.

    Ch. 7 example: ($74 - $70 - $1.28) * 100 = $272.
    """
    return max((short_strike - long_strike - weekly_credit) * Decimal("100"), Decimal("0"))


def kaching_contracts_for_risk(
    account_equity: Decimal,
    max_loss_per_contract: Decimal,
    *,
    risk_pct: Decimal = KACHING_TYPICAL_RISK_PCT,
) -> Decimal:
    """Whole KaChing contracts within ``risk_pct`` of equity (Ch. 7/11)."""
    if max_loss_per_contract <= 0:
        return Decimal("0")
    budget = account_equity * risk_pct
    return (budget / max_loss_per_contract).to_integral_value(rounding="ROUND_FLOOR")


def select_quote_by_dte_and_delta(
    quotes: list[OptionQuote],
    *,
    underlying: str,
    right: OptionRight,
    target_dte: int,
    target_delta: Decimal,
    excluded: set[str] | None = None,
) -> OptionQuote | None:
    """Deterministically pick the quote nearest (target DTE, target delta).

    Sort key: (|DTE - target|, |delta - target|, expiration, strike,
    symbol). ``as_of`` is taken from the first candidate; quotes without
    a usable ``as_of`` are ignored. Returns ``None`` when no candidate
    exists (callers must fail closed, never invent a leg).
    """
    excluded = excluded or set()
    candidates = [
        q
        for q in quotes
        if q.right == right
        and q.underlying_symbol.upper() == underlying.upper()
        and q.option_symbol not in excluded
        and q.delta is not None
    ]
    if not candidates:
        return None
    anchor = candidates[0].as_of.date()

    def key(q: OptionQuote) -> tuple:
        dte = (q.expiration - anchor).days
        return (
            abs(dte - target_dte),
            abs(abs(q.delta) - target_delta),
            q.expiration,
            q.strike,
            q.option_symbol,
        )

    return min(candidates, key=key)


def earnings_conflict(
    earnings_dates: list[date],
    *,
    as_of: date,
    expiration: date,
) -> bool:
    """True when an earnings date falls inside (as_of, expiration].

    Strasse Ch. 19 / Lawrence Ch. 11: never trade through earnings.
    """
    return any(as_of < d <= expiration for d in earnings_dates)


def dte_of(quote: OptionQuote, as_of: date) -> int:
    """Calendar days from ``as_of`` to the quote expiration."""
    return (quote.expiration - as_of).days
