from __future__ import annotations

import logging

from aiogram import F, Router
from aiogram.types import CallbackQuery
from aiogram.utils.keyboard import InlineKeyboardBuilder
from sqlalchemy.ext.asyncio import AsyncSession

from bot.keyboards.callbacks import AdminOrderCB, OrderCB
from bot.keyboards.main import back, order_actions, orders_list, payment_methods
from bot.ui import render
from config import Settings
from database.models import Order, OrderStatus, PaymentStatus, User
from database.repositories import OrderRepository
from services.notifications import Notifier
from services.orders.service import OrderService
from services.reviews import ReviewService
from services.payments import PaymentProviderError, PaymentRegistry
from services.payments.effects import handle_outcome
from services.payments.processing import apply_invoice_state
from utils.formatting import DIV, h, money, order_card, order_title
from utils.security import SecretBox

router = Router(name="orders")
log = logging.getLogger(__name__)
PER_PAGE = 8


async def show_payment_methods(call: CallbackQuery, order: Order, payments: PaymentRegistry) -> None:
    providers = payments.available()
    if not providers:
        await render(call, order_card(order) + "\n\n⚠️ Оплата временно недоступна. Обратитесь в поддержку.",
                     order_actions(order))
        return
    await render(call, order_card(order) + f"\n{DIV}\nВыберите способ оплаты:", payment_methods(order, providers))


@router.callback_query(OrderCB.filter(F.action == "list"))
async def orders_list_cb(call: CallbackQuery, callback_data: OrderCB, user: User, session: AsyncSession) -> None:
    page = max(callback_data.page, 0)
    orders, total = await OrderRepository(session).list_for_user(user.id, page * PER_PAGE, PER_PAGE)
    text = f"📦 <b>Мои заказы</b>\n{DIV}\n" + ("Выберите заказ для просмотра:" if total else
                                                 "У вас пока нет заказов. Загляните в 🛍 Магазин!")
    await render(call, text, orders_list(orders, total, page, PER_PAGE))


async def _own_order(callback_data: OrderCB, user: User, session: AsyncSession) -> Order | None:
    return await OrderRepository(session).get_for_user(callback_data.order_id, user.id)


@router.callback_query(OrderCB.filter(F.action == "view"))
async def order_view(call: CallbackQuery, callback_data: OrderCB, user: User, session: AsyncSession) -> None:
    order = await _own_order(callback_data, user, session)
    if order is None:
        await call.answer("Заказ не найден", show_alert=True)
        return
    payment = await OrderRepository(session).latest_payment(order.id)
    provider = payment.provider if payment and payment.status == PaymentStatus.PENDING else None
    can_review = await ReviewService(session).can_review(order)
    await render(call, order_card(order),
                 order_actions(order, payment.pay_url if provider else None, provider, can_review))


@router.callback_query(OrderCB.filter(F.action == "methods"))
async def order_methods(call: CallbackQuery, callback_data: OrderCB, user: User, session: AsyncSession,
                        payments: PaymentRegistry) -> None:
    order = await _own_order(callback_data, user, session)
    if order is None or order.status != OrderStatus.PENDING_PAYMENT:
        await call.answer("Заказ недоступен для оплаты", show_alert=True)
        return
    await show_payment_methods(call, order, payments)


@router.callback_query(OrderCB.filter(F.action == "pay"))
async def order_pay(call: CallbackQuery, callback_data: OrderCB, user: User, session: AsyncSession,
                    settings: Settings, payments: PaymentRegistry) -> None:
    order = await _own_order(callback_data, user, session)
    provider = payments.get(callback_data.provider)
    if order is None or provider is None or order.status != OrderStatus.PENDING_PAYMENT:
        await call.answer("Оплата недоступна", show_alert=True)
        return
    repo = OrderRepository(session)
    payment = await repo.latest_payment(order.id)
    if not (payment and payment.status == PaymentStatus.PENDING and payment.provider == provider.name):
        if payment and payment.status == PaymentStatus.PENDING:
            await repo.set_payment_status(payment.id, PaymentStatus.PENDING, PaymentStatus.EXPIRED)
        seconds = max(60, int((order.expires_at - order.created_at).total_seconds())) if order.expires_at else 1800
        try:
            invoice = await provider.create_invoice(order.id, order.total, settings.currency,
                                                    f"{settings.shop_name}: заказ #{order.id}", seconds,
                                                    customer_tg_id=user.telegram_id)
        except PaymentProviderError as e:
            log.error("invoice creation failed for order %s: %s", order.id, e)
            if e.problem_type == "/api/problems/client_id_already_taken":
                await call.answer("Счёт по этому заказу уже создан. Откройте заказ заново.", show_alert=True)
            else:
                await call.answer("Платёжная система недоступна. Попробуйте другой способ.", show_alert=True)
            return
        payment = await OrderService(session, settings).attach_payment(
            order, provider.name, invoice.external_id, invoice.pay_url,
            invoice.pay_asset, invoice.pay_amount, invoice.exchange_rate)
    text = order_card(order) + f"\n{DIV}\n"
    if provider.name == "manual":
        text += (f"💳 <b>Оплата по реквизитам</b>\n\n{h(settings.manual_payment_details)}\n\n"
                 f"Сумма: <b>{money(order.total, order.currency)}</b>\n"
                 f"Комментарий к платежу: <code>{h(payment.external_id)}</code>\n\n"
                 "После перевода нажмите «✅ Я оплатил» — администратор проверит платёж.")
    else:
        text += (f"🚀 <b>Оплата через xRocket</b>\n\n"
                 f"Цена заказа: <b>{money(order.total)}</b>\n"
                 f"К оплате: <b>{payment.pay_amount} {h(payment.pay_asset or '')}</b>\n"
                 f"Курс xRocket: 1 {h(payment.pay_asset or '')} = {format((payment.exchange_rate or 0).normalize(), 'f')} ₸\n\n"
                 "Нажмите «Перейти к оплате», оплатите счёт в @xRocket и вернитесь сюда. "
                 "Оплата подтверждается автоматически.")
    await render(call, text, order_actions(order, payment.pay_url, provider.name))


