"""«🎁 Telegram-подарки»: catalog and ordering. Payment: the existing bank transfer (KZT) flow.
Gifts are sent to the recipient MANUALLY by an admin after the payment is confirmed."""
from __future__ import annotations

import uuid
from decimal import Decimal

from aiogram import F, Router
from aiogram.filters import StateFilter
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, InlineKeyboardMarkup, Message
from aiogram.utils.keyboard import InlineKeyboardBuilder
from sqlalchemy.ext.asyncio import AsyncSession

from bot.handlers.orders import show_payment_methods
from bot.keyboards.callbacks import GiftCB, MenuCB
from bot.keyboards.main import back, to_shop_button
from bot.states import GiftFlow
from bot.ui import render
from config import Settings
from database.models import User
from database.repositories import GiftRepository
from services.orders.service import OrderError, OrderService
from services.payments import PaymentRegistry
from utils.formatting import DIV, gift_line, h, money
from utils.validators import parse_username

router = Router(name="gifts")


def _catalog_kb(gifts) -> InlineKeyboardMarkup:
    kb = InlineKeyboardBuilder()
    for g in gifts:
        kb.button(text=gift_line(g), callback_data=GiftCB(action="view", gift_id=g.id))
    to_shop_button(kb)
    kb.adjust(1)
    return kb.as_markup()


async def _active_gift(session: AsyncSession, gift_id: int):
    gift = await GiftRepository(session).get(gift_id)
    return gift if gift is not None and gift.is_active else None


@router.callback_query(MenuCB.filter(F.section == "gifts"))
@router.callback_query(GiftCB.filter(F.action == "list"))
async def gifts_home(call: CallbackQuery, state: FSMContext, session: AsyncSession) -> None:
    await state.clear()
    gifts = await GiftRepository(session).list(only_active=True)
    text = (f"🎁 <b>Telegram-подарки</b>\n{DIV}\n"
            "Выберите подарок — мы отправим его получателю в Telegram после подтверждения оплаты.\n"
            "Оплата переводом в тенге (₸).")
    if not gifts:
        text += "\n\nСейчас подарков нет в наличии."
    await render(call, text, _catalog_kb(gifts))


@router.callback_query(GiftCB.filter(F.action == "view"))
async def gift_view(call: CallbackQuery, callback_data: GiftCB, state: FSMContext, session: AsyncSession) -> None:
    await state.clear()
    gift = await _active_gift(session, callback_data.gift_id)
    if gift is None:
        await call.answer("Этот подарок сейчас недоступен", show_alert=True)
        return
    kb = InlineKeyboardBuilder()
    kb.button(text="🎁 Выбрать этот подарок", callback_data=GiftCB(action="pick", gift_id=gift.id))
    kb.button(text="‹ К подаркам", callback_data=GiftCB(action="list"))
    kb.adjust(1)
    await render(call, f"{h(gift.emoji)} <b>{h(gift.title)}</b>\n{DIV}\n"
                       f"⭐ Stars: <b>{gift.stars}</b>\n💰 Цена: <b>{money(gift.price)}</b>\n\n"
                       "Подарок отправляется вручную после подтверждения оплаты.", kb.as_markup())


def _recipient_kb(gift_id: int, own_username: str | None) -> InlineKeyboardMarkup:
    kb = InlineKeyboardBuilder()
    if own_username:
        kb.button(text=f"🙋 Себе (@{own_username})", callback_data=GiftCB(action="self", gift_id=gift_id))
    kb.button(text="‹ Назад", callback_data=GiftCB(action="view", gift_id=gift_id))
    kb.adjust(1)
    return kb.as_markup()


@router.callback_query(GiftCB.filter(F.action == "pick"))
async def gift_pick(call: CallbackQuery, callback_data: GiftCB, state: FSMContext, user: User,
                    session: AsyncSession) -> None:
    gift = await _active_gift(session, callback_data.gift_id)
    if gift is None:
        await call.answer("Этот подарок сейчас недоступен", show_alert=True)
        return
    await state.set_state(GiftFlow.recipient)
    await state.update_data(gift_id=gift.id)
    await render(call, f"{h(gift.label)} · {gift.stars} Stars · {money(gift.price)}\n{DIV}\n"
                       "Отправьте <b>username получателя</b> в Telegram (например, <code>@durov</code>):",
                 _recipient_kb(gift.id, parse_username(user.username or "")))


