"""Background jobs: order expiry and reconciliation of provider invoices (missed webhooks)."""
from __future__ import annotations

import asyncio
import logging

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from config import Settings
from database.models import Payment
from database.repositories import OrderRepository
from services.bans import BanService
from services.notifications import Notifier
from services.orders.service import OrderService
from services.payments import PaymentProviderError, PaymentRegistry
from services.payments.effects import handle_outcome
from services.payments.processing import apply_invoice_state
from utils.security import SecretBox

log = logging.getLogger(__name__)


async def expire_once(sessionmaker: async_sessionmaker[AsyncSession], settings: Settings,
                      notifier: Notifier | None, payments: PaymentRegistry | None = None) -> int:
    async with sessionmaker() as session:
        repo = OrderRepository(session)
        expired = await OrderService(session, settings).expire_stale()
        invoices: list[Payment] = [p for o in expired if (p := await repo.latest_payment(o.id))]
        await session.commit()
    for payment in invoices:
        provider = payments.get(payment.provider) if payments else None
        if provider is not None and provider.automatic:
            try:
                await provider.cancel_invoice(payment.external_id)
            except PaymentProviderError as e:
                log.warning("could not cancel expired invoice for order %s: %s", payment.order_id, e)
    if notifier:
        for o in expired:
            await notifier.send(o.user.telegram_id, f"⌛ Время оплаты заказа #{o.id} истекло, резерв снят.")
    return len(expired)


async def expire_bans_once(sessionmaker, notifier: Notifier | None) -> int:
    async with sessionmaker() as session:
        expired = await BanService(session).expire_due()
        await session.commit()
    if notifier:
        for ban in expired:
            await notifier.admins(f"🔓 Срок блокировки истёк: <code>{ban.telegram_id}</code> — доступ восстановлен.")
    return len(expired)


async def manual_confirmations_once(sessionmaker, settings: Settings,
                                    notifier: Notifier | None) -> tuple[int, int, int]:
    """Remind admins about undecided bank transfers and cancel them after the timeout + grace period.

    Order of operations matters for restarts and crashes:
      1. cancellations are committed first (atomic per order);
      2. reminders/warnings are sent;
      3. only warnings that reached at least one admin are recorded — an undelivered warning
         never starts the grace period, so an order is never cancelled without a seen warning.
    Returns (reminders delivered, cancel warnings delivered, orders cancelled).
    """
    from services.payments import manual_flow
    async with sessionmaker() as session:
        plan = await manual_flow.process_unconfirmed(session, settings)
        await session.commit()
    if notifier is None:
        return 0, 0, len(plan.cancelled)
    reminded, warned = await manual_flow.notify_unconfirmed(notifier, settings, plan)
    if reminded or warned:
        async with sessionmaker() as session:
            await manual_flow.record_delivered(session, reminded, manual_flow.REMINDER)
            await manual_flow.record_delivered(session, warned, manual_flow.CANCEL_WARNING)
            await session.commit()
    return len(reminded), len(warned), len(plan.cancelled)


async def reconcile_once(sessionmaker, settings: Settings, payments: PaymentRegistry, notifier: Notifier,
                         box: SecretBox) -> dict[str, int]:
    """Poll provider API for still-pending invoices: catches webhooks that never arrived."""
    stats: dict[str, int] = {}
    for provider in payments.available():
        if not provider.automatic:
            continue
        async with sessionmaker() as session:
            pending_ids = [p.id for p in await OrderRepository(session).pending_payments(provider.name)]
        for pid in pending_ids:
            async with sessionmaker() as session:
                payment = await session.get(Payment, pid)
                try:
                    state = await provider.get_invoice(payment.external_id)
                    outcome = await apply_invoice_state(session, settings, payment, state)
                    await session.commit()
                except (PaymentProviderError, ValueError) as e:
                    await session.rollback()
                    log.warning("reconciliation failed for payment %s: %s", pid, e)
                    stats["error"] = stats.get("error", 0) + 1
                    continue
            stats[outcome.kind] = stats.get(outcome.kind, 0) + 1
            await handle_outcome(outcome, notifier, box, settings)
    return stats


async def run_workers(sessionmaker, settings: Settings, payments: PaymentRegistry, notifier: Notifier,
                      box: SecretBox, interval: int = 30) -> None:
    while True:
        try:
            await expire_once(sessionmaker, settings, notifier, payments)
            await expire_bans_once(sessionmaker, notifier)
            await manual_confirmations_once(sessionmaker, settings, notifier)
            await reconcile_once(sessionmaker, settings, payments, notifier, box)
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001 - worker must survive any single failure
            log.exception("background worker iteration failed")
        await asyncio.sleep(interval)
