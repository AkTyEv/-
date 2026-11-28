"""Applies provider invoice states (webhook or API reconciliation) to orders. Idempotent."""
from __future__ import annotations

import logging
from dataclasses import dataclass

from sqlalchemy.ext.asyncio import AsyncSession

from config import Settings
from database.models import Order, OrderStatus, Payment, PaymentStatus
from database.repositories import LogRepository, OrderRepository
from services.orders.service import OrderError, OrderService

from .base import InvoiceState
from .xrocket import order_id_from_client_invoice_id

log = logging.getLogger(__name__)


@dataclass
class Outcome:
    kind: str  # delivered | duplicate | late_payment | amount_mismatch | closed | partially_paid | noop | unknown
    order: Order | None = None
    payment: Payment | None = None


async def apply_invoice_state(session: AsyncSession, settings: Settings, payment: Payment,
                              state: InvoiceState) -> Outcome:
    """Caller commits the session and then performs side effects (delivery / notifications)."""
    if state.external_id != payment.external_id:
        raise ValueError("invoice id mismatch")
    linked = order_id_from_client_invoice_id(state.client_invoice_id)
    if linked is not None and linked != payment.order_id:
        log.error("invoice %s linked to order %s but payment belongs to order %s",
                  state.external_id, linked, payment.order_id)
        return Outcome("unknown", payment=payment)

    logs = LogRepository(session)
    orders = OrderRepository(session)
    svc = OrderService(session, settings)
    previous = payment.provider_status
    payment.provider_status = state.status[:32]
    order = await orders.get(payment.order_id)

    if state.status == "paid":
        if (payment.pay_asset and state.price_currency and state.price_currency.upper() != payment.pay_asset.upper()) \
                or (payment.pay_amount is not None and state.price_amount is not None
                    and state.price_amount < payment.pay_amount):
            await logs.add("payment_amount_mismatch", None,
                           f"order={payment.order_id} invoice={state.external_id} "
                           f"got={state.price_amount} {state.price_currency} expected={payment.pay_amount} "
                           f"{payment.pay_asset}")
            return Outcome("amount_mismatch", order, payment)
        pending = payment if payment.status == PaymentStatus.PENDING else None
        try:
            result = await svc.confirm_payment(payment.order_id, pending, None)
        except OrderError as e:
            await logs.add("payment_confirm_failed", None, f"order={payment.order_id} {e}")
            return Outcome("late_payment", order, payment)
        if result.applied:
            return Outcome("delivered", result.order, payment)
        if result.order.status in (OrderStatus.PAID, OrderStatus.COMPLETED):
            return Outcome("duplicate", result.order, payment)
        # paid, but the order had already been cancelled/expired → needs manual refund
        await logs.add("late_payment", None, f"order={payment.order_id} invoice={state.external_id}")
        return Outcome("late_payment", result.order, payment)

    if state.status in ("expired", "cancelled"):
        new_payment = PaymentStatus.EXPIRED if state.status == "expired" else PaymentStatus.REJECTED
        await orders.set_payment_status(payment.id, PaymentStatus.PENDING, new_payment)
        to = OrderStatus.EXPIRED if state.status == "expired" else OrderStatus.CANCELLED
        latest = await orders.latest_payment(payment.order_id)
        if latest is not None and latest.id != payment.id:
            # user already switched to another payment method; keep the order open
            return Outcome("noop", order, payment)
        closed = await svc.close_unpaid(payment.order_id, to, None, f"xrocket:{state.status}")
        return Outcome("closed" if closed else "noop", order, payment)

    if state.status == "partially_paid":
        if previous != "partially_paid":
            await logs.add("payment_partially_paid", None, f"order={payment.order_id} invoice={state.external_id}")
            return Outcome("partially_paid", order, payment)
        return Outcome("noop", order, payment)

    if state.status == "active":
        return Outcome("noop", order, payment)
    log.warning("unknown xRocket invoice status %r for invoice %s", state.status, state.external_id)
    return Outcome("unknown", order, payment)
