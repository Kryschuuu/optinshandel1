"""Printable PDF version of a backtest report (optional dependency).

``reportlab`` is optional. This module must stay importable **without** it —
``scripts/backtest_2y.py`` imports it unconditionally and only skips the PDF — so
every ``reportlab`` import lives in :mod:`app.backtest._pdf_layout` and is loaded
lazily inside :func:`render_pdf`.

Install the extra with ``pip install -e '.[pdf]'``.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

try:  # a present-but-broken install must not break the backtest either
    import reportlab  # noqa: F401  (availability probe only)

    REPORTLAB_AVAILABLE = True
except ImportError:
    REPORTLAB_AVAILABLE = False

PDF_HINT = "PDF-Bericht braucht reportlab: pip install -e '.[pdf]'"


class PdfUnavailable(RuntimeError):
    """Raised when reportlab is not installed."""


def render_pdf(
    report: dict[str, Any],
    path: str | Path,
    *,
    files: dict[str, Path] | None = None,
    docs_dir: Path | None = None,
) -> Path:
    """Render ``report`` to ``path`` and return the written file."""
    if not REPORTLAB_AVAILABLE:
        raise PdfUnavailable(PDF_HINT)
    try:
        from app.backtest._pdf_layout import render_pdf as _render
    except ImportError as exc:  # pragma: no cover - broken install
        raise PdfUnavailable(PDF_HINT) from exc

    return _render(report, path, files=files, docs_dir=docs_dir)


def write_pdf(
    report: dict[str, Any],
    path: str | Path,
    *,
    files: dict[str, Path] | None = None,
    docs_dir: Path | None = None,
) -> Path:
    """Convenience wrapper mirroring the other writers."""
    return render_pdf(report, path, files=files, docs_dir=docs_dir)


__all__ = [
    "PDF_HINT",
    "PdfUnavailable",
    "REPORTLAB_AVAILABLE",
    "render_pdf",
    "write_pdf",
]
