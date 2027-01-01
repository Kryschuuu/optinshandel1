"""Small dependency-free SVG charts for the trading journal (works offline and in print)."""

from __future__ import annotations

from collections.abc import Sequence
from html import escape

GREEN, RED, BLUE, GREY, INK = "#15803d", "#b91c1c", "#1d4ed8", "#cbd5e1", "#334155"
WIDTH, HEIGHT, LEFT, RIGHT, TOP, BOTTOM = 720, 260, 78, 14, 14, 30


def number(value: float, digits: int = 2) -> str:
    """German number format: 10.000,50."""
    text = f"{round(value, digits) + 0.0:,.{digits}f}"  # + 0.0 turns -0.0 into 0.0
    return text.replace(",", "\u0000").replace(".", ",").replace("\u0000", ".")


def empty(message: str) -> str:
    return f'<p class="empty">{escape(message)}</p>'


def _svg(body: str, label: str, height: int = HEIGHT) -> str:
    return (
        f'<svg viewBox="0 0 {WIDTH} {height}" role="img" aria-label="{escape(label)}">{body}</svg>'
    )


def _text(x: float, y: float, text: str, anchor: str = "start", colour: str = INK) -> str:
    return (
        f'<text x="{x:.1f}" y="{y:.1f}" text-anchor="{anchor}" fill="{colour}">'
        f"{escape(text)}</text>"
    )


def _line(x1: float, y1: float, x2: float, y2: float, colour: str = GREY, dash: str = "") -> str:
    style = f' stroke-dasharray="{dash}"' if dash else ""
    return (
        f'<line x1="{x1:.1f}" y1="{y1:.1f}" x2="{x2:.1f}" y2="{y2:.1f}" stroke="{colour}"{style}/>'
    )


def _scale(low: float, high: float):
    if high - low < 1e-9:
        low, high = low - 1, high + 1
    span = HEIGHT - TOP - BOTTOM

    def y(value: float) -> float:
        return TOP + (high - value) / (high - low) * span

    middle = (low + high) / 2
    if low <= 0 <= high:
        middle = 0.0 if min(-low, high) > (high - low) * 0.1 else None
    grid = "".join(
        _line(LEFT, y(v), WIDTH - RIGHT, y(v))
        + _text(LEFT - 8, y(v) + 4, number(v, 0 if abs(high) >= 100 else 2), "end")
        for v in (low, middle, high)
        if v is not None
    )
    return y, grid


def line_chart(
    values: Sequence[float],
    labels: Sequence[str],
    *,
    label: str,
    colour: str = BLUE,
    reference: float | None = None,
    area_to: float | None = None,
) -> str:
    if not values:
        return empty("Noch keine Daten.")
    extra = [v for v in (reference, area_to) if v is not None]
    y, grid = _scale(min(*values, *extra, values[0]), max(*values, *extra, values[0]))
    step = (WIDTH - LEFT - RIGHT) / max(len(values) - 1, 1)
    points = [(LEFT + i * step, y(v)) for i, v in enumerate(values)]
    body = grid
    if reference is not None:
        body += _line(LEFT, y(reference), WIDTH - RIGHT, y(reference), INK, "4 4")
    path = " ".join(f"{px:.1f},{py:.1f}" for px, py in points)
    if area_to is not None:
        body += (
            f'<polygon points="{LEFT},{y(area_to):.1f} {path} {points[-1][0]:.1f},'
            f'{y(area_to):.1f}" fill="{colour}" fill-opacity="0.15"/>'
        )
    body += f'<polyline points="{path}" fill="none" stroke="{colour}" stroke-width="2"/>'
    if len(points) == 1:
        body += f'<circle cx="{points[0][0]:.1f}" cy="{points[0][1]:.1f}" r="4" fill="{colour}"/>'
    body += _text(LEFT, HEIGHT - 8, labels[0])
    if len(labels) > 1:
        body += _text(WIDTH - RIGHT, HEIGHT - 8, labels[-1], "end")
    return _svg(body, label)


