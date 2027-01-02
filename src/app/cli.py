"""Command line entry points for backtest, shadow, worker and API serving."""

from __future__ import annotations

import argparse
import json
import sys
import webbrowser
from collections import Counter
from collections.abc import Sequence
from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path

from app.audit_monitor.sqlite import SQLiteAuditLog
from app.backtest.demo import make_demo_snapshots
from app.backtest.engine import BacktestEngine
from app.backtest.loader import load_snapshots
from app.backtest.shadow import ShadowRunner
from app.backtest.suite import BacktestSuite
from app.config import get_settings
from app.data_layer import (
    AdapterNotConfigured,
    MassiveDataError,
    SourceUnavailableError,
    SugraMarketDataAdapter,
    YahooFinanceAdapter,
    create_market_data_adapter,
)
from app.data_layer.yahoo import yahoo_daily_closes
from app.execution_engine import (
    AlpacaOrderError,
    BrokerNotConfigured,
    BrokerPaperGuardError,
    BrokerTimeout,
    create_broker_adapter,
)
from app.journal import add_note, trades_csv, write_journal
from app.market_watch import BarSource
from app.paper_bot import PaperBot, build_strategy, status_path
from app.paper_session import PaperSession
from app.radar import Radar
from app.strategies.factory import STRATEGY_NAMES, create_strategy
from app.utils import json_dumps
from app.vendor_transport import HttpError, HttpRetryableError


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
        slippage_bps=_decimal_arg(args.slippage_bps, "--slippage-bps", minimum=Decimal("0")),
        fee_per_leg=_decimal_arg(args.fee_per_leg, "--fee-per-leg", minimum=Decimal("0")),
    )
    run_kwargs = _run_args(args)
    snapshots = _snapshots(args)
    if args.out_of_sample:
        if not args.train_end:
            raise ValueError("--out-of-sample requires --train-end (ISO datetime)")
        train_end = _parse_iso(args.train_end)
        test_start = _parse_iso(args.test_start) if args.test_start else None
        result = suite.run_split(
            snapshots, train_end=train_end, test_start=test_start, **run_kwargs
        )
    elif args.stress_test:
        result = suite.run_and_stress(
            snapshots,
            scenario=args.stress_scenario,
            shock_pct=_decimal_arg(
                args.stress_shock_pct, "--stress-shock-pct", minimum=Decimal("0")
            ),
            **run_kwargs,
        )
    else:
        result = suite.run(snapshots, **run_kwargs)
    _write_result(result, args.output)


def _shadow(args) -> None:
    strategy = create_strategy(args.strategy)
    result = ShadowRunner(strategy).run(_snapshots(args), **_run_args(args))
    _write_result(result, args.output)


def _decimal_arg(value: str, name: str, *, minimum: Decimal | None = None) -> Decimal:
    try:
        number = Decimal(value)
    except InvalidOperation as exc:
        raise ValueError(f"Invalid {name}: {value!r} is not a decimal number") from exc
    if not number.is_finite() or (minimum is not None and number < minimum):
        raise ValueError(f"Invalid {name}: must be a finite number >= {minimum}")
    return number


def _float_arg(value: str, name: str, *, minimum: float) -> float:
    try:
        number = float(value)
    except ValueError as exc:
        raise ValueError(f"Invalid {name}: {value!r} is not a number") from exc
    if number != number or number in (float("inf"), float("-inf")) or number < minimum:
        raise ValueError(f"Invalid {name}: must be a finite number >= {minimum}")
    return number


def _run_args(args) -> dict:
    """Validated initial_equity/risk_budget/base_quantity shared by backtest, shadow, paper and TUI."""
    return {
        "initial_equity": _decimal_arg(
            args.initial_equity, "--initial-equity", minimum=Decimal("0.01")
        ),
        "risk_budget": _decimal_arg(args.risk_budget, "--risk-budget", minimum=Decimal("0.01")),
        "base_quantity": _decimal_arg(
            args.base_quantity, "--base-quantity", minimum=Decimal("0.01")
        ),
    }


def _apply_paper_defaults(args) -> None:
    """Fill unset capital/strategy flags from OPTINSHANDEL_PAPER_* settings."""
    settings = get_settings()
    if args.initial_equity is None:
        args.initial_equity = str(settings.paper_initial_equity)
    if args.risk_budget is None:
        equity = _decimal_arg(args.initial_equity, "--initial-equity", minimum=Decimal("0.01"))
        args.risk_budget = str(settings.paper_risk_budget_value(equity))
    if args.strategy is None:
        args.strategy = settings.paper_strategy


