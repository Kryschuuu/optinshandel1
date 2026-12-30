"""Broker protocol and an explicitly paper-only sandbox implementation."""
from __future__ import annotations

from typing import Protocol

from app.execution_engine.schemas import BrokerOrderResult
from app.schemas import ExecutionStatus, Fill, OrderType, TradeIntent
from app.utils import sha256_text


class BrokerTimeout(RuntimeError):
    def __init__(self, message: str, order_id: str | None = None):
        self.order_id = order_id
        super().__init__(message)


class BrokerRepriceRequired(RuntimeError):
    def __init__(self, message: str, order_id: str | None = None):
        self.order_id = order_id
        super().__init__(message)


class BrokerAdapter(Protocol):
    paper_mode: bool

    def submit_order(
        self, intent: TradeIntent, idempotency_key: str, timeout_seconds: float = 5.0
    ) -> BrokerOrderResult: ...

    def get_order(self, order_id: str) -> BrokerOrderResult: ...

    def cancel_order(self, order_id: str) -> BrokerOrderResult: ...

    def reprice_order(self, order_id: str, intent: TradeIntent) -> BrokerOrderResult: ...


class SandboxBrokerAdapter:
    """Deterministic in-memory broker; it can never send a live order."""

    paper_mode = True
    # Repricing in the sandbox cancels and resubmits a new limit ticket; there is
    # no working GTC order at an external broker to modify in place.
    supports_reprice = False

    def __init__(self, *, auto_fill: bool = True) -> None:
        self.auto_fill = auto_fill
        self._orders: dict[str, BrokerOrderResult] = {}
        self._idempotency: dict[str, str] = {}

    def submit_order(
        self, intent: TradeIntent, idempotency_key: str, timeout_seconds: float = 5.0
    ) -> BrokerOrderResult:
        if intent.order_type != OrderType.LIMIT:
            raise ValueError("Sandbox broker accepts limit orders only")
        existing_id = self._idempotency.get(idempotency_key)
        if existing_id:
            return self._orders[existing_id]
        order_id = "sandbox-" + sha256_text(idempotency_key)[:20]
        timestamp = intent.created_at
        fills = []
        if self.auto_fill:
            for leg in intent.legs:
                fills.append(
                    Fill(
                        fill_id=f"{order_id}-{leg.option_symbol}",
                        option_symbol=leg.option_symbol,
                        action=leg.action,
                        quantity=leg.quantity,
                        price=leg.limit_price,
                        timestamp=timestamp,
                        broker_order_id=order_id,
                        expected_price=leg.limit_price,
                    )
                )
        result = BrokerOrderResult(
            order_id=order_id,
            status=ExecutionStatus.FILLED if self.auto_fill else ExecutionStatus.SUBMITTED,
            fills=fills,
        )
        self._orders[order_id] = result
        self._idempotency[idempotency_key] = order_id
        return result.model_copy(deep=True)

    def get_order(self, order_id: str) -> BrokerOrderResult:
        if order_id not in self._orders:
            raise KeyError(order_id)
        return self._orders[order_id].model_copy(deep=True)

    def cancel_order(self, order_id: str) -> BrokerOrderResult:
        result = self.get_order(order_id)
        if result.status == ExecutionStatus.SUBMITTED:
            result.status = ExecutionStatus.CANCELLED
            self._orders[order_id] = result
        return result.model_copy(deep=True)

    def reprice_order(self, order_id: str, intent: TradeIntent) -> BrokerOrderResult:
        # Sandbox repricing is a new deterministic limit ticket, never a market order.
        result = self.get_order(order_id)
        if result.status != ExecutionStatus.SUBMITTED:
            raise BrokerRepriceRequired("Only submitted sandbox orders can be repriced", order_id)
        result.status = ExecutionStatus.CANCELLED
        self._orders[order_id] = result
        return self.submit_order(intent, intent.idempotency_key + ":reprice")
