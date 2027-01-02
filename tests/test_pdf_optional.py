"""The PDF report must be optional: importing it may never need reportlab.

Runs in a subprocess with ``reportlab`` blocked, which is exactly the situation
on a machine that installed the project without the ``pdf`` extra.
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]

_BLOCKER = """
import builtins, sys
real_import = builtins.__import__
def blocked(name, *args, **kwargs):
    if name.split(".")[0] == "reportlab":
        raise ImportError("reportlab absichtlich blockiert")
    return real_import(name, *args, **kwargs)
builtins.__import__ = blocked
"""


def _run(code: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        [sys.executable, "-c", _BLOCKER + code],
        cwd=REPO_ROOT, capture_output=True, text=True, timeout=120,
    )


def test_pdf_module_imports_without_reportlab():
    result = _run(
        "import app.backtest.pdf_report as pr\n"
        "assert pr.REPORTLAB_AVAILABLE is False, 'reportlab should be blocked'\n"
        "print('ok')\n"
    )
    assert result.returncode == 0, result.stderr
    assert "ok" in result.stdout


def test_write_pdf_without_reportlab_raises_the_install_hint():
    result = _run(
        "import app.backtest.pdf_report as pr\n"
        "try:\n"
        "    pr.write_pdf({}, '/tmp/never.pdf')\n"
        "except pr.PdfUnavailable as exc:\n"
        "    print('HINT', exc)\n"
    )
    assert result.returncode == 0, result.stderr
    assert "pip install -e" in result.stdout


def test_backtest_script_starts_without_reportlab():
    """The CLI imports the PDF module unconditionally — that must not crash."""
    result = _run(
        "import runpy, sys\n"
        "sys.argv = ['backtest_2y.py', '--help']\n"
        "try:\n"
        "    runpy.run_path('scripts/backtest_2y.py', run_name='__main__')\n"
        "except SystemExit as exc:\n"
        "    print('EXIT', exc.code)\n"
    )
    assert result.returncode == 0, result.stderr
    assert "EXIT 0" in result.stdout
    assert "risk-profile" in result.stdout