def bar_chart(values: Sequence[float], labels: Sequence[str], *, label: str) -> str:
    """Vertical bars around zero; green for gains, red for losses."""
    if not values:
        return empty("Noch keine abgeschlossenen Trades.")
    y, grid = _scale(min(0.0, *values), max(0.0, *values))
    slot = (WIDTH - LEFT - RIGHT) / len(values)
    body = grid + _line(LEFT, y(0), WIDTH - RIGHT, y(0), INK)
    every = max(1, len(values) // 10)
    for i, (value, text) in enumerate(zip(values, labels, strict=True)):
        x = LEFT + i * slot + slot * 0.15
        top, bottom = sorted((y(value), y(0)))
        body += (
            f'<rect x="{x:.1f}" y="{top:.1f}" width="{min(slot * 0.7, 60):.1f}" '
            f'height="{max(bottom - top, 1):.1f}" fill="{GREEN if value >= 0 else RED}">'
            f"<title>{escape(text)}: {number(value)}</title></rect>"
        )
        if i % every == 0:
            body += _text(x, HEIGHT - 8, text)
    return _svg(body, label)


def hbar_chart(
    items: Sequence[tuple[str, float]], *, label: str, signed: bool = False, digits: int = 0
) -> str:
    """Horizontal bars with labels, e.g. P&L per symbol or decision reasons."""
    if not items:
        return empty("Noch keine Daten.")
    row, left, right = 24, 230, 90
    largest = max(abs(v) for _, v in items) or 1
    span = WIDTH - left - right
    zero = left + span / 2 if signed else left
    reach = span / 2 if signed else span
    body = ""
    for i, (name, value) in enumerate(items):
        y = i * row + 4
        length = abs(value) / largest * reach
        x = zero - length if value < 0 else zero
        colour = (GREEN if value >= 0 else RED) if signed else BLUE
        body += _text(left - 8, y + 13, name, "end")
        body += (
            f'<rect x="{x:.1f}" y="{y}" width="{max(length, 1):.1f}" height="16" fill="{colour}"/>'
        )
        body += _text(WIDTH - 4, y + 13, number(value, digits), "end")
    return _svg(body, label, len(items) * row + 8)


def donut(wins: int, losses: int) -> str:
    total = wins + losses
    if not total:
        return empty("Noch keine abgeschlossenen Trades.")
    share = wins / total * 100
    ring = (
        '<circle cx="360" cy="130" r="90" fill="none" stroke="{}" stroke-width="32" '
        'pathLength="100" stroke-dasharray="{} 100" transform="rotate(-90 360 130)"/>'
    )
    body = ring.format(RED, 100) + ring.format(GREEN, f"{share:.2f}")
    body += _text(360, 136, f"{number(share, 0)} % Gewinner", "middle")
    body += _text(500, 120, f"Gewinne: {wins}", colour=GREEN)
    body += _text(500, 145, f"Verluste: {losses}", colour=RED)
    return _svg(body, "Anteil Gewinn- und Verlusttrades")


def payoff_chart(short_strike: float, long_strike: float, credit: float, contracts: float) -> str:
    """Profit or loss of a bull put spread at expiry; ``credit`` is the total in USD."""
    size = 100 * contracts

    def pnl(price: float) -> float:
        return credit - (max(short_strike - price, 0) - max(long_strike - price, 0)) * size

    width = short_strike - long_strike
    prices = [long_strike - width, long_strike, short_strike, short_strike + width]
    values = [pnl(p) for p in prices]
    y, grid = _scale(min(values), max(values))

    def x(price: float) -> float:
        return LEFT + (price - prices[0]) / (prices[-1] - prices[0]) * (WIDTH - LEFT - RIGHT)

    breakeven = short_strike - credit / size
    path = " ".join(f"{x(p):.1f},{y(v):.1f}" for p, v in zip(prices, values, strict=True))
    body = grid + _line(LEFT, y(0), WIDTH - RIGHT, y(0), INK)
    body += f'<polyline points="{path}" fill="none" stroke="{BLUE}" stroke-width="3"/>'
    body += _line(x(breakeven), TOP, x(breakeven), HEIGHT - BOTTOM, RED, "4 4")
    body += _text(x(breakeven), TOP + 12, f"Break-even {number(breakeven)}", "middle", RED)
    body += _text(x(long_strike), HEIGHT - 8, f"Long {number(long_strike)}", "middle")
    body += _text(x(short_strike), HEIGHT - 8, f"Short {number(short_strike)}", "middle")
    return _svg(body, "Gewinn und Verlust der offenen Position am Verfallstag")
