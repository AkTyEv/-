"""Background jobs: order expiry and automatic CryptoPay payment detection."""
from __future__ import annotations

import asyncio
import logging

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from config import Settings
from database.repositories import OrderRepository
from services.notifications import Notifier
from services.orders.fulfilment import deliver
from services.orders.service import OrderError, OrderService
from services.payments import PaymentProviderError, PaymentRegistry
from utils.security import SecretBox

log = logging.getLogger(__name__)


async def expire_once(sessionmaker: async_sessionmaker[AsyncSession], settings: Settings,
                      notifier: Notifier | None) -> int:
    async with sessionmaker() as session:
        expired = await OrderService(session, settings).expire_stale()
        await session.commit()
    if notifier:
        for o in expired:
            await notifier.send(o.user.telegram_id, f"⌛ Время оплаты заказа #{o.id} истекло, резерв снят.")
    return len(expired)


async def poll_payments_once(sessionmaker, settings: Settings, payments: PaymentRegistry, notifier: Notifier,
                             box: SecretBox) -> int:
    confirmed = 0
    for provider in payments.available():
        if provider.name == "manual":
            continue
        async with sessionmaker() as session:
            pending = await OrderRepository(session).pending_payments(provider.name)
            for payment in pending:
                try:
                    if not await provider.is_paid(payment.external_id):
                        continue
                    result = await OrderService(session, settings).confirm_payment(payment.order_id, payment, None)
                    await session.commit()
                except (PaymentProviderError, OrderError) as e:
                    log.warning("payment check failed for %s: %s", payment.id, e)
                    await session.rollback()
                    continue
                if result.applied:
                    confirmed += 1
                    await deliver(result.order, notifier, box, settings)
    return confirmed


async def run_workers(sessionmaker, settings: Settings, payments: PaymentRegistry, notifier: Notifier,
                      box: SecretBox, interval: int = 20) -> None:
    while True:
        try:
            await expire_once(sessionmaker, settings, notifier)
            await poll_payments_once(sessionmaker, settings, payments, notifier, box)
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001 - worker must survive any single failure
            log.exception("background worker iteration failed")
        await asyncio.sleep(interval)
