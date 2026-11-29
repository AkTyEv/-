from __future__ import annotations

from aiogram import F, Router
from aiogram.types import CallbackQuery
from sqlalchemy.ext.asyncio import AsyncSession

from bot.keyboards.admin import admin_order_actions, admin_orders
from bot.keyboards.callbacks import AdminCB, AdminOrderCB
from bot.keyboards.reviews import review_prompt
from bot.ui import render
from config import Settings
from database.models import OrderStatus, OrderType
from database.repositories import OrderRepository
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
    else:
        done = f"📱 {h(order.product.title) if order.product else 'Аккаунт'} передан."
    await notifier.send(order.user.telegram_id,
                        f"🎉 <b>Заказ #{order.id} выполнен!</b>\n{done}\nСпасибо за покупку!\n\n"
                        "Будем рады вашему отзыву 👇", review_prompt(order.id))
    await render(call, order_card(order) + "\n\n✅ Отмечено как выполненное.", admin_order_actions(order))
