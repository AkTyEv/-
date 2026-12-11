from __future__ import annotations

import logging

from aiogram import F, Router
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery
from sqlalchemy.ext.asyncio import AsyncSession

from bot.keyboards.callbacks import OrderCB
from bot.keyboards.main import back, order_actions, orders_list, payment_methods
from bot.states import ReceiptFlow
from bot.ui import render
from config import Settings
from database.models import Order, OrderStatus, OrderType, PaymentStatus, User
from database.repositories import OrderRepository
from services.notifications import Notifier
from services.orders.service import OrderService
from services.payments import PaymentProviderError, PaymentRegistry, manual_flow
from services.payments.checkout import CheckoutError, refresh_payment, start_payment
from services.payments.effects import handle_outcome
from services.reviews import ReviewService
from utils.formatting import DIV, h, money, order_card, plain_decimal
from utils.security import SecretBox

router = Router(name="orders")
log = logging.getLogger(__name__)
PER_PAGE = 8


async def show_payment_methods(call: CallbackQuery, order: Order, payments: PaymentRegistry,
                               session: AsyncSession, settings: Settings) -> None:
    providers = await payments.offered(session, settings)
    if order.type == OrderType.GIFT:      # gifts are paid only by bank transfer (KZT)
        providers = [p for p in providers if p.name == "manual"]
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
                        payments: PaymentRegistry, settings: Settings) -> None:
    order = await _own_order(callback_data, user, session)
    if order is None or order.status != OrderStatus.PENDING_PAYMENT:
        await call.answer("Заказ недоступен для оплаты", show_alert=True)
        return
    await show_payment_methods(call, order, payments, session, settings)


@router.callback_query(OrderCB.filter(F.action == "pay"))
async def order_pay(call: CallbackQuery, callback_data: OrderCB, user: User, session: AsyncSession,
                    settings: Settings, payments: PaymentRegistry) -> None:
    order = await _own_order(callback_data, user, session)
    provider = payments.get(callback_data.provider)
    offered = {p.name for p in await payments.offered(session, settings)}
    if order is not None and order.type == OrderType.GIFT:
        offered &= {"manual"}
    if order is None or provider is None or provider.name not in offered \
            or order.status != OrderStatus.PENDING_PAYMENT:
        await call.answer("Оплата недоступна", show_alert=True)
        return
    try:
        payment = await start_payment(session, settings, provider, order, user.telegram_id)
    except CheckoutError as e:
        await call.answer(str(e), show_alert=True)
        return
    text = order_card(order) + f"\n{DIV}\n"
    if provider.name == "manual":
        cfg = await manual_flow.get_config(session, settings)
        text += (f"💳 <b>Перевод по реквизитам (KZT)</b>\n\n{h(cfg.details)}\n\n"
                 f"Сумма: <b>{money(order.total, order.currency)}</b>\n"
                 f"Назначение платежа: <code>{h(manual_flow.payment_purpose(payment))}</code>\n\n"
                 "После перевода нажмите «✅ Я оплатил» — администратор проверит поступление.")
    else:
        text += (f"🚀 <b>Оплата через xRocket</b>\n\n"
                 f"Цена заказа: <b>{money(order.total)}</b>\n"
                 f"К оплате: <b>{plain_decimal(payment.pay_amount)} {h(payment.pay_asset or '')}</b>\n"
                 f"Курс xRocket: 1 {h(payment.pay_asset or '')} = {format((payment.exchange_rate or 0).normalize(), 'f')} ₸\n\n"
                 "Нажмите «Перейти к оплате», оплатите счёт в @xRocket и вернитесь сюда. "
                 "Оплата подтверждается автоматически.")
    await render(call, text, order_actions(order, payment.pay_url, provider.name))


RECEIPT_PROMPT = ("📸 <b>Пожалуйста, отправьте чек об оплате.</b>\n\n"
                  "Можно отправить фотографию, скриншот или PDF-документ.\n\n"
                  "После получения чека он будет передан администратору на проверку.")


def receipt_wait_kb(order_id: int):
    from aiogram.utils.keyboard import InlineKeyboardBuilder
    kb = InlineKeyboardBuilder()
    kb.button(text="❌ Отменить отправку чека", callback_data=OrderCB(action="receipt_cancel", order_id=order_id))
    return kb.as_markup()


@router.callback_query(OrderCB.filter(F.action.in_({"paid", "receipt"})))
async def order_paid(call: CallbackQuery, callback_data: OrderCB, user: User, session: AsyncSession,
                     state: FSMContext) -> None:
    """«✅ Я оплатил» (or «📸 Отправить новый чек»): ask for a receipt. The order status is NOT changed here."""
    order = await _own_order(callback_data, user, session)
    if order is None:
        await call.answer("Заказ не найден", show_alert=True)
        return
    try:
        await manual_flow.start_receipt(session, order, user.telegram_id)
    except manual_flow.ManualPaymentError as e:
        await call.answer(str(e), show_alert=True)
        return
    await state.set_state(ReceiptFlow.waiting)
    await state.update_data(receipt_order_id=order.id)
    await render(call, f"Заказ #{order.id} · {money(order.total, order.currency)}\n{DIV}\n" + RECEIPT_PROMPT,
                 receipt_wait_kb(order.id))


@router.callback_query(OrderCB.filter(F.action == "receipt_cancel"))
async def receipt_cancel(call: CallbackQuery, callback_data: OrderCB, user: User, session: AsyncSession,
                         state: FSMContext) -> None:
    if await state.get_state() == ReceiptFlow.waiting.state:
        await state.clear()
    order = await _own_order(callback_data, user, session)
    if order is None:
        await call.answer("Заказ не найден", show_alert=True)
        return
    payment = await OrderRepository(session).latest_payment(order.id)
    provider = payment.provider if payment and payment.status == PaymentStatus.PENDING else None
    await render(call, order_card(order) + "\n\nОтправка чека отменена. Когда будете готовы, нажмите «✅ Я оплатил».",
                 order_actions(order, None, provider))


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
    try:
        outcome, provider_status = await refresh_payment(session, settings, provider, payment)
    except CheckoutError as e:
        await call.answer(str(e), show_alert=True)
        return
    await session.commit()
    await handle_outcome(outcome, notifier, box, settings)
    if outcome.kind == "noop" and provider_status == "active":
        await call.answer("⏳ Оплата пока не поступила", show_alert=True)
        return
    order_id = order.id
    session.expire_all()
    order = await OrderRepository(session).get(order_id)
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