def _print_rotation(adapter) -> None:
    """One stderr line: which source served the snapshot and why earlier ones were skipped."""
    diagnostics = getattr(adapter, "last_diagnostics", None) or {}
    if "attempts" not in diagnostics:
        return
    parts = []
    for attempt in diagnostics["attempts"]:
        if attempt["outcome"] == "failed":
            parts.append(f"{attempt['provider']} failed ({attempt['reason']})")
        elif attempt["outcome"] == "cooldown":
            parts.append(f"{attempt['provider']} skipped (cooldown)")
        elif attempt["outcome"] == "no_data":
            parts.append(f"{attempt['provider']} returned no data")
    served = diagnostics.get("served_by") or "none"
    detail = f" [{'; '.join(parts)}]" if parts else ""
    print(f"data source: {served}{detail}", file=sys.stderr)


def _open_bot(args, settings, adapter, audit, *, persist: bool = True) -> PaperBot:
    """Paper account and bot on it, shared by ``bot`` and ``radar``."""
    broker = create_broker_adapter(args.broker, settings)
    if args.broker != "sandbox":
        broker.check_account()  # type: ignore[attr-defined]
    session = PaperSession(
        build_strategy(args.strategy, settings),
        **_run_args(args),
        settings=settings,
        broker=broker,
        audit_log=audit,
    )
    bot = PaperBot(
        session,
        adapter,
        settings,
        symbol=(args.symbol or settings.paper_symbol).strip().upper(),
        history=yahoo_daily_closes,
        state_path=args.state,
    )
    state = Path(args.state)
    if persist and not args.fresh and state.is_file():
        if not status_path(state).is_file():
            raise ValueError(
                f"{state} stammt nicht vom Bot (z. B. aus `make paper`). Neu beginnen mit "
                "--fresh (`make bot-fresh`)."
            )
        _resume(session, args.state)
    elif persist:
        # Write the empty account at once: the dashboard shows the configured capital
        # even while the market is closed and no cycle has produced a decision yet.
        session.save_state(state)
        bot.mark_started()
    return bot


def _paper_settings(args):
    _apply_paper_defaults(args)
    settings = get_settings().model_copy(update={"broker_adapter": args.broker})
    if args.interval:
        settings = settings.model_copy(update={"paper_interval_seconds": max(args.interval, 60)})
    return settings


def _bot(args) -> None:
    """Run the paper bot until Ctrl-C (or one cycle with --once)."""
    settings = _paper_settings(args)
    adapter = create_market_data_adapter("auto", settings=settings)
    audit = SQLiteAuditLog(args.audit)
    try:
        bot = _open_bot(args, settings, adapter, audit)
        print(
            f"Paper-Bot: {bot.session.active_symbol or bot.symbol} | {args.strategy} | Broker "
            f"{args.broker} | Startkapital {bot.session.initial_equity} | max. Verlust je Trade "
            f"{bot.session.risk_budget} | alle {settings.paper_interval_seconds} s | Ende mit Strg+C"
        )
        try:
            bot.run(once=args.once)
        except KeyboardInterrupt:
            print("Bot beendet; Stand ist gespeichert.")
    finally:
        audit.close()


def _radar(args) -> None:
    """Watch many markets, scan ETF put spreads and paper-trade the best one."""
    settings = _paper_settings(args)
    massive = None
    if settings.massive_api_key_value():
        massive = create_market_data_adapter("massive", settings=settings).daily_bars
    audit = SQLiteAuditLog(args.audit)
    try:
        bot = None
        if settings.paper_tail_risk_score is not None:
            bot = _open_bot(
                args, settings, YahooFinanceAdapter(), audit, persist=not args.watch_only
            )
        radar = Radar(settings, BarSource(massive=massive), bot, trade=not args.watch_only)
        try:
            radar.run(once=args.once)
        except KeyboardInterrupt:
            print("Radar beendet; Stand ist gespeichert.")
    finally:
        audit.close()