@router.callback_query(OrderCB.filter(F.action == "paid"))
async def order_paid(call: CallbackQuery, callback_data: OrderCB, user: User, session: AsyncSession,
                     settings: Settings, notifier: Notifier) -> None:
    order = await _own_order(callback_data, user, session)
    if order is None:
        await call.answer("Заказ не найден", show_alert=True)
        return
    payment = await OrderRepository(session).latest_payment(order.id)
    if payment is None or payment.provider != "manual" or payment.status != PaymentStatus.PENDING:
        await call.answer("Сначала выберите способ оплаты", show_alert=True)
        return
    if not await OrderService(session, settings).report_manual_payment(order):
        await call.answer("Статус заказа уже обновлён", show_alert=True)
        return
    await session.commit()
    kb = InlineKeyboardBuilder()
    kb.button(text="✅ Подтвердить", callback_data=AdminOrderCB(action="confirm", order_id=order.id))
    kb.button(text="⛔ Отклонить", callback_data=AdminOrderCB(action="reject", order_id=order.id))
    kb.adjust(2)
    await notifier.admins(
        f"💳 <b>Новый платёж на проверку · #{order.id}</b>\n{DIV}\n{order_title(order)}\n"
        f"Покупатель: <code>{user.telegram_id}</code> {('@' + h(user.username)) if user.username else ''}\n"
        f"Сумма: <b>{money(order.total, order.currency)}</b>\nКомментарий: <code>{h(payment.external_id)}</code>",
        kb.as_markup())
    await render(call, order_card(order) + "\n\n🔎 Платёж отправлен на проверку. Мы уведомим вас о результате.",
                 order_actions(order))


@router.callback_query(OrderCB.filter(F.action == "check"))
async def order_check(call: CallbackQuery, callback_data: OrderCB, user: User, session: AsyncSession,
                      settings: Settings, payments: PaymentRegistry, notifier: Notifier, box: SecretBox) -> None:
    order = await _own_order(callback_data, user, session)
    if order is None:
        await call.answer("Заказ не найден", show_alert=True)
        return
    payment = await OrderRepository(session).latest_payment(order.id)
    provider = payments.get(payment.provider) if payment else None
    if payment is None or provider is None or payment.status != PaymentStatus.PENDING:
        await call.answer("Нет ожидающего платежа", show_alert=True)
        return
    if not provider.automatic:
        await call.answer("Этот платёж подтверждает администратор", show_alert=True)
        return
    try:
        state = await provider.get_invoice(payment.external_id)
    except PaymentProviderError:
        await call.answer("Не удалось проверить оплату, попробуйте позже", show_alert=True)
        return
    outcome = await apply_invoice_state(session, settings, payment, state)
    await session.commit()
    await handle_outcome(outcome, notifier, box, settings)
    if outcome.kind == "noop" and state.status == "active":
        await call.answer("⏳ Оплата пока не поступила", show_alert=True)
        return
    session.expire_all()
    order = await _own_order(callback_data, user, session)
    await render(call, order_card(order), order_actions(order))


@router.callback_query(OrderCB.filter(F.action == "cancel"))
async def order_cancel(call: CallbackQuery, callback_data: OrderCB, user: User, session: AsyncSession,
                       settings: Settings, payments: PaymentRegistry) -> None:
    payment = await OrderRepository(session).latest_payment(callback_data.order_id)
    if not await OrderService(session, settings).cancel_by_user(callback_data.order_id, user):
        await call.answer("Этот заказ нельзя отменить", show_alert=True)
        return
    await session.commit()
    provider = payments.get(payment.provider) if payment else None
    if provider is not None and provider.automatic:
        try:  # close the invoice so it cannot be paid after cancellation
            await provider.cancel_invoice(payment.external_id)
        except PaymentProviderError as e:
            log.warning("could not cancel invoice for order %s: %s", callback_data.order_id, e)
    await render(call, f"✖️ Заказ #{callback_data.order_id} отменён.", back("home", "‹ Главное меню"))
