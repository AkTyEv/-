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
from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from config import Settings
from database.models import (
    AppSetting, Log, Order, OrderStatus, OrderType, Payment, PaymentReceipt, PaymentStatus, ReceiptStatus, utcnow,
)
from database.repositories import LogRepository, OrderRepository, ReceiptRepository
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


# ---------------- payment receipts ----------------
MAX_RECEIPT_BYTES = 20 * 1024 * 1024          # Telegram Bot API download limit
RECEIPT_WAIT_MINUTES = 30                     # keep an unpaid order alive while the buyer finds the receipt
ALLOWED_DOCUMENTS = {                         # mime type -> allowed file extensions
    "application/pdf": {".pdf"},
    "image/jpeg": {".jpg", ".jpeg"},
    "image/png": {".png"},
    "image/webp": {".webp"},
}


class ReceiptFileError(ManualPaymentError):
    """The file itself is not acceptable (type/size); the buyer may simply send another file."""


@dataclass
class ReceiptFile:
    kind: str                 # photo | document
    file_id: str
    file_unique_id: str
    mime_type: str | None = None
    file_name: str | None = None
    file_size: int | None = None


def validate_receipt_file(f: ReceiptFile) -> None:
    """Accept only Telegram photos, JPEG/PNG/WEBP images and PDF documents up to 20 MB.

    For documents both the MIME type reported by Telegram and the file extension must match the whitelist,
    so executables, archives and unknown formats (even renamed ones) are refused.
    """
    if not f.file_id or not f.file_unique_id:
        raise ReceiptFileError("Не удалось прочитать файл. Отправьте фото или PDF ещё раз.")
    if f.file_size is not None and f.file_size <= 0:
        raise ReceiptFileError("Файл пустой. Отправьте фото или PDF с чеком.")
    if f.file_size is not None and f.file_size > MAX_RECEIPT_BYTES:
        raise ReceiptFileError("Файл слишком большой (максимум 20 МБ). Отправьте фото или PDF меньшего размера.")
    if f.kind == "photo":
        return
    if f.kind != "document":
        raise ReceiptFileError("Поддерживаются только фотографии, изображения JPG/PNG/WEBP и PDF.")
    mime = (f.mime_type or "").lower()
    name = (f.file_name or "").lower()
    ext = name[name.rfind("."):] if "." in name else ""
    if mime not in ALLOWED_DOCUMENTS or (name and ext not in ALLOWED_DOCUMENTS[mime]):
        raise ReceiptFileError("Этот формат не поддерживается. Отправьте фотографию, скриншот (JPG/PNG/WEBP) "
                                 "или PDF-документ.")


async def _receipt_context(session: AsyncSession, order: Order, telegram_id: int) -> Payment:
    """Server-side checks before accepting (or asking for) a receipt. Ownership is checked by the caller."""
    if await BanService(session).active_ban(telegram_id) is not None:
        raise ManualPaymentError("Доступ к покупкам ограничен.")
    if order.user.telegram_id != telegram_id:
        raise ManualPaymentError("Заказ не найден.")
    payment = await OrderRepository(session).latest_payment(order.id)
    if payment is None or payment.provider != "manual" or payment.status != PaymentStatus.PENDING:
        raise ManualPaymentError("Сначала выберите оплату переводом по реквизитам.")
    if payment.amount != order.total or payment.currency != order.currency:
        raise ManualPaymentError("Сумма счёта не совпадает с заказом. Обратитесь в поддержку.")
    if order.status == OrderStatus.PENDING_PAYMENT:
        return payment
    if order.status == OrderStatus.AWAITING_CONFIRMATION:
        latest = await ReceiptRepository(session).latest(order.id)
        if latest is not None and latest.status == ReceiptStatus.RESUBMIT_REQUESTED:
            return payment
        raise ManualPaymentError("Чек уже на проверке у администратора. Мы сообщим о результате.")
    raise ManualPaymentError("Заказ уже обработан.")


async def start_receipt(session: AsyncSession, order: Order, telegram_id: int) -> Payment:
    """«✅ Я оплатил»: check everything and let the buyer send a receipt. Does NOT change the order status.

    While the buyer looks for the receipt the unpaid order is kept alive for RECEIPT_WAIT_MINUTES.
    Caller commits.
    """
    payment = await _receipt_context(session, order, telegram_id)
    if order.status == OrderStatus.PENDING_PAYMENT and order.expires_at is not None:
        await session.execute(
            update(Order).where(Order.id == order.id, Order.status == OrderStatus.PENDING_PAYMENT,
                                Order.expires_at < utcnow() + timedelta(minutes=RECEIPT_WAIT_MINUTES))
            .values(expires_at=utcnow() + timedelta(minutes=RECEIPT_WAIT_MINUTES))
            .execution_options(synchronize_session=False))
    return payment