def _journal(args) -> None:
    """Write the trading journal (HTML, optionally CSV) from the saved session."""
    settings = get_settings()
    state = Path(args.state or settings.paper_state_path)
    if args.note:
        add_note(state, args.note)
        print("Notiz gespeichert.")
    path = write_journal(settings, state_path=state, output=args.output, audit_path=args.audit)
    print(f"Journal geschrieben: {path.resolve()}")
    if args.csv:
        data = json.loads(state.read_text(encoding="utf-8")) if state.is_file() else {}
        target = path.with_suffix(".csv")
        target.write_text(trades_csv(data), encoding="utf-8-sig")
        print(f"Handelsbuch als CSV: {target.resolve()}")
    if args.open:
        webbrowser.open(path.resolve().as_uri())


def _resume(session: PaperSession, path: str) -> None:
    try:
        session.load_state_file(path)
    except ValueError as exc:
        raise ValueError(
            f"{exc} Neu beginnen mit --fresh (die alte Session in {path} wird überschrieben)."
        ) from exc


def _paper(args) -> None:
    _apply_paper_defaults(args)
    settings = get_settings().model_copy(update={"broker_adapter": args.broker})
    if args.feed == "polygon":  # legacy name of the Massive feed (Polygon.io was renamed)
        args.feed = "massive"
    if args.broker != "sandbox" and args.feed == "mock" and not args.data:
        # Refuse before any broker contact: the built-in demo has synthetic symbols.
        raise ValueError(
            "--broker alpaca needs real OCC option symbols: pass --data <snapshot file> "
            "or --feed massive. The built-in demo uses synthetic symbols that the broker "
            "would reject."
        )
    if args.feed in ("massive", "auto"):
        as_of = _parse_iso(args.as_of) if args.as_of else datetime.now(UTC)
        adapter = create_market_data_adapter(args.feed, settings=settings)
        try:
            snapshot = adapter.get_snapshot(args.symbol.strip().upper(), as_of)
        finally:
            _print_rotation(adapter)
        if snapshot is None:
            raise ValueError(
                f"{args.feed} returned no point-in-time snapshot for {args.symbol.upper()} "
                f"at {as_of.isoformat()}"
            )
        snapshots = [snapshot]
    else:
        snapshots = _snapshots(args)
    if args.state and status_path(args.state).is_file():
        if not args.fresh:
            raise ValueError(
                f"{args.state} gehört dem Paper-Bot (`bot`). Für den Replay eine andere Datei mit "
                "--state wählen oder die Bot-Session mit --fresh überschreiben."
            )
        status_path(args.state).unlink()
    broker = create_broker_adapter(args.broker, settings)
    if args.broker != "sandbox":
        # Preflight (read-only GET /v2/account): auth, blocks and options permission.
        summary = broker.check_account()  # type: ignore[attr-defined]
        print(
            "alpaca paper preflight ok: options_trading_level="
            f"{summary['options_trading_level']} options_approved_level="
            f"{summary['options_approved_level']}",
            file=sys.stderr,
        )
    audit = SQLiteAuditLog(args.audit)
    try:
        session = PaperSession(
            build_strategy(args.strategy, settings),
            **_run_args(args),
            fee_per_leg=_decimal_arg(args.fee_per_leg, "--fee-per-leg", minimum=Decimal("0")),
            slippage_bps=_decimal_arg(args.slippage_bps, "--slippage-bps", minimum=Decimal("0")),
            settings=settings,
            broker=broker,
            audit_log=audit,
        )
        if args.state and not args.fresh and Path(args.state).is_file():
            # Resume: snapshots already processed are skipped by the session.
            _resume(session, args.state)
        report = session.run(snapshots)
        if args.state:
            session.save_state(args.state)
    finally:
        audit.close()
    _print_decision_summary(report)
    _write_result(report, args.output)


REGIME_GAP_REASON = "MISSING_OR_INCOMPLETE_REGIME"


def _print_decision_summary(report) -> None:
    """One stderr line per action/reason so a run without orders explains itself."""
    counts = Counter(
        f"{getattr(event, 'action', '?')}/{getattr(event, 'strategy_reason', None) or '-'}"
        for event in getattr(report, "events", []) or []
    )
    if not counts:
        return
    summary = ", ".join(f"{key}={count}" for key, count in sorted(counts.items()))
    print(f"paper decisions: {summary}", file=sys.stderr)
    if any(key.endswith(f"/{REGIME_GAP_REASON}") for key in counts):
        print(
            "note: the strategy placed no orders because the regime is incomplete "
            "(iv_20d_hv_ratio and tail_risk_score are not supplied by the market-data "
            "feed). This is the fail-closed design, not an error. See docs/ANLEITUNG.md.",
            file=sys.stderr,
        )


