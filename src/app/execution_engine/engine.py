"""Risk-gated execution engine with shadow-first behavior."""
from __future__ import annotations

import threading
import uuid
from collections.abc import Callable
from datetime import datetime
from decimal import Decimal

from app.audit_monitor.base import AuditLog
from app.audit_monitor.memory import MemoryAuditLog
from app.audit_monitor.slippage import calculate_slippage
from app.config import Settings
from app.execution_engine.broker import (
    BrokerAdapter,
    BrokerRepriceRequired,
    BrokerTimeout,
    SandboxBrokerAdapter,
)
from app.execution_engine.schemas import BrokerOrderResult
from app.risk_gate import RiskGate
from app.schemas import (
    ExecutionMode,
    ExecutionReport,
    ExecutionStatus,
    LiveValidation,
    RiskContext,
    TradeIntent,
)
from app.utils import utc_now


def _error_code(exc: Exception) -> str:
    """Short, secret-free cause for the report: broker code if provided, else class name."""
    code = getattr(exc, "error_code", None)
    return str(code) if code else type(exc).__name__


class IntentRegistry:
    """Bounded, insertion-ordered intent store.

    Long-running sessions would otherwise keep every intent forever (memory
    leak).  When ``max_entries`` is exceeded, the oldest entries are evicted.
    Consumers that need an evicted intent (e.g. fill mapping after a restart)
    already handle the miss explicitly.
    """

    def __init__(self, max_entries: int = 512) -> None:
        self.max_entries = max(1, int(max_entries))
        self._items: dict[str, TradeIntent] = {}
        # Sync API endpoints run in a threadpool; eviction + lookup must be
        # atomic so concurrent requests cannot corrupt the bounded store.
        self._lock = threading.Lock()

    def remember(self, key: str, intent: TradeIntent) -> None:
        with self._lock:
            self._items.pop(key, None)  # re-insert to refresh recency
            self._items[key] = intent
            while len(self._items) > self.max_entries:
                del self._items[next(iter(self._items))]

    def get(self, key: str) -> TradeIntent | None:
        with self._lock:
            return self._items.get(key)

    def __contains__(self, key: object) -> bool:
        with self._lock:
            return key in self._items

    def __len__(self) -> int:
        with self._lock:
            return len(self._items)


