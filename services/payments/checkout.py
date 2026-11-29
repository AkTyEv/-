"""Payment flow (invoice creation and status refresh) used by the Telegram bot."""
from __future__ import annotations

import logging

from sqlalchemy.ext.asyncio import AsyncSession

from config import Settings
from database.models import Order, OrderStatus, Payment, PaymentStatus
from database.repositories import OrderRepository
from services.bans import BanService
from services.orders.service import OrderService

from .base import PaymentProvider, PaymentProviderError
from .processing import Outcome, apply_invoice_state

log = logging.getLogger(__name__)


class CheckoutError(Exception):
    """User-facing error message."""


async def start_payment(session: AsyncSession, settings: Settings, provider: PaymentProvider, order: Order,
                        customer_tg_id: int) -> Payment:
    """Return the pending payment for this provider, creating an invoice only if none exists (idempotent)."""
    if order.status != OrderStatus.PENDING_PAYMENT:
        raise CheckoutError("Заказ недоступен для оплаты.")
    if await BanService(session).active_ban(customer_tg_id) is not None:
        raise CheckoutError("Доступ к покупкам ограничен.")
    repo = OrderRepository(session)
    payment = await repo.latest_payment(order.id)
    if payment and payment.status == PaymentStatus.PENDING and payment.provider == provider.name:
        return payment
    if payment and payment.status == PaymentStatus.PENDING:
        await repo.set_payment_status(payment.id, PaymentStatus.PENDING, PaymentStatus.EXPIRED)
    seconds = max(60, int((order.expires_at - order.created_at).total_seconds())) if order.expires_at else 1800
    try:
        invoice = await provider.create_invoice(order.id, order.total, settings.currency,
                                                f"{settings.shop_name}: заказ #{order.id}", seconds,
                                                customer_tg_id=customer_tg_id)
    except PaymentProviderError as e:
        log.error("invoice creation failed for order %s: %s", order.id, e)
        if e.problem_type == "/api/problems/client_id_already_taken":
            raise CheckoutError("Счёт по этому заказу уже создан. Откройте заказ заново.") from None
        raise CheckoutError("Платёжная система недоступна. Попробуйте позже.") from None
    return await OrderService(session, settings).attach_payment(
        order, provider.name, invoice.external_id, invoice.pay_url,
        invoice.pay_asset, invoice.pay_amount, invoice.exchange_rate)


async def refresh_payment(session: AsyncSession, settings: Settings, provider: PaymentProvider,
                          payment: Payment) -> tuple[Outcome, str]:
    """Ask the provider for the invoice status and apply it. Caller commits and runs side effects."""
    if not provider.automatic:
        raise CheckoutError("Этот платёж подтверждает администратор.")
    try:
        state = await provider.get_invoice(payment.external_id)
    except PaymentProviderError:
        raise CheckoutError("Не удалось проверить оплату, попробуйте позже.") from None
    return await apply_invoice_state(session, settings, payment, state), state.status