def _print_market_access(adapter) -> None:
    access = getattr(adapter, "market_access", None)
    if access is None:
        return
    results = access()
    opened = [market for market, state in results if state == "open"]
    closed = [market for market, state in results if state == "plan"]
    failed = [f"{market} ({state})" for market, state in results if state not in ("open", "plan")]
    print(f"  Offene Märkte im Plan: {', '.join(opened) or 'keine'}")
    if closed:
        print(f"  Nicht im Plan: {', '.join(closed)}")
    if failed:
        print(f"  Nicht prüfbar: {', '.join(failed)}")


def _doctor(args) -> None:
    """Explain, per source and endpoint, why a live run would or would not get data.

    Read-only: GET requests only, no orders. Keys are never printed. Sources are probed in
    the rotation order (OPTINSHANDEL_DATA_PROVIDER_ORDER); a source without its key is
    shown as skipped, not as an error.
    """
    settings = get_settings()
    symbol = args.symbol.strip().upper()
    order = [n.strip().lower() for n in settings.data_provider_order.split(",") if n.strip()]
    failures = 0
    usable: list[str] = []
    unusable: list[str] = []
    print(f"Marktdaten-Rotation: {' -> '.join(order)}")
    for name in order:
        if name == "massive":
            title = "Massive (früher Polygon.io)"
            key_ok = bool(settings.massive_api_key_value())
            missing = (
                "kein Key: MASSIVE_API_KEY in .env setzen (POLYGON_API_KEY wird auch gelesen)."
            )
            host = settings.massive_base_url
        elif name == "sugra":
            title = "Sugra"
            key_ok = bool(settings.sugra_api_key_value())
            missing = "kein Key: SUGRA_API_KEY in .env setzen (kostenloser Key: app.sugra.ai)."
            host = settings.sugra_base_url
        elif name == "yahoo":
            title = "Yahoo Finance (ohne Key, verzögert)"
            key_ok, missing, host = True, "", "yfinance"
        else:
            print(f"{name}:\n  [FEHLER] unbekannte Quelle in OPTINSHANDEL_DATA_PROVIDER_ORDER")
            failures += 1
            continue
        print(f"{title}:")
        if not key_ok:
            print(f"  [übersprungen] {missing}")
            continue
        try:
            if name == "massive":
                adapter = create_market_data_adapter("massive", settings=settings)
            elif name == "sugra":
                adapter = SugraMarketDataAdapter(
                    settings.sugra_api_key_value() or "",
                    base_url=settings.sugra_base_url,
                    timeout=settings.vendor_timeout_seconds,
                )
            else:
                adapter = YahooFinanceAdapter()
        except (SourceUnavailableError, ValueError) as exc:
            print(f"  [FEHLER] {exc}")
            unusable.append(name)
            continue
        print(f"  Host {host}")
        if name == "massive":
            _print_market_access(adapter)
        probes = adapter.probe(symbol)  # type: ignore[attr-defined]
        plan_limited = False
        for probe in probes:
            if not probe.ok and name == "massive" and "403" in probe.detail:
                plan_limited = True
                print(f"  [Plan] {probe.name}: nicht im Plan (HTTP 403)")
            else:
                print(f"  [{'OK' if probe.ok else 'FEHLER'}] {probe.name}: {probe.detail}")
        if plan_limited:
            print(
                f"  [Hinweis] {symbol}-Optionen brauchen die Märkte Stocks, Options und Indices "
                "mit passendem Plan. Die Rotation nutzt die nächste Quelle; um Anfragen zu "
                "sparen: OPTINSHANDEL_DATA_PROVIDER_ORDER=sugra,yahoo"
            )
        if probes and all(probe.ok for probe in probes):
            usable.append(name)
        else:
            unusable.append(name)
    if usable:
        print(f"Rotation: erste vollständig nutzbare Quelle für {symbol}: {usable[0]}")
    else:
        print(f"Rotation: keine Quelle ist für {symbol} vollständig nutzbar")
        failures += 1
    print("Alpaca Paper (Broker):")
    if not (settings.alpaca_paper_api_key_value() and settings.alpaca_paper_api_secret_value()):
        print("  [übersprungen] keine Alpaca-Paper-Keys gesetzt (ALPACA_PAPER_API_KEY/_SECRET)")
    else:
        try:
            broker = create_broker_adapter("alpaca", settings)
            summary = broker.check_account()  # type: ignore[attr-defined]
            print(
                "  [OK] Konto akzeptiert Paper-Orders, options_trading_level="
                f"{summary['options_trading_level']}"
            )
        except (
            AlpacaOrderError,
            BrokerNotConfigured,
            BrokerPaperGuardError,
            HttpError,
            HttpRetryableError,
            BrokerTimeout,
        ) as exc:
            print(f"  [FEHLER] {exc}")
            failures += 1
    if failures:
        print(f"Ergebnis: {failures} Problem(e) gefunden")
    elif unusable:
        print(f"Ergebnis: lauffähig, aber nicht nutzbar: {', '.join(unusable)} (Gründe oben)")
    else:
        print("Ergebnis: alles OK")
    if failures:
        raise SystemExit(1)