async def submit_receipt(session: AsyncSession, settings: Settings, order: Order, telegram_id: int,
                         f: ReceiptFile) -> tuple[PaymentReceipt, Payment, bool]:
    """Store a receipt and move the order to AWAITING_CONFIRMATION. Returns (receipt, payment, resubmitted).

    Never confirms the payment: an admin checks that the money arrived. Repeated submissions reuse the
    same order and payment. Caller commits.
    """
    validate_receipt_file(f)
    payment = await _receipt_context(session, order, telegram_id)
    resubmitted = order.status == OrderStatus.AWAITING_CONFIRMATION
    receipts = ReceiptRepository(session)
    if resubmitted:
        latest = await receipts.latest(order.id)
        if not await receipts.transition(latest.id, [ReceiptStatus.RESUBMIT_REQUESTED], ReceiptStatus.REJECTED,
                                         None, "replaced by a new receipt"):
            raise ManualPaymentError("Чек уже на проверке у администратора.")
    receipt = await receipts.add(PaymentReceipt(
        order_id=order.id, payment_id=payment.id, user_id=order.user_id, kind=f.kind, file_id=f.file_id,
        file_unique_id=f.file_unique_id, mime_type=f.mime_type, file_name=(f.file_name or None),
        file_size=f.file_size))
    if not resubmitted:
        try:
            if not await OrderService(session, settings).report_manual_payment(order):
                raise ManualPaymentError("Статус заказа уже изменился.")
        except OrderError as e:
            raise ManualPaymentError(str(e)) from None
    await LogRepository(session).add("receipt_submitted", telegram_id,
                                     f"order={order.id} receipt={receipt.id} kind={f.kind} resubmit={resubmitted}")
    return receipt, payment, resubmitted


async def request_new_receipt(session: AsyncSession, order_id: int, admin_id: int) -> PaymentReceipt | None:
    """Admin asks for another receipt. Same order and payment; history kept. None if nothing to do."""
    order = await OrderRepository(session).get(order_id)
    if order is None or order.status != OrderStatus.AWAITING_CONFIRMATION:
        return None
    receipts = ReceiptRepository(session)
    latest = await receipts.latest(order_id)
    if latest is None or not await receipts.transition(
            latest.id, [ReceiptStatus.SUBMITTED], ReceiptStatus.RESUBMIT_REQUESTED, admin_id, "new receipt requested"):
        return None
    await LogRepository(session).add("receipt_resubmit_requested", admin_id, f"order={order_id} receipt={latest.id}")
    await session.refresh(latest)
    return latest


def receipt_caption(order: Order, receipt: PaymentReceipt, resubmitted: bool) -> str:
    user = order.user
    buyer = " ".join(x for x in [h(user.first_name or ""), ("@" + h(user.username)) if user.username else ""] if x)
    lines = [f"🧾 <b>{'Новый чек (повторно)' if resubmitted else 'Чек об оплате'} · проверьте поступление</b>",
             f"Номер заказа: <b>#{order.id}</b>",
             f"Покупатель: {buyer or '—'}",
             f"Telegram ID: <code>{user.telegram_id}</code>",
             f"Товар: {order_title(order)}",
             f"Сумма: <b>{money(order.total, order.currency)}</b>",
             f"Валюта: {h(order.currency)}"]
    if order.type == OrderType.GIFT and order.recipient_username:
        lines.append(f"Получатель подарка: @{h(order.recipient_username)}")
    lines.append("\nЧек не подтверждает оплату — проверьте поступление денег на счёт.")
    return "\n".join(lines)


def receipt_admin_kb(order_id: int):
    from bot.keyboards.callbacks import AdminOrderCB
    kb = InlineKeyboardBuilder()
    kb.button(text="✅ Подтвердить оплату", callback_data=AdminOrderCB(action="confirm", order_id=order_id))
    kb.button(text="❌ Отклонить оплату", callback_data=AdminOrderCB(action="reject", order_id=order_id))
    kb.button(text="🔄 Запросить другой чек", callback_data=AdminOrderCB(action="receipt_again", order_id=order_id))
    kb.adjust(1)
    return kb.as_markup()


async def notify_admins_receipt(notifier: Notifier, order: Order, payment: Payment, receipt: PaymentReceipt,
                                resubmitted: bool) -> int:
    """Forward the receipt file to every admin; fall back to a text notification if the file can't be sent."""
    delivered = await notifier.admins_file(receipt.kind, receipt.file_id,
                                           receipt_caption(order, receipt, resubmitted), receipt_admin_kb(order.id))
    if not delivered:
        await notify_admins(notifier, order, payment)
    return delivered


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
