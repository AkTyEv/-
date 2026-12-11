from __future__ import annotations

from aiogram import F, Router
from aiogram.filters import StateFilter
from aiogram.fsm.context import FSMContext
from aiogram.fsm.storage.base import BaseStorage, StorageKey
from aiogram.types import CallbackQuery, Message
from aiogram.utils.keyboard import InlineKeyboardBuilder
from sqlalchemy.ext.asyncio import AsyncSession

from bot.keyboards.admin import admin_order_actions, admin_orders
from bot.keyboards.callbacks import AdminCB, AdminOrderCB
from bot.keyboards.reviews import review_prompt
from bot.keyboards.callbacks import OrderCB
from bot.states import ReceiptFlow, RejectFlow
from bot.ui import render
from config import Settings
from database.models import OrderStatus, OrderType, ReceiptStatus
from database.repositories import OrderRepository, ReceiptRepository
from services.notifications import Notifier
from services.orders.fulfilment import deliver
from services.payments import manual_flow
from services.orders.service import OrderError, OrderService
from utils.formatting import DIV, h, order_card
from utils.security import SecretBox

router = Router(name="admin_orders")
PER_PAGE = 10
SECTIONS = {
    "orders_pending": ("🧾 Заказы на проверке", [OrderStatus.AWAITING_CONFIRMATION, OrderStatus.PENDING_PAYMENT]),
    "orders_awaiting": ("💳 Переводы: ожидают подтверждения", [OrderStatus.AWAITING_CONFIRMATION]),
    "orders_paid": ("📦 Оплачены, ждут выдачи", [OrderStatus.PAID]),
    "orders_all": ("📚 Все заказы", list(OrderStatus)),
}


@router.callback_query(AdminCB.filter(F.section.in_(SECTIONS.keys())))
async def list_orders(call: CallbackQuery, callback_data: AdminCB, session: AsyncSession) -> None:
    title, statuses = SECTIONS[callback_data.section]
    page = max(0, callback_data.page)
    orders, total = await OrderRepository(session).list_by_status(statuses, page * PER_PAGE, PER_PAGE)
    await render(call, f"<b>{title}</b>\n{DIV}\nВсего: {total}",
                 admin_orders(orders, total, page, PER_PAGE, callback_data.section))


@router.callback_query(AdminOrderCB.filter(F.action == "view"))
async def view_order(call: CallbackQuery, callback_data: AdminOrderCB, session: AsyncSession) -> None:
    order = await OrderRepository(session).get(callback_data.order_id)
    if order is None:
        await call.answer("Не найден", show_alert=True)
        return
    payment = await OrderRepository(session).latest_payment(order.id)
    buyer = order.user
    extra = (f"\n{DIV}\n👤 Покупатель: <code>{buyer.telegram_id}</code> "
             f"{('@' + h(buyer.username)) if buyer.username else ''}")
    if payment:
        extra += f"\n💳 Платёж: {payment.provider} · {payment.status.value} · <code>{h(payment.external_id)}</code>"
    await render(call, order_card(order) + extra, admin_order_actions(order))


@router.callback_query(AdminOrderCB.filter(F.action == "confirm"))
async def confirm(call: CallbackQuery, callback_data: AdminOrderCB, session: AsyncSession, settings: Settings,
                  notifier: Notifier, box: SecretBox) -> None:
    repo = OrderRepository(session)
    payment = await repo.latest_payment(callback_data.order_id)
    order = await repo.get(callback_data.order_id)
    try:
        if order is not None:
            manual_flow.check_confirmable(order, payment)
    except manual_flow.ManualPaymentError as e:
        await call.answer(str(e), show_alert=True)
        return
    try:
        result = await OrderService(session, settings).confirm_payment(
            callback_data.order_id, payment if payment and payment.status.value == "pending" else None,
            call.from_user.id)
    except OrderError as e:
        await call.answer(str(e), show_alert=True)
        return
    if not result.applied:
        await call.answer(f"Заказ уже обработан: {result.order.status.value}", show_alert=True)
        return
    await session.commit()
    await deliver(result.order, notifier, box, settings)
    await render(call, order_card(result.order) + "\n\n✅ Оплата подтверждена.", admin_order_actions(result.order))