async def _show_confirm(event, state: FSMContext, recipient: str, user: User, session: AsyncSession,
                        settings: Settings) -> None:
    gift_id = (await state.get_data()).get("gift_id")
    gift = await _active_gift(session, gift_id) if gift_id else None
    if gift is None:
        await state.clear()
        await render(event, "❌ Этот подарок сейчас недоступен.", back("gifts", "‹ К подаркам"))
        return
    q = await OrderService(session, settings).quote(user, gift.price)
    await state.update_data(recipient=recipient, nonce=uuid.uuid4().hex, price=str(gift.price))
    await state.set_state(GiftFlow.confirm)
    lines = [f"🧾 <b>Проверьте заказ</b>\n{DIV}",
             f"Подарок: <b>{h(gift.label)}</b>",
             f"⭐ Stars: <b>{gift.stars}</b>",
             f"👤 Получатель: <b>@{h(recipient)}</b>",
             f"💵 Цена: {money(q.amount)}"]
    if q.promocode:
        lines.append(f"🎁 Промокод {h(q.promocode.code)}: −{money(q.discount)}")
    lines += [f"{DIV}\n💳 <b>Итого: {money(q.total)}</b>",
              "\nОплата — переводом по реквизитам (KZT). Подарок отправим вручную после подтверждения оплаты.",
              "⚠️ Проверьте username получателя."]
    kb = InlineKeyboardBuilder()
    kb.button(text="✅ Оформить заказ", callback_data=GiftCB(action="confirm", gift_id=gift.id))
    kb.button(text="✖️ Отмена", callback_data=GiftCB(action="list"))
    kb.adjust(1)
    await render(event, "\n".join(lines), kb.as_markup())


@router.callback_query(StateFilter(GiftFlow.recipient), GiftCB.filter(F.action == "self"))
async def gift_self(call: CallbackQuery, state: FSMContext, user: User, session: AsyncSession,
                    settings: Settings) -> None:
    username = parse_username(user.username or "")
    if not username:
        await call.answer("У вас не задан username", show_alert=True)
        return
    await _show_confirm(call, state, username, user, session, settings)


@router.message(StateFilter(GiftFlow.recipient), F.text)
async def gift_recipient(message: Message, state: FSMContext, user: User, session: AsyncSession,
                         settings: Settings) -> None:
    username = parse_username(message.text)
    if not username:
        gift_id = (await state.get_data()).get("gift_id", 0)
        await message.answer("❌ Некорректный username. Допустимы латиница, цифры и «_», 5–32 символа, "
                             "начинается с буквы. Пример: <code>@durov</code>",
                             reply_markup=_recipient_kb(gift_id, None))
        return
    await _show_confirm(message, state, username, user, session, settings)


@router.message(StateFilter(GiftFlow.recipient))
async def gift_recipient_not_text(message: Message) -> None:
    await message.answer("Отправьте username получателя текстом, например <code>@durov</code>.")


@router.callback_query(StateFilter(GiftFlow.confirm), GiftCB.filter(F.action == "confirm"))
async def gift_confirm(call: CallbackQuery, callback_data: GiftCB, state: FSMContext, user: User,
                       session: AsyncSession, settings: Settings, payments: PaymentRegistry) -> None:
    data = await state.get_data()
    if data.get("gift_id") != callback_data.gift_id or not data.get("recipient") or not data.get("nonce"):
        await call.answer("Сессия устарела, начните заново", show_alert=True)
        return
    try:
        order = await OrderService(session, settings).create_gift_order(
            user, callback_data.gift_id, data["recipient"], f"gift:{user.id}:{data['nonce']}",
            expected_price=Decimal(data["price"]))
    except OrderError as e:
        await state.clear()
        await render(call, f"❌ {h(str(e))}", back("gifts", "‹ К подаркам"))
        return
    await state.clear()
    await show_payment_methods(call, order, payments, session, settings)


@router.callback_query(GiftCB.filter(F.action.in_({"confirm", "self"})))
async def gift_stale(call: CallbackQuery) -> None:
    await call.answer("Этот заказ уже оформлен или устарел. Откройте «Мои заказы».", show_alert=True)
