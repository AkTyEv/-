"""Bank-transfer (KZT requisites) payment flow of the Telegram bot.

Security model:
  * "Я оплатил" only moves the order to AWAITING_CONFIRMATION — it never confirms anything.
  * Only an administrator (ADMIN_IDS, enforced by the admin router filter) confirms or rejects.
  * Amount, status, ownership and bans are always checked on the server.
  * No buyer bank/card data is requested or stored: buyers only press a button.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta

from aiogram.utils.keyboard import InlineKeyboardBuilder
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from config import Settings
from database.models import AppSetting, Log, Order, OrderStatus, Payment, PaymentStatus, utcnow
from database.repositories import LogRepository, OrderRepository
from services.bans import BanService
from services.notifications import Notifier
from services.orders.service import OrderError, OrderService
from utils.formatting import DIV, h, money, order_title

KEY_ENABLED = "manual_payment.enabled"
KEY_DETAILS = "manual_payment.details"
MAX_DETAILS = 1000


class ManualPaymentError(Exception):
    """User-facing error."""


@dataclass
class ManualConfig:
    enabled: bool
    details: str

    @property
    def usable(self) -> bool:
        return self.enabled and bool(self.details.strip())


async def get_config(session: AsyncSession, settings: Settings) -> ManualConfig:
    rows = {s.key: s for s in await session.scalars(
        select(AppSetting).where(AppSetting.key.in_([KEY_ENABLED, KEY_DETAILS])))}
    enabled = rows[KEY_ENABLED].value == "1" if KEY_ENABLED in rows else settings.manual_payment_enabled
    details = rows[KEY_DETAILS].value if KEY_DETAILS in rows else settings.manual_payment_details
    return ManualConfig(enabled=enabled, details=details or "")


async def _put(session: AsyncSession, key: str, value: str, admin_id: int) -> None:
    row = await session.get(AppSetting, key)
    if row is None:
        session.add(AppSetting(key=key, value=value, updated_by=admin_id))
    else:
        row.value, row.updated_by, row.updated_at = value, admin_id, utcnow()
    await session.flush()


async def set_enabled(session: AsyncSession, enabled: bool, admin_id: int) -> None:
    await _put(session, KEY_ENABLED, "1" if enabled else "0", admin_id)
    await LogRepository(session).add("manual_payment_toggled", admin_id, f"enabled={enabled}")


async def set_details(session: AsyncSession, details: str, admin_id: int) -> str:
    details = (details or "").strip()
    if not details or len(details) > MAX_DETAILS:
        raise ManualPaymentError(f"Реквизиты: от 1 до {MAX_DETAILS} символов.")
    await _put(session, KEY_DETAILS, details, admin_id)
    await LogRepository(session).add("manual_payment_details_changed", admin_id, f"length={len(details)}")
    return details


def payment_purpose(payment: Payment) -> str:
    """Reference the buyer puts into the transfer comment, e.g. 'Заказ #12 · M12-ab34cd'."""
    return f"Заказ #{payment.order_id} · {payment.external_id}"


async def report_paid(session: AsyncSession, settings: Settings, order: Order, telegram_id: int) -> Payment:
    """Buyer says they transferred the money. Returns the pending manual payment. Caller commits.

    Ownership is checked by the caller (the order must belong to `telegram_id`); ban, payment type,
    amount and status are checked here and again inside OrderService.report_manual_payment().
    """
    if await BanService(session).active_ban(telegram_id) is not None:
        raise ManualPaymentError("Доступ к покупкам ограничен.")
    payment = await OrderRepository(session).latest_payment(order.id)
    if order.status == OrderStatus.AWAITING_CONFIRMATION and payment is not None \
            and payment.provider == "manual" and payment.status == PaymentStatus.PENDING:
        return payment  # repeated tap: idempotent, no second notification
    try:
        reported = await OrderService(session, settings).report_manual_payment(order)
    except OrderError as e:
        raise ManualPaymentError(str(e)) from None
    if not reported:
        raise ManualPaymentError("Статус заказа уже изменился.")
    return payment


async def notify_admins(notifier: Notifier, order: Order, payment: Payment) -> None:
    from bot.keyboards.callbacks import AdminOrderCB
    kb = InlineKeyboardBuilder()
    kb.button(text="✅ Подтвердить оплату", callback_data=AdminOrderCB(action="confirm", order_id=order.id))
    kb.button(text="❌ Отклонить", callback_data=AdminOrderCB(action="reject", order_id=order.id))
    kb.adjust(1)
    user = order.user
    await notifier.admins(
        f"💳 <b>Перевод по реквизитам — проверьте поступление</b>\n{DIV}\n"
        f"Заказ: <b>#{order.id}</b> · {order_title(order)}\n"
        f"Покупатель: <code>{user.telegram_id}</code> {('@' + h(user.username)) if user.username else ''}\n"
        f"Сумма: <b>{money(order.total, order.currency)}</b>\n"
        f"Назначение: <code>{h(payment_purpose(payment))}</code>\n\n"
        "Подтверждайте только после фактического поступления денег на счёт.", kb.as_markup())


def check_confirmable(order: Order, payment: Payment | None) -> None:
    """Server-side sanity check before an admin confirms a manual payment."""
    if payment is not None and payment.provider == "manual":
        if payment.amount != order.total or payment.currency != order.currency:
            raise ManualPaymentError("Сумма платежа не совпадает с суммой заказа — подтверждение невозможно.")


async def decisions(session: AsyncSession, limit: int = 20) -> list[Payment]:
    """History of decisions on manual payments: admin confirmations/rejections and timeout cancellations
    (a rejected payment without `confirmed_by` was cancelled automatically by the timeout)."""
    return list(await session.scalars(
        select(Payment).where(Payment.provider == "manual",
                              Payment.status.in_([PaymentStatus.CONFIRMED, PaymentStatus.REJECTED]),
                              Payment.confirmed_at.is_not(None),
                              (Payment.confirmed_by.is_not(None)) | (Payment.status == PaymentStatus.REJECTED))
        .order_by(Payment.confirmed_at.desc(), Payment.id.desc()).limit(limit)))


REMINDER = "manual_payment_reminder"            # periodic reminder delivered to admins
CANCEL_WARNING = "manual_payment_cancel_warning"  # one-off warning when reminders are disabled
WARNINGS = (REMINDER, CANCEL_WARNING)


@dataclass
class UnconfirmedPlan:
    remind: list[Order]        # send a periodic reminder now
    warn_cancel: list[Order]   # reminders are off: send a one-off "will be cancelled" warning now
    cancelled: list[Order]     # cancelled in this pass (reservation released)
    first_warning: dict[int, datetime | None] = field(default_factory=dict)  # order id -> first delivered warning


async def _warning_times(session: AsyncSession, order_id: int, actions=WARNINGS) -> tuple:
    """(first, last) moment a warning about this order was DELIVERED to at least one admin."""
    return (await session.execute(select(func.min(Log.created_at), func.max(Log.created_at)).where(
        Log.action.in_(actions), Log.details == f"order={order_id}"))).one()


async def process_unconfirmed(session: AsyncSession, settings: Settings) -> UnconfirmedPlan:
    """Decide what to do with «Я оплатил» orders that no admin has decided yet.

    Rules (all times are naive UTC from utcnow()):
      * An order is auto-cancelled only if it is older than TIMEOUT hours AND the first warning about it
        was delivered to an admin at least GRACE hours ago. After a long downtime the first pass therefore
        only reminds; cancellation comes GRACE hours later at the earliest.
      * Reminders go out every REMIND hours. With reminders disabled, a single cancel warning is sent once
        the order passes TIMEOUT, and the GRACE period counts from it.
      * Nothing is recorded here for reminders/warnings: the caller records them only after a successful
        delivery (record_delivered), so an undelivered warning never starts the grace period.
      * Cancellation itself is the atomic compare-and-set in OrderService.cancel_unconfirmed().
    Caller commits.
    """
    now = utcnow()
    repo = OrderRepository(session)
    remind_h = settings.manual_confirmation_remind_hours
    timeout_h = settings.manual_confirmation_timeout_hours
    grace = timedelta(hours=settings.manual_confirmation_grace_hours)
    plan = UnconfirmedPlan([], [], [])

    if timeout_h:
        svc = OrderService(session, settings)
        for order in await repo.awaiting_confirmation_before(now - timedelta(hours=timeout_h)):
            first, _ = await _warning_times(session, order.id)
            if first is not None and first <= now - grace:
                closed = await svc.cancel_unconfirmed(
                    order.id, f"no admin decision in {timeout_h}h, warned at {first:%Y-%m-%d %H:%M} UTC")
                if closed is not None:
                    plan.cancelled.append(closed)
            elif first is None and not remind_h:
                plan.warn_cancel.append(order)

    if remind_h:
        for order in await repo.awaiting_confirmation_before(now - timedelta(hours=remind_h)):
            _, last = await _warning_times(session, order.id, (REMINDER,))
            if last is None or last <= now - timedelta(hours=remind_h):
                plan.remind.append(order)
                plan.first_warning[order.id], _ = await _warning_times(session, order.id)
    await session.flush()
    return plan


async def record_delivered(session: AsyncSession, order_ids: list[int], action: str) -> None:
    """Mark warnings as delivered (existing `logs` table — no schema change). Caller commits."""
    logs = LogRepository(session)
    for oid in order_ids:
        await logs.add(action, None, f"order={oid}")
    await session.flush()


def _decision_kb(order: Order):
    from bot.keyboards.callbacks import AdminOrderCB
    kb = InlineKeyboardBuilder()
    kb.button(text="✅ Подтвердить оплату", callback_data=AdminOrderCB(action="confirm", order_id=order.id))
    kb.button(text="❌ Отклонить", callback_data=AdminOrderCB(action="reject", order_id=order.id))
    kb.adjust(1)
    return kb.as_markup()


async def notify_unconfirmed(notifier: Notifier, settings: Settings,
                             plan: UnconfirmedPlan) -> tuple[list[int], list[int]]:
    """Send notifications. Returns order ids whose (reminder, cancel warning) reached at least one admin."""
    now = utcnow()
    grace_h = settings.manual_confirmation_grace_hours
    timeout_h = settings.manual_confirmation_timeout_hours
    reminded, warned = [], []
    for order in plan.remind:
        hours = int((now - order.updated_at).total_seconds() // 3600)
        if timeout_h:
            first = plan.first_warning.get(order.id) or now       # this reminder may be the first one
            by_timeout = order.updated_at + timedelta(hours=timeout_h)
            by_grace = first + timedelta(hours=grace_h)
            left_h = max(0, int(-(-(max(by_timeout, by_grace) - now).total_seconds() // 3600)))
            tail = (f"Без решения заказ будет отменён и резерв снят не раньше чем через {left_h} ч "
                    f"(таймаут {timeout_h} ч и не меньше {grace_h} ч после первого напоминания).")
        else:
            tail = "Автоотмена выключена."
        if await notifier.admins(
                f"⏰ <b>Перевод ждёт решения {hours} ч · заказ #{order.id}</b>\n{DIV}\n"
                f"Покупатель: <code>{order.user.telegram_id}</code> · {money(order.total, order.currency)}\n"
                + tail, _decision_kb(order)):
            reminded.append(order.id)
    for order in plan.warn_cancel:
        if await notifier.admins(
                f"⚠️ <b>Заказ #{order.id} будет отменён через {grace_h} ч</b>\n{DIV}\n"
                f"Перевод ждёт решения больше {timeout_h} ч (напоминания выключены).\n"
                f"Покупатель: <code>{order.user.telegram_id}</code> · {money(order.total, order.currency)}\n"
                "Подтвердите или отклоните оплату, иначе заказ будет отменён и резерв снят.", _decision_kb(order)):
            warned.append(order.id)
    for order in plan.cancelled:
        await notifier.send(order.user.telegram_id,
                            f"⌛ <b>Оплата заказа #{order.id} не подтверждена в срок.</b>\n"
                            "Заказ отменён. Если вы переводили деньги, напишите в поддержку и приложите чек — "
                            "мы проверим платёж вручную.")
        await notifier.admins(
            f"⌛ <b>Заказ #{order.id} отменён по таймауту</b>\n{DIV}\n"
            f"Перевод не подтверждён за {timeout_h} ч, предупреждение было отправлено не менее {grace_h} ч назад; "
            f"резерв снят.\nПокупатель: <code>{order.user.telegram_id}</code> · {money(order.total, order.currency)}\n"
            "Если деньги всё же поступили — свяжитесь с покупателем для возврата или повторного заказа.")
    return reminded, warned