@router.callback_query(AdminOrderCB.filter(F.action == "reject"))
async def reject(call: CallbackQuery, callback_data: AdminOrderCB, session: AsyncSession, settings: Settings,
                 notifier: Notifier) -> None:
    order = await OrderService(session, settings).reject_payment(callback_data.order_id, call.from_user.id)
    if order is None:
        await call.answer("Заказ уже обработан", show_alert=True)
        return
    await session.commit()
    await notifier.send(order.user.telegram_id,
                        f"❌ <b>Оплата по заказу #{order.id} не подтверждена.</b>\n"
                        "Платёж не найден на счёте, заказ отменён. Если вы уверены, что оплатили, "
                        "напишите в поддержку и приложите чек.")
    await render(call, order_card(order) + "\n\n⛔ Платёж отклонён, заказ отменён.", admin_order_actions(order))


RECEIPT_LABELS = {ReceiptStatus.SUBMITTED: "🕓 на проверке", ReceiptStatus.RESUBMIT_REQUESTED: "🔄 запрошен новый",
                  ReceiptStatus.ACCEPTED: "✅ принят", ReceiptStatus.REJECTED: "❌ отклонён / заменён"}


@router.callback_query(AdminOrderCB.filter(F.action == "receipt_again"))
async def receipt_again(call: CallbackQuery, callback_data: AdminOrderCB, session: AsyncSession,
                        notifier: Notifier, fsm_storage: BaseStorage) -> None:
    """Ask the buyer for another receipt: same order and payment, previous receipt stays in the history."""
    receipt = await manual_flow.request_new_receipt(session, callback_data.order_id, call.from_user.id)
    if receipt is None:
        await call.answer("Новый чек уже запрошен или заказ уже обработан", show_alert=True)
        return
    await session.commit()
    order = await OrderRepository(session).get(callback_data.order_id)
    buyer = order.user.telegram_id
    # Put the buyer back into «waiting for a receipt» for this very order (button below works after restarts too)
    buyer_state = FSMContext(storage=fsm_storage, key=StorageKey(bot_id=call.bot.id, chat_id=buyer, user_id=buyer))
    await buyer_state.set_state(ReceiptFlow.waiting)
    await buyer_state.update_data(receipt_order_id=order.id)
    kb = InlineKeyboardBuilder()
    kb.button(text="📸 Отправить новый чек", callback_data=OrderCB(action="receipt", order_id=order.id))
    await notifier.send(buyer, f"🔄 <b>Нужен другой чек по заказу #{order.id}</b>\n\n"
                               "Администратор не смог проверить оплату по присланному чеку. "
                               "Отправьте, пожалуйста, другую фотографию, скриншот или PDF-документ.\n"
                               "Новый заказ создавать не нужно.", kb.as_markup())
    await call.answer("Покупатель получил запрос нового чека")
    await notifier.admins(f"🔄 Администратор <code>{call.from_user.id}</code> запросил другой чек "
                          f"по заказу #{order.id}.")


@router.callback_query(AdminOrderCB.filter(F.action == "receipts"))
async def receipts_history(call: CallbackQuery, callback_data: AdminOrderCB, session: AsyncSession,
                           notifier: Notifier) -> None:
    history = await ReceiptRepository(session).history(callback_data.order_id)
    if not history:
        await call.answer("По этому заказу чеков нет", show_alert=True)
        return
    lines = [f"🧾 <b>Чеки по заказу #{callback_data.order_id}</b> · всего {len(history)}"]
    for n, r in enumerate(history, 1):
        meta = r.file_name or ("фото" if r.kind == "photo" else r.mime_type or "документ")
        lines.append(f"{n}. {r.created_at:%d.%m.%Y %H:%M} UTC · {h(meta)} · {RECEIPT_LABELS[r.status]}"
                     + (f" · админ <code>{r.reviewed_by}</code>" if r.reviewed_by else ""))
    await call.answer()
    await notifier.send(call.from_user.id, "\n".join(lines))
    for n, r in enumerate(history, 1):
        await notifier.send_file(call.from_user.id, r.kind, r.file_id,
                                 f"Чек {n}/{len(history)} · заказ #{r.order_id} · {RECEIPT_LABELS[r.status]}")