def _tui(args) -> None:
    if args.live:
        try:
            from app.tui_live import LiveMonitorApp
        except ImportError as exc:
            print("error: TUI requires 'textual': pip install -e '.[tui]'", file=sys.stderr)
            raise SystemExit(1) from exc
        LiveMonitorApp(get_settings()).run()
        return
    _apply_paper_defaults(args)
    run_kwargs = _run_args(args)
    interval = _float_arg(args.interval, "--interval", minimum=0.001)
    snapshots = _snapshots(args)
    try:
        from app.tui import run_paper_tui
    except ImportError as exc:
        print(
            "error: TUI requires the 'textual' package. Install with: pip install -e '.[tui]'",
            file=sys.stderr,
        )
        raise SystemExit(1) from exc
    run_paper_tui(
        build_strategy(args.strategy, get_settings()),
        snapshots,
        **run_kwargs,
        autoplay_interval=interval,
    )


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
    host = settings.api_host
    loopback = (
        host in {"127.0.0.1", "localhost", "::1"}
        or host.startswith("127.")
        or host.startswith("::ffff:127.")
    )
    if not loopback and not settings.api_token_value():
        # Fail closed: an externally reachable API without a token exposes the
        # kill switch, paper execution and account data to the whole network.
        raise SystemExit(
            f"Fehler: OPTINSHANDEL_API_HOST={host} ist nicht lokal, aber "
            "OPTINSHANDEL_API_TOKEN ist nicht gesetzt. Setze ein Token (Header "
            "X-API-Token) oder starte nur lokal (OPTINSHANDEL_API_HOST=127.0.0.1)."
        )
    uvicorn.run(create_app(settings), host=host, port=settings.api_port)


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
    doctor = subparsers.add_parser(
        "doctor",
        help="Read-only preflight: key presence, Massive endpoint access, Alpaca paper account",
    )
    doctor.add_argument("--symbol", default="SPY", help="Underlying used for the endpoint probes")
    doctor.set_defaults(func=_doctor)
    paper = subparsers.add_parser(
        "paper", help="Run a resumable paper session (sandbox default, SQLite audit)"
    )
    paper.add_argument(
        "--strategy", choices=STRATEGY_NAMES, help="Default: OPTINSHANDEL_PAPER_STRATEGY"
    )
    paper.add_argument("--data", help="JSON snapshot file; default is the deterministic demo")
    paper.add_argument("--initial-equity", help="Default: OPTINSHANDEL_PAPER_INITIAL_EQUITY")
    paper.add_argument("--risk-budget", help="Default: OPTINSHANDEL_PAPER_RISK_BUDGET")
    paper.add_argument("--base-quantity", default="1")
    paper.add_argument(
        "--broker",
        choices=("sandbox", "alpaca"),
        default="sandbox",
        help="Paper broker adapter (default sandbox; 'alpaca' requires paper keys)",
    )
    paper.add_argument("--fee-per-leg", default="0", help="Per-leg fee on entry and exit")
    paper.add_argument("--slippage-bps", default="0", help="Adverse slippage in basis points")
    paper.add_argument(
        "--feed",
        choices=("mock", "massive", "polygon", "auto"),
        default="mock",
        help=(
            "Opt-in real market data feed. 'massive' requires MASSIVE_API_KEY; 'auto' rotates "
            "massive -> sugra -> yahoo (OPTINSHANDEL_DATA_PROVIDER_ORDER); 'polygon' = legacy name"
        ),
    )
    paper.add_argument("--symbol", default="AAPL", help="Underlying symbol for --feed massive/auto")
    paper.add_argument(
        "--as-of", help="Point-in-time ISO datetime for --feed massive/auto (default now)"
    )
    paper.add_argument(
        "--state",
        default=get_settings().paper_state_path,
        help="Session state file; an existing file resumes the session ('' disables)",
    )
    paper.add_argument(
        "--fresh", action="store_true", help="Ignore an existing state file and start over"
    )
    paper.add_argument("--audit", default="var/audit/paper.sqlite3", help="SQLite audit-log path")
    paper.add_argument("--output", help="Optional JSON report path")
    paper.set_defaults(func=_paper)
    bot = subparsers.add_parser("bot", help="Run the paper trading bot continuously")
    bot.add_argument("--symbol", help="Default: OPTINSHANDEL_PAPER_SYMBOL")
    bot.add_argument("--strategy", choices=STRATEGY_NAMES)
    bot.add_argument("--broker", choices=("sandbox", "alpaca"), default="sandbox")
    bot.add_argument("--initial-equity")
    bot.add_argument("--risk-budget")
    bot.add_argument("--base-quantity", default="1")
    bot.add_argument("--interval", type=int, help="Seconds between cycles (min 60)")
    bot.add_argument("--once", action="store_true", help="One cycle, then exit")
    bot.add_argument("--fresh", action="store_true", help="Start over, ignore saved state")
    bot.add_argument("--state", default=get_settings().paper_state_path)
    bot.add_argument("--audit", default="var/audit/paper.sqlite3")
    bot.set_defaults(func=_bot)
    radar = subparsers.add_parser("radar", help="Watch many markets and paper-trade the best")
    radar.add_argument("--symbol", help="Default: OPTINSHANDEL_PAPER_SYMBOL")
    radar.add_argument("--strategy", choices=STRATEGY_NAMES)
    radar.add_argument("--broker", choices=("sandbox", "alpaca"), default="sandbox")
    radar.add_argument("--initial-equity")
    radar.add_argument("--risk-budget")
    radar.add_argument("--base-quantity", default="1")
    radar.add_argument("--interval", type=int, help="Seconds between cycles (min 60)")
    radar.add_argument("--once", action="store_true", help="One cycle, then exit")
    radar.add_argument("--fresh", action="store_true", help="Start over, ignore saved state")
    radar.add_argument("--state", default=get_settings().paper_state_path)
    radar.add_argument("--audit", default="var/audit/paper.sqlite3")
    radar.add_argument("--watch-only", action="store_true", help="Observe, never trade")
    radar.set_defaults(func=_radar)
    journal = subparsers.add_parser("journal", help="Write the trading journal report")
    journal.add_argument("--output", help="Default: OPTINSHANDEL_JOURNAL_PATH")
    journal.add_argument("--state", help="Default: OPTINSHANDEL_PAPER_STATE_PATH")
    journal.add_argument("--audit", default="var/audit/paper.sqlite3")
    journal.add_argument("--note", help="Add a personal note before writing the report")
    journal.add_argument("--csv", action="store_true", help="Also write the trades as CSV")
    journal.add_argument("--open", action="store_true", help="Open the report in the browser")
    journal.set_defaults(func=_journal)
    tui = subparsers.add_parser(
        "tui", help="Interactive terminal UI for a paper session (requires textual)"
    )
    tui.add_argument("--strategy", choices=STRATEGY_NAMES)
    tui.add_argument("--data", help="JSON snapshot file; default is the deterministic demo")
    tui.add_argument("--initial-equity")
    tui.add_argument("--risk-budget")
    tui.add_argument("--base-quantity", default="1")
    tui.add_argument("--interval", default="0.8", help="Autoplay seconds per snapshot")
    tui.add_argument(
        "--live", action="store_true", help="Monitor the running bot/radar instead of replaying"
    )
    tui.set_defaults(func=_tui)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        args.func(args)
    except (
        OSError,
        ValueError,
        InvalidOperation,
        AdapterNotConfigured,
        BrokerNotConfigured,
        BrokerPaperGuardError,
        AlpacaOrderError,
        BrokerTimeout,
        MassiveDataError,
        SourceUnavailableError,
        HttpError,
        HttpRetryableError,
    ) as exc:
        # Expected input/config/vendor problems (missing file, bad JSON, missing
        # keys, live endpoint refused, vendor outage, ...) are reported as a
        # one-line error instead of a traceback.
        print(f"error: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