class ExecutionEngine:
    def __init__(
        self,
        settings: Settings | None = None,
        *,
        risk_gate: RiskGate | None = None,
        broker: BrokerAdapter | None = None,
        audit_log: AuditLog | None = None,
        clock: Callable[[], datetime] = utc_now,
    ) -> None:
        self.settings = settings or Settings()
        self.risk_gate = risk_gate or RiskGate(self.settings.risk_config())
        self.broker = broker if broker is not None else SandboxBrokerAdapter()
        self.audit_log = audit_log or MemoryAuditLog()
        self.clock = clock
        self._intents = IntentRegistry()

    def execute(
        self,
        intent: TradeIntent,
        context: RiskContext,
        *,
        mode: ExecutionMode | None = None,
        live_validation: LiveValidation | None = None,
    ) -> ExecutionReport:
        selected_mode = mode or self.settings.execution_mode
        now = self.clock()
        report = ExecutionReport(
            report_id="report-" + uuid.uuid4().hex,
            intent_id=intent.intent_id,
            idempotency_key=intent.idempotency_key,
            mode=selected_mode,
            status=ExecutionStatus.PENDING,
            created_at=now,
            updated_at=now,
        )
        self._intents.remember(intent.intent_id, intent)
        if selected_mode != self.settings.execution_mode and selected_mode != ExecutionMode.SHADOW_PAPER:
            return self._finish(
                report,
                ExecutionStatus.REJECTED,
                error="MODE_NOT_ENABLED_IN_CONFIG",
                event_type="execution.rejected",
            )
        decision = self.risk_gate.evaluate(intent, context)
        report.metadata["risk_decision"] = decision.model_dump(mode="json")
        if not decision.allowed:
            return self._finish(
                report,
                ExecutionStatus.REJECTED,
                error="RISK_BLOCKED: " + ",".join(reason.code for reason in decision.reasons),
                event_type="execution.risk_blocked",
            )
        if selected_mode == ExecutionMode.SHADOW_PAPER:
            report.status = ExecutionStatus.SHADOW
            report.reconciled = True
            report.metadata["broker_called"] = False
            return self._finish(report, ExecutionStatus.SHADOW, event_type="execution.shadow")
        if selected_mode == ExecutionMode.PAPER:
            if not self.broker.paper_mode:
                return self._finish(
                    report, ExecutionStatus.REJECTED, error="PAPER_MODE_REQUIRES_PAPER_BROKER",
                    event_type="execution.rejected",
                )
        elif selected_mode in {ExecutionMode.TINY_LIVE, ExecutionMode.LIVE}:
            validation_error = self._live_gate_error(intent, selected_mode, live_validation)
            if validation_error:
                return self._finish(
                    report, ExecutionStatus.REJECTED, error=validation_error,
                    event_type="execution.live_gate_blocked",
                )
        else:
            return self._finish(report, ExecutionStatus.REJECTED, error="UNKNOWN_EXECUTION_MODE")
        # Persist the validation decision before any broker call.  If the audit
        # sink fails, no order is sent.
        try:
            self.audit_log.append(
                "execution.submit_authorized",
                {"mode": selected_mode.value, "risk_decision": decision.model_dump(mode="json")},
                intent_id=intent.intent_id,
                timestamp=now,
            )
        except Exception as exc:
            return self._finish(
                report, ExecutionStatus.REJECTED, error=f"AUDIT_UNAVAILABLE:{type(exc).__name__}",
                event_type="execution.audit_failed",
            )
        try:
            result = self.broker.submit_order(intent, intent.idempotency_key)
            return self._from_broker(report, result, intent)
        except BrokerRepriceRequired as exc:
            try:
                result = self.broker.reprice_order(exc.order_id or "", intent)
                return self._from_broker(report, result, intent)
            except Exception as reprice_exc:
                return self._finish(
                    report, ExecutionStatus.ERROR, error=f"REPRICE_FAILED:{_error_code(reprice_exc)}",
                    event_type="execution.error",
                )
        except BrokerTimeout as exc:
            if exc.order_id:
                try:
                    self.broker.cancel_order(exc.order_id)
                except Exception:
                    pass
            return self._finish(
                report, ExecutionStatus.ERROR, error="BROKER_TIMEOUT", event_type="execution.timeout"
            )
        except Exception as exc:
            return self._finish(
                report, ExecutionStatus.ERROR, error=f"BROKER_ERROR:{_error_code(exc)}",
                event_type="execution.error",
            )

    def _live_gate_error(
        self,
        intent: TradeIntent,
        mode: ExecutionMode,
        validation: LiveValidation | None,
    ) -> str | None:
        if self.settings.execution_mode != mode:
            return "LIVE_MODE_NOT_ENABLED_IN_CONFIG"
        if not self.settings.live_approved or not self.settings.live_approval_reference:
            return "LIVE_APPROVAL_MISSING"
        if self.broker.paper_mode:
            return "LIVE_MODE_REQUIRES_NON_PAPER_BROKER"
        if validation is None or not validation.passed:
            return "LIVE_VALIDATION_MISSING"
        if validation.validator != "deterministic":
            return "LIVE_VALIDATOR_MUST_BE_DETERMINISTIC"
        if validation.reference != self.settings.live_approval_reference:
            return "LIVE_APPROVAL_REFERENCE_MISMATCH"
        notional = max(
            intent.max_loss,
            sum((abs(leg.notional) for leg in intent.legs), Decimal("0")),
        )
        if notional > self.settings.live_max_notional:
            return "LIVE_NOTIONAL_LIMIT_EXCEEDED"
        return None

    def _from_broker(
        self, report: ExecutionReport, result: BrokerOrderResult, intent: TradeIntent
    ) -> ExecutionReport:
        report.broker_order_id = result.order_id
        report.status = result.status
        report.fills = result.fills
        report.error = result.error
        slippage = calculate_slippage(intent, result.fills)
        report.expected_slippage = slippage.expected_slippage
        report.actual_slippage = slippage.actual_slippage
        report.reconciled = result.status in {
            ExecutionStatus.FILLED,
            ExecutionStatus.PARTIALLY_FILLED,
            ExecutionStatus.CANCELLED,
            ExecutionStatus.REJECTED,
        }
        report.metadata["broker_called"] = True
        return self._finish(report, result.status, error=result.error, event_type="execution.broker_result")

    def _finish(
        self,
        report: ExecutionReport,
        status: ExecutionStatus,
        *,
        error: str | None = None,
        event_type: str,
    ) -> ExecutionReport:
        report.status = status
        report.error = error
        report.updated_at = self.clock()
        try:
            self.audit_log.append(
                event_type,
                report.model_dump(mode="json", exclude={"metadata"}),
                intent_id=report.intent_id,
                timestamp=report.updated_at,
            )
        except Exception as exc:
            report.reconciled = False
            report.metadata["audit_error"] = type(exc).__name__
            if report.error is None:
                report.error = f"AUDIT_FAILED_AFTER_EVENT:{type(exc).__name__}"
        return report

    def reprice(
        self,
        order_id: str,
        intent: TradeIntent,
        context: RiskContext,
        *,
        mode: ExecutionMode = ExecutionMode.PAPER,
    ) -> ExecutionReport:
        """Reprice a working PAPER order (used for GTC exits) through risk + audit.

        This path is deliberately PAPER-only: it never bypasses ``RiskGate``
        (including the global kill switch) and never authorizes TINY_LIVE/LIVE.
        If the broker refuses replacement, ``BrokerRepriceRequired`` is reported
        so the caller can fall back to a fresh limit intent.
        """
        selected_mode = mode or self.settings.execution_mode
        now = self.clock()
        report = ExecutionReport(
            report_id="report-" + uuid.uuid4().hex,
            intent_id=intent.intent_id,
            idempotency_key=intent.idempotency_key,
            mode=selected_mode,
            status=ExecutionStatus.PENDING,
            created_at=now,
            updated_at=now,
        )
        self._intents.remember(intent.intent_id, intent)
        if (
            selected_mode != ExecutionMode.PAPER
            or self.settings.execution_mode != ExecutionMode.PAPER
        ):
            return self._finish(
                report,
                ExecutionStatus.REJECTED,
                error="REPRICE_REQUIRES_PAPER_MODE",
                event_type="execution.rejected",
            )
        if not self.broker.paper_mode:
            return self._finish(
                report,
                ExecutionStatus.REJECTED,
                error="PAPER_MODE_REQUIRES_PAPER_BROKER",
                event_type="execution.rejected",
            )
        decision = self.risk_gate.evaluate(intent, context)
        report.metadata["risk_decision"] = decision.model_dump(mode="json")
        if not decision.allowed:
            return self._finish(
                report,
                ExecutionStatus.REJECTED,
                error="RISK_BLOCKED: " + ",".join(reason.code for reason in decision.reasons),
                event_type="execution.risk_blocked",
            )
        try:
            self.audit_log.append(
                "execution.reprice_authorized",
                {
                    "mode": selected_mode.value,
                    "replaces_order_id": order_id,
                    "risk_decision": decision.model_dump(mode="json"),
                },
                intent_id=intent.intent_id,
                timestamp=now,
            )
        except Exception as exc:
            return self._finish(
                report,
                ExecutionStatus.REJECTED,
                error=f"AUDIT_UNAVAILABLE:{type(exc).__name__}",
                event_type="execution.audit_failed",
            )
        try:
            result = self.broker.reprice_order(order_id, intent)
            return self._from_broker(report, result, intent)
        except BrokerRepriceRequired as exc:
            return self._finish(
                report,
                ExecutionStatus.ERROR,
                error=f"REPRICE_REQUIRED:{type(exc).__name__}",
                event_type="execution.reprice_required",
            )
        except BrokerTimeout as exc:
            if exc.order_id:
                try:
                    self.broker.cancel_order(exc.order_id)
                except Exception:
                    pass
            return self._finish(
                report, ExecutionStatus.ERROR, error="BROKER_TIMEOUT", event_type="execution.timeout"
            )
        except Exception as exc:
            return self._finish(
                report,
                ExecutionStatus.ERROR,
                error=f"BROKER_ERROR:{_error_code(exc)}",
                event_type="execution.error",
            )

    def reconcile(self, report: ExecutionReport) -> ExecutionReport:
        if not report.broker_order_id:
            report.reconciled = True
            return report
        try:
            result = self.broker.get_order(report.broker_order_id)
            report.broker_order_id = result.order_id or report.broker_order_id
            report.status = result.status
            report.fills = result.fills
            report.error = result.error
            report.reconciled = True
            report.updated_at = self.clock()
            self.audit_log.append(
                "execution.reconciled",
                {"report_id": report.report_id, "status": result.status.value},
                intent_id=report.intent_id,
            )
        except Exception as exc:
            report.reconciled = False
            report.error = f"RECONCILIATION_FAILED:{type(exc).__name__}"
        return report
