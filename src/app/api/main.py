"""FastAPI application and optional local dashboard."""
from __future__ import annotations

from pathlib import Path
from threading import Lock
from typing import Any

from fastapi import FastAPI, HTTPException
from fastapi.responses import HTMLResponse, JSONResponse, PlainTextResponse

from app import __version__
from app.audit_monitor import AuditLog, JsonlAuditLog
from app.config import Settings
from app.execution_engine import ExecutionEngine, SandboxBrokerAdapter
from app.research_agent import ResearchAgent
from app.risk_gate import KillSwitch, RiskGate
from app.schemas import (
    ExecutionRequest,
    KillSwitchCommand,
    RegimeClassificationRequest,
    RiskEvaluationRequest,
)
from app.utils import utc_now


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
    risk_gate = RiskGate(settings.risk_config(), kill_switch=kill_switch)
    engine = ExecutionEngine(settings, risk_gate=risk_gate, broker=SandboxBrokerAdapter(), audit_log=audit)
    research = ResearchAgent()
    counters = {"risk_allow": 0, "risk_block": 0, "shadow_reports": 0, "paper_reports": 0}
    counter_lock = Lock()
    application = FastAPI(title="Optinshandel1 Alpha", version=__version__)
    application.state.settings = settings
    application.state.audit_log = audit
    application.state.risk_gate = risk_gate
    application.state.kill_switch = kill_switch
    application.state.execution_engine = engine
    application.state.counters = counters

    @application.get("/health")
    def health() -> dict[str, Any]:
        return {
            "status": "ok",
            "version": __version__,
            "execution_mode": settings.execution_mode.value,
            "audit_verified": audit.verify(),
            "kill_switch_active": kill_switch.active,
            "timestamp": utc_now().isoformat(),
        }

    @application.get("/health/ready")
    def ready() -> JSONResponse:
        verified = audit.verify()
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
        return JSONResponse(kill_switch.snapshot())

    @application.post("/api/v1/kill-switch/activate")
    def activate_kill_switch(command: KillSwitchCommand) -> JSONResponse:
        snapshot = kill_switch.activate(command.reason, actor=command.actor)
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
        audit.append(
            "kill_switch.reset",
            {"actor": command.actor, "confirmation": command.confirmation},
            actor=command.actor,
        )
        return JSONResponse(snapshot)

    @application.get("/api/v1/audit/events")
    def audit_events() -> JSONResponse:
        return JSONResponse([event.model_dump(mode="json") for event in audit.list_events()])

    @application.get("/", response_class=HTMLResponse)
    def dashboard() -> str:
        return (Path(__file__).parent / "dashboard.html").read_text(encoding="utf-8")

    return application


app = create_app()
