"""Command line entry points for backtest, shadow, worker and API serving."""
from __future__ import annotations

import argparse
import sys
from collections.abc import Sequence
from datetime import datetime
from decimal import Decimal
from pathlib import Path

from app.backtest.demo import make_demo_snapshots
from app.backtest.engine import BacktestEngine
from app.backtest.loader import load_snapshots
from app.backtest.shadow import ShadowRunner
from app.backtest.suite import BacktestSuite
from app.config import get_settings
from app.strategies.factory import STRATEGY_NAMES, create_strategy
from app.utils import json_dumps


def _snapshots(args):
    return load_snapshots(args.data) if args.data else make_demo_snapshots()


def _parse_iso(value: str) -> datetime:
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if parsed.tzinfo is None:
        raise ValueError("CLI datetimes must include a timezone")
    return parsed


def _write_result(result, output: str | None) -> None:
    raw = result.model_dump(mode="json") if hasattr(result, "model_dump") else result
    payload = json_dumps(raw, sort_keys=True)
    if output:
        path = Path(output)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(payload + "\n", encoding="utf-8")
    print(payload)


def _backtest(args) -> None:
    if args.out_of_sample and args.stress_test:
        raise ValueError("Choose either --out-of-sample or --stress-test, not both")
    strategy = create_strategy(args.strategy)
    suite = BacktestSuite(
        strategy,
        slippage_bps=Decimal(args.slippage_bps),
        fee_per_leg=Decimal(args.fee_per_leg),
    )
    run_kwargs = {
        "initial_equity": Decimal(args.initial_equity),
        "risk_budget": Decimal(args.risk_budget),
        "base_quantity": Decimal(args.base_quantity),
    }
    snapshots = _snapshots(args)
    if args.out_of_sample:
        if not args.train_end:
            raise ValueError("--out-of-sample requires --train-end (ISO datetime)")
        train_end = _parse_iso(args.train_end)
        test_start = (
            _parse_iso(args.test_start)
            if args.test_start
            else None
        )
        result = suite.run_split(
            snapshots, train_end=train_end, test_start=test_start, **run_kwargs
        )
    elif args.stress_test:
        result = suite.run_and_stress(
            snapshots,
            scenario=args.stress_scenario,
            shock_pct=Decimal(args.stress_shock_pct),
            **run_kwargs,
        )
    else:
        result = suite.run(snapshots, **run_kwargs)
    _write_result(result, args.output)


def _shadow(args) -> None:
    strategy = create_strategy(args.strategy)
    result = ShadowRunner(strategy).run(
        _snapshots(args),
        initial_equity=Decimal(args.initial_equity),
        risk_budget=Decimal(args.risk_budget),
        base_quantity=Decimal(args.base_quantity),
    )
    _write_result(result, args.output)


def _demo(args) -> None:
    snapshots = make_demo_snapshots()
    summary = {}
    for name in STRATEGY_NAMES:
        strategy = create_strategy(name)
        result = BacktestEngine(strategy).run(
            snapshots, initial_equity=Decimal("1000000"), risk_budget=Decimal("20000")
        )
        summary[name] = {
            "trades": result.total_trades,
            "net_pnl": str(result.net_pnl),
            "max_drawdown_pct": str(result.max_drawdown_pct),
            "tail_loss": str(result.tail_loss),
        }
    print(json_dumps(summary, sort_keys=True))


def _serve(args) -> None:
    import uvicorn

    from app.api.main import create_app

    settings = get_settings()
    uvicorn.run(create_app(settings), host=settings.api_host, port=settings.api_port)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="python -m app", description="Optinshandel1 alpha")
    subparsers = parser.add_subparsers(dest="command", required=True)
    for name, helper in (("backtest", _backtest), ("shadow", _shadow)):
        sub = subparsers.add_parser(name, help=f"Run {name} research")
        sub.add_argument("--strategy", choices=STRATEGY_NAMES, default="playbook3535")
        sub.add_argument("--data", help="JSON snapshot file; default is the deterministic demo")
        sub.add_argument("--initial-equity", default="1000000")
        sub.add_argument("--risk-budget", default="20000")
        sub.add_argument("--base-quantity", default="1")
        sub.add_argument("--output", help="Optional JSON report path")
        if name == "backtest":
            sub.add_argument("--slippage-bps", default="0")
            sub.add_argument("--fee-per-leg", default="0")
            sub.add_argument("--out-of-sample", action="store_true")
            sub.add_argument("--train-end", help="ISO datetime; required with --out-of-sample")
            sub.add_argument("--test-start", help="Optional ISO datetime after train-end")
            sub.add_argument("--stress-test", action="store_true")
            sub.add_argument("--stress-scenario", choices=("crash", "spike"), default="crash")
            sub.add_argument("--stress-shock-pct", default="0.05")
        sub.set_defaults(func=helper)
    demo = subparsers.add_parser("demo", help="Run both strategies on deterministic demo data")
    demo.set_defaults(func=_demo)
    serve = subparsers.add_parser("serve", help="Start the FastAPI API and dashboard")
    serve.set_defaults(func=_serve)
    worker = subparsers.add_parser("worker", help="Run one shadow worker batch")
    worker.add_argument("--strategy", choices=STRATEGY_NAMES, default="playbook3535")
    worker.add_argument("--data")
    worker.add_argument("--initial-equity", default="1000000")
    worker.add_argument("--risk-budget", default="20000")
    worker.add_argument("--base-quantity", default="1")
    worker.add_argument("--output")
    worker.set_defaults(func=_shadow)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        args.func(args)
    except (OSError, ValueError) as exc:
        # Expected input/data problems (missing file, bad JSON, invalid split, ...)
        # are reported as a one-line error instead of a traceback.
        print(f"error: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
