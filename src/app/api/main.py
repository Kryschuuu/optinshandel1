"""FastAPI application and optional local dashboard.

Security model (alpha): the API binds to the loopback interface by default.
When ``OPTINSHANDEL_API_TOKEN`` is set, every endpoint except ``/health``,
``/health/ready``, ``/metrics`` and the dashboard shell requires the
``X-API-Token`` header (constant-time comparison).  All responses carry
hardening headers; ``/api/*`` is rate limited per client IP and request bodies
of state-changing endpoints are size-capped.  See docs/API.md.
"""
from __future__ import annotations

import json
import secrets
import time
from collections import defaultdict, deque
from decimal import Decimal, InvalidOperation
from pathlib import Path
from threading import Lock
from typing import Any

from fastapi import FastAPI, HTTPException
from fastapi.responses import HTMLResponse, JSONResponse, PlainTextResponse

from app import __version__
from app.audit_monitor import AuditLog, JsonlAuditLog
from app.config import Settings
from app.execution_engine import ExecutionEngine, create_broker_adapter
from app.journal import render_journal, trades_csv
from app.kill_switch_file import sync_kill_switch, write_kill_switch
from app.paper_bot import status_path
from app.research_agent import ResearchAgent
from app.risk_gate import KillSwitch, RiskGate
from app.schemas import (
    ExecutionRequest,
    KillSwitchCommand,
    RegimeClassificationRequest,
    RiskEvaluationRequest,
)
from app.utils import utc_now

#: Endpoints reachable without a token when one is configured: health probes
#: (monitoring) and the dashboard shell itself (it prompts for the token).
UNAUTHENTICATED_PATHS = ("/health", "/health/ready", "/metrics", "/")

#: Hard cap for the ``limit`` query parameter of ``/api/v1/audit/events``.
AUDIT_EVENTS_LIMIT_CAP = 1000


def _json(model) -> JSONResponse:
    return JSONResponse(model.model_dump(mode="json"))