MAX_REJECT_REASON = 300


@router.callback_query(AdminOrderCB.filter(F.action == "reject_reason"))
async def reject_reason_start(call: CallbackQuery, callback_data: AdminOrderCB, state: FSMContext,
                              session: AsyncSession) -> None:
    order = await OrderRepository(session).get(callback_data.order_id)
    if order is None or order.status not in (OrderStatus.PENDING_PAYMENT, OrderStatus.AWAITING_CONFIRMATION):
        await call.answer("Заказ уже обработан", show_alert=True)
        return
    await state.set_state(RejectFlow.reason)
    await state.update_data(order_id=order.id)
    kb = InlineKeyboardBuilder()
    kb.button(text="✖️ Отмена", callback_data=AdminOrderCB(action="view", order_id=order.id))
    await render(call, f"📝 Отклонение заказа #{order.id}\n\nНапишите причину — её увидит покупатель "
                       f"(до {MAX_REJECT_REASON} символов):", kb.as_markup())


@router.message(StateFilter(RejectFlow.reason), F.text)
async def reject_reason_apply(message: Message, state: FSMContext, session: AsyncSession, settings: Settings,
                              notifier: Notifier) -> None:
    reason = message.text.strip()
    if not reason or len(reason) > MAX_REJECT_REASON:
        await message.answer(f"❌ Причина должна быть от 1 до {MAX_REJECT_REASON} символов.")
        return
    order_id = (await state.get_data()).get("order_id")
    await state.clear()
    order = await OrderService(session, settings).reject_payment(order_id, message.from_user.id, reason)
    if order is None:
        await message.answer("Заказ уже обработан.")
        return
    await session.commit()
    await notifier.send(order.user.telegram_id,
                        f"❌ <b>Заказ #{order.id} отклонён.</b>\nПричина: {h(reason)}\n\n"
                        "Если у вас есть вопросы, напишите в поддержку.")
    await message.answer(order_card(order) + f"\n\n⛔ Заказ отклонён. Причина: {h(reason)}",
                         reply_markup=admin_order_actions(order))


@router.callback_query(AdminOrderCB.filter(F.action == "deliver"))
async def deliver_manual(call: CallbackQuery, callback_data: AdminOrderCB, session: AsyncSession,
                         settings: Settings, notifier: Notifier) -> None:
    order = await OrderService(session, settings).complete_manual(callback_data.order_id, call.from_user.id)
    if order is None:
        await call.answer("Заказ уже выполнен или не оплачен", show_alert=True)
        return
    await session.commit()
    if order.type == OrderType.STARS:
        done = f"⭐ {order.stars_amount} Stars зачислены на @{h(order.recipient_username)}."
    elif order.type == OrderType.GIFT:
        done = f"🎁 {h(order.gift_title or 'Подарок')} отправлен @{h(order.recipient_username)}."
    else:
        done = f"📱 {h(order.product.title) if order.product else 'Аккаунт'} передан."
    await notifier.send(order.user.telegram_id,
                        f"🎉 <b>Заказ #{order.id} выполнен!</b>\n{done}\nСпасибо за покупку!\n\n"
                        "Будем рады вашему отзыву 👇", review_prompt(order.id))
    await render(call, order_card(order) + "\n\n✅ Отмечено как выполненное.", admin_order_actions(order))