def create_app(
    settings: Settings | None = None,
    *,
    audit_log: AuditLog | None = None,
) -> FastAPI:
    settings = settings or Settings()
    audit = audit_log or JsonlAuditLog(settings.audit_path)
    kill_switch = KillSwitch()
    sync_kill_switch(settings.kill_switch_path, kill_switch)
    risk_gate = RiskGate(settings.risk_config(), kill_switch=kill_switch)
    mirrored = {"file": False}

    def follow_kill_switch_file() -> None:
        """The live TUI and this API share one file; keep the in-memory switch in step."""
        present = Path(settings.kill_switch_path).exists()
        if mirrored["file"] and not present and kill_switch.active:
            kill_switch.reset(actor="kill_switch_file", confirmation="MANUAL_RESET")
        sync_kill_switch(settings.kill_switch_path, kill_switch)
        mirrored["file"] = present

    follow_kill_switch_file()
    # Explicit configuration only: 'mock'/'sandbox' keeps the in-memory broker;
    # 'alpaca' requires paper keys and hard paper-host guards.
    broker = create_broker_adapter(settings.broker_adapter, settings)
    engine = ExecutionEngine(settings, risk_gate=risk_gate, broker=broker, audit_log=audit)
    research = ResearchAgent()
    counters = {"risk_allow": 0, "risk_block": 0, "shadow_reports": 0, "paper_reports": 0}
    counter_lock = Lock()
    application = FastAPI(title="Optinshandel1 Alpha", version=__version__)

    # ----------------------------------------------------------------- hardening
    # Middleware runs in reverse registration order: token auth (registered
    # last) sees the request first, then the request guard, then the handler,
    # then the security headers are attached on the way out.
    @application.middleware("http")
    async def add_security_headers(request, call_next):
        response = await call_next(request)
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault("X-Frame-Options", "DENY")
        response.headers.setdefault("Referrer-Policy", "no-referrer")
        # The dashboard is one self-contained HTML file with inline CSS/JS
        # (documented); everything else is same-origin only.
        response.headers.setdefault(
            "Content-Security-Policy",
            "default-src 'self'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; "
            "img-src 'self' data:; connect-src 'self'",
        )
        return response

    rate_buckets: dict[str, deque[float]] = defaultdict(deque)
    rate_lock = Lock()

    @application.middleware("http")
    async def request_guard(request, call_next):
        """Cheap, dependency-free DoS guard: body cap + per-IP /api/* budget."""
        if request.method in {"POST", "PUT", "PATCH"}:
            content_length = request.headers.get("content-length")
            if content_length and content_length.isdigit() and int(content_length) > settings.api_max_body_bytes:
                return JSONResponse({"detail": "REQUEST_TOO_LARGE"}, status_code=413)
        if request.url.path.startswith("/api/"):
            client_ip = request.client.host if request.client else "unknown"
            now = time.monotonic()
            with rate_lock:
                bucket = rate_buckets[client_ip]
                while bucket and now - bucket[0] > 60.0:
                    bucket.popleft()
                if len(bucket) >= settings.api_rate_limit_per_minute:
                    return JSONResponse({"detail": "RATE_LIMITED"}, status_code=429)
                bucket.append(now)
        return await call_next(request)

    token_value = settings.api_token_value()
    if token_value:
        @application.middleware("http")
        async def require_api_token(request, call_next):
            """Shared-secret gate: X-API-Token header, constant-time compared."""
            if request.url.path in UNAUTHENTICATED_PATHS:
                return await call_next(request)
            supplied = request.headers.get("x-api-token", "")
            if not supplied or not secrets.compare_digest(supplied, token_value):
                return JSONResponse({"detail": "UNAUTHORIZED"}, status_code=401)
            return await call_next(request)
    application.state.settings = settings
    application.state.audit_log = audit
    application.state.risk_gate = risk_gate
    application.state.kill_switch = kill_switch
    application.state.execution_engine = engine
    application.state.broker = broker
    application.state.counters = counters

    verify_cache: dict[str, Any] = {"count": None, "ok": False}

    def audit_verified() -> bool:
        """Full audit-chain verification, cached until the event count changes.

        ``verify()`` walks every stored event (O(n)) and ``/health`` is polled
        frequently, so the result is recomputed only when an event was appended
        (or the sink has no cheap ``count()``).  A tamper that preserves the
        count is still caught by the next append (tip-hash mismatch), by the
        journal's audit status or by an explicit ``verify()``.
        """
        count = audit.count() if hasattr(audit, "count") else None
        if count is None:
            return audit.verify()
        if verify_cache["count"] != count:
            verify_cache["count"] = count
            verify_cache["ok"] = audit.verify()
        return verify_cache["ok"]

    @application.get("/health")
    def health() -> dict[str, Any]:
        return {
            "status": "ok",
            "version": __version__,
            "execution_mode": settings.execution_mode.value,
            "audit_verified": audit_verified(),
            "kill_switch_active": kill_switch.active,
            "timestamp": utc_now().isoformat(),
        }

    @application.get("/health/ready")
    def ready() -> JSONResponse:
        verified = audit_verified()
        ready = verified and not kill_switch.active
        return JSONResponse(
            {
                "status": "ready" if ready else "not_ready",
                "audit_verified": verified,
                "kill_switch_active": kill_switch.active,
            },
            status_code=200 if ready else 503,
        )

    @application.get("/metrics", response_class=PlainTextResponse)
    def metrics() -> str:
        with counter_lock:
            values = dict(counters)
        return "\n".join(
            [
                "# HELP optinshandel_info Alpha build information",
                "# TYPE optinshandel_info gauge",
                f'optinshandel_info{{version="{__version__}",mode="{settings.execution_mode.value}"}} 1',
                "# TYPE optinshandel_risk_decisions_total counter",
                f"optinshandel_risk_decisions_total{{decision=\"ALLOW\"}} {values['risk_allow']}",
                f"optinshandel_risk_decisions_total{{decision=\"BLOCK\"}} {values['risk_block']}",
                "# TYPE optinshandel_shadow_reports_total counter",
                f"optinshandel_shadow_reports_total {values['shadow_reports']}",
                "# TYPE optinshandel_paper_reports_total counter",
                f"optinshandel_paper_reports_total {values['paper_reports']}",
                "# TYPE optinshandel_kill_switch gauge",
                f"optinshandel_kill_switch {1 if kill_switch.active else 0}",
                "",
            ]
        )

    @application.post("/api/v1/regime/classify")
    def classify(request: RegimeClassificationRequest) -> JSONResponse:
        return _json(research.classify_regime(request))

    @application.post("/api/v1/risk/evaluate")
    def evaluate(request: RiskEvaluationRequest) -> JSONResponse:
        decision = risk_gate.evaluate(request.intent, request.context)
        with counter_lock:
            counters["risk_allow" if decision.allowed else "risk_block"] += 1
        return _json(decision)

    @application.post("/api/v1/execution/shadow")
    def shadow(request: ExecutionRequest) -> JSONResponse:
        from app.schemas import ExecutionMode

        report = engine.execute(request.intent, request.context, mode=ExecutionMode.SHADOW_PAPER)
        with counter_lock:
            counters["shadow_reports"] += 1
        return _json(report)

    @application.post("/api/v1/execution/paper")
    def paper(request: ExecutionRequest) -> JSONResponse:
        from app.schemas import ExecutionMode

        # Fail-closed by design: the engine rejects PAPER unless the server
        # itself is configured with EXECUTION_MODE=PAPER (sandbox broker only).
        report = engine.execute(request.intent, request.context, mode=ExecutionMode.PAPER)
        with counter_lock:
            counters["paper_reports"] += 1
        return _json(report)

    @application.get("/api/v1/kill-switch")
    def kill_switch_status() -> JSONResponse:
        follow_kill_switch_file()
        return JSONResponse(kill_switch.snapshot())

    @application.post("/api/v1/kill-switch/activate")
    def activate_kill_switch(command: KillSwitchCommand) -> JSONResponse:
        snapshot = kill_switch.activate(command.reason, actor=command.actor)
        write_kill_switch(settings.kill_switch_path, snapshot)
        mirrored["file"] = True
        audit.append(
            "kill_switch.activated",
            {"reason": command.reason, "actor": command.actor},
            actor=command.actor,
        )
        return JSONResponse(snapshot)

    @application.post("/api/v1/kill-switch/reset")
    def reset_kill_switch(command: KillSwitchCommand) -> JSONResponse:
        try:
            snapshot = kill_switch.reset(actor=command.actor, confirmation=command.confirmation or "")
        except PermissionError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        write_kill_switch(settings.kill_switch_path, snapshot)
        audit.append(
            "kill_switch.reset",
            {"actor": command.actor, "confirmation": command.confirmation},
            actor=command.actor,
        )
        return JSONResponse(snapshot)

    @application.get("/api/v1/audit/events")
    def audit_events(limit: int = 200) -> JSONResponse:
        """Newest audit events, oldest first; ``limit`` is hard-capped.

        Without a cap a long-running audit log would be dumped on every poll
        (memory, latency, unauthenticated data exposure behind a gateway).
        """
        capped = max(1, min(limit, AUDIT_EVENTS_LIMIT_CAP))
        return JSONResponse(
            [event.model_dump(mode="json") for event in audit.list_events(limit=capped)]
        )

    @application.get("/journal", response_class=HTMLResponse)
    def journal(refresh: int | None = None) -> str:
        """Trading journal, rendered live from the saved session (read-only)."""
        seconds = max(refresh, 5) if refresh else None
        return render_journal(settings, refresh_seconds=seconds)

    @application.get("/journal.csv")
    def journal_csv() -> PlainTextResponse:
        try:
            data = json.loads(Path(settings.paper_state_path).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            data = {}
        return PlainTextResponse(
            trades_csv(data),
            media_type="text/csv; charset=utf-8",
            headers={"Content-Disposition": 'attachment; filename="handelsbuch.csv"'},
        )

    @application.get("/api/v1/radar")
    def radar_report() -> JSONResponse:
        """Last report written by ``python -m app radar`` (read-only)."""
        try:
            report = json.loads(Path(settings.radar_path).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return JSONResponse({"status": "no_report"})
        return JSONResponse({"status": "ok", **report})

    @application.get("/api/v1/paper/session")
    def paper_session_status() -> JSONResponse:
        """Read-only view of the persisted paper session state (never mutates it)."""
        state_path = Path(settings.paper_state_path)
        bot = None
        try:
            bot = json.loads(status_path(state_path).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            pass
        if not state_path.is_file():
            return JSONResponse(
                {
                    "status": "no_session",
                    "configured_initial_equity": str(settings.paper_initial_equity),
                    "bot": bot,
                    "state_path": str(state_path),
                    "message": "Keine Paper-Session-State-Datei vorhanden.",
                }
            )
        try:
            raw = json.loads(state_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            return JSONResponse(
                {
                    "status": "error",
                    "state_path": str(state_path),
                    "error": f"STATE_UNREADABLE:{type(exc).__name__}",
                }
            )
        if not isinstance(raw, dict) or raw.get("version") != 1:
            return JSONResponse(
                {
                    "status": "error",
                    "state_path": str(state_path),
                    "error": "UNSUPPORTED_STATE_VERSION",
                }
            )
        open_position = raw.get("open_position")
        marks = raw.get("last_marks") or {}
        position_view = None
        if isinstance(open_position, dict):
            intent = open_position.get("intent") or {}
            position_view = {
                "intent_id": intent.get("intent_id"),
                "strategy": intent.get("strategy"),
                "legs": [
                    {
                        "symbol": leg.get("option_symbol"),
                        "action": leg.get("action"),
                        "quantity": leg.get("quantity"),
                        "limit_price": leg.get("limit_price"),
                        "mark": marks.get(leg.get("option_symbol")),
                    }
                    for leg in intent.get("legs", [])
                ],
                "entry_time": open_position.get("entry_time"),
                "entry_cash_flow": open_position.get("entry_cash_flow"),
                "unrealized_pnl": raw.get("last_unrealized", "0"),
                "marks_complete": raw.get("last_marks_complete", True),
                "fees_to_exit": raw.get("last_fees_to_exit", "0"),
                "slippage_to_exit": raw.get("last_slippage_to_exit", "0"),
                "exit_broker_order_id": open_position.get("exit_broker_order_id"),
            }

        def safe_decimal(value: Any) -> Decimal:
            try:
                parsed = Decimal(str(value))
                return parsed if parsed.is_finite() else Decimal("0")
            except (InvalidOperation, TypeError, ValueError):
                return Decimal("0")

        try:
            fee_per_leg = Decimal(str(raw.get("fee_per_leg", "0")))
            slippage_bps = Decimal(str(raw.get("slippage_bps", "0")))
            equity = (
                Decimal(str(raw.get("initial_equity", "0")))
                + Decimal(str(raw.get("realized_pnl", "0")))
                + Decimal(str(raw.get("last_unrealized", "0")))
            )
        except InvalidOperation:
            # A state file with non-numeric decimals must degrade gracefully,
            # not raise a 500 from the dashboard endpoint.
            fee_per_leg = Decimal("0")
            slippage_bps = Decimal("0")
            equity = Decimal("0")
        closed_trades = raw.get("closed_trades") or []
        closed_trades = closed_trades if isinstance(closed_trades, list) else []
        equity_curve = raw.get("equity_curve") or []
        equity_curve = equity_curve if isinstance(equity_curve, list) else []
        curve_drawdowns = [
            safe_decimal(point.get("drawdown_pct"))
            for point in equity_curve
            if isinstance(point, dict)
        ]
        max_drawdown = safe_decimal(
            raw.get("max_drawdown_pct", max(curve_drawdowns, default=Decimal("0")))
        )
        return JSONResponse(
            {
                "status": "ok",
                "state_path": str(state_path),
                "configured_initial_equity": str(settings.paper_initial_equity),
                "bot": bot,
                "strategy": raw.get("strategy"),
                "account_id": raw.get("account_id"),
                "broker_kind": raw.get("broker_kind", "sandbox_in_memory"),
                "snapshots_processed": len(raw.get("processed", [])),
                "initial_equity": str(raw.get("initial_equity", "0")),
                "risk_budget": str(safe_decimal(raw.get("risk_budget", "0"))),
                "realized_pnl": str(raw.get("realized_pnl", "0")),
                "unrealized_pnl": str(raw.get("last_unrealized", "0")),
                "equity": str(equity),
                "cash": str(raw.get("cash", "0")),
                "peak_equity": str(safe_decimal(raw.get("peak_equity", equity))),
                "max_drawdown_pct": str(max_drawdown),
                "total_fees": str(safe_decimal(raw.get("total_fees", "0"))),
                "total_slippage": str(safe_decimal(raw.get("total_slippage", "0"))),
                "margin_used": str(
                    (open_position or {}).get("intent", {}).get("max_loss", "0")
                    if isinstance(open_position, dict)
                    else "0"
                ),
                "margin_basis": "ALPHA_MAX_LOSS_APPROXIMATION",
                "fee_per_leg": str(fee_per_leg),
                "slippage_bps": str(slippage_bps),
                "fees_modeled": fee_per_leg > 0,
                "slippage_modeled": slippage_bps > 0,
                "trade_count": len(closed_trades),
                "open_position": position_view,
                "events": list(raw.get("events", []))[-25:],
                "trades": closed_trades[-10:],
                "equity_curve": equity_curve,
            }
        )

    @application.get("/", response_class=HTMLResponse)
    def dashboard() -> str:
        return (Path(__file__).parent / "dashboard.html").read_text(encoding="utf-8")

    return application


app = create_app()
