from __future__ import annotations

import uuid
from decimal import Decimal

from aiogram import F, Router
from aiogram.filters import StateFilter
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, Message
from sqlalchemy.ext.asyncio import AsyncSession

from bot.handlers.orders import show_payment_methods
from bot.keyboards.callbacks import MenuCB, StarsCB
from bot.keyboards.main import back, confirm_kb, stars_packs, stars_recipient
from bot.states import StarsFlow
from bot.ui import render
from config import Settings
from database.models import User
from services.orders.service import OrderError, OrderService
from utils.formatting import DIV, h, money
from utils.validators import parse_positive_int, parse_username

router = Router(name="stars")


@router.callback_query(MenuCB.filter(F.section == "stars"))
async def stars_home(call: CallbackQuery, state: FSMContext, settings: Settings) -> None:
    await state.clear()
    text = (
        f"⭐ <b>Telegram Stars</b>\n{DIV}\n"
        "Звёзды зачисляются на любой аккаунт через официальный сервис <b>Fragment</b>.\n\n"
        f"💰 Курс: <b>{money(settings.star_price, settings.currency)}</b> за 1 ⭐\n"
        f"📏 Минимум: {settings.stars_min} · максимум: {settings.stars_max:,}\n\n".replace(",", " ")
        + "Выберите пакет или укажите своё количество:"
    )
    await render(call, text, stars_packs())


async def _ask_recipient(event, state: FSMContext, stars: int, user: User, settings: Settings) -> None:
    await state.update_data(stars=stars)
    await state.set_state(StarsFlow.recipient)
    price = (settings.star_price * stars).quantize(Decimal("0.01"))
    text = (
        f"⭐ <b>{stars:,} Stars</b> · {money(price, settings.currency)}\n{DIV}\n".replace(",", " ")
        + "Отправьте <b>username получателя</b> (например, <code>@durov</code>):"
    )
    await render(event, text, stars_recipient(user.username))


@router.callback_query(StarsCB.filter(F.action == "pack"))
async def stars_pack(call: CallbackQuery, callback_data: StarsCB, state: FSMContext, user: User,
                     settings: Settings) -> None:
    stars = callback_data.value
    if not settings.stars_min <= stars <= settings.stars_max:
        await call.answer("Пакет недоступен", show_alert=True)
        return
    await _ask_recipient(call, state, stars, user, settings)


@router.callback_query(StarsCB.filter(F.action == "custom"))
async def stars_custom(call: CallbackQuery, state: FSMContext, settings: Settings) -> None:
    await state.set_state(StarsFlow.custom_amount)
    await render(call, f"✏️ Введите количество звёзд от <b>{settings.stars_min}</b> до <b>{settings.stars_max}</b>:",
                 back("stars"))


@router.message(StateFilter(StarsFlow.custom_amount), F.text)
async def stars_custom_value(message: Message, state: FSMContext, user: User, settings: Settings) -> None:
    stars = parse_positive_int(message.text, settings.stars_min, settings.stars_max)
    if stars is None:
        await message.answer(f"❌ Введите целое число от {settings.stars_min} до {settings.stars_max}.",
                             reply_markup=back("stars"))
        return
    await _ask_recipient(message, state, stars, user, settings)


async def _show_confirm(event, state: FSMContext, recipient: str, user: User, session: AsyncSession,
                        settings: Settings) -> None:
    data = await state.get_data()
    stars = data.get("stars")
    if not stars:
        await render(event, "Сессия устарела. Начните заново.", back("stars"))
        await state.clear()
        return
    svc = OrderService(session, settings)
    q = await svc.quote(user, svc.stars_price(stars))
    await state.update_data(recipient=recipient, nonce=uuid.uuid4().hex)
    await state.set_state(StarsFlow.confirm)
    lines = [
        f"🧾 <b>Подтверждение заказа</b>\n{DIV}",
        f"⭐ Количество: <b>{stars:,}</b>".replace(",", " "),
        f"👤 Получатель: <b>@{h(recipient)}</b>",
        f"💵 Стоимость: {money(q.amount, settings.currency)}",
    ]
    if q.promocode:
        lines.append(f"🎁 Промокод {h(q.promocode.code)}: −{money(q.discount, settings.currency)}")
    lines += [f"{DIV}\n💳 <b>Итого: {money(q.total, settings.currency)}</b>",
              "\n⚠️ Проверьте username — звёзды нельзя вернуть после отправки."]
    await render(event, "\n".join(lines), confirm_kb(StarsCB(action="confirm"), "stars"))


@router.callback_query(StateFilter(StarsFlow.recipient), StarsCB.filter(F.action == "self"))
async def stars_self(call: CallbackQuery, state: FSMContext, user: User, session: AsyncSession,
                     settings: Settings) -> None:
    username = parse_username(user.username or "")
    if not username:
        await call.answer("У вас не задан username", show_alert=True)
        return
    await _show_confirm(call, state, username, user, session, settings)


@router.message(StateFilter(StarsFlow.recipient), F.text)
async def stars_recipient_entered(message: Message, state: FSMContext, user: User, session: AsyncSession,
                                  settings: Settings) -> None:
    username = parse_username(message.text)
    if not username:
        await message.answer("❌ Некорректный username. Допустимы латиница, цифры и «_», 5–32 символа.\n"
                             "Пример: <code>@durov</code>", reply_markup=back("stars"))
        return
    await _show_confirm(message, state, username, user, session, settings)


@router.callback_query(StateFilter(StarsFlow.confirm), StarsCB.filter(F.action == "confirm"))
async def stars_confirm(call: CallbackQuery, state: FSMContext, user: User, session: AsyncSession,
                        settings: Settings, payments) -> None:
    data = await state.get_data()
    try:
        order = await OrderService(session, settings).create_stars_order(
            user, int(data["stars"]), data["recipient"], f"stars:{user.id}:{data['nonce']}")
    except (OrderError, KeyError) as e:
        await render(call, f"❌ {h(str(e)) if isinstance(e, OrderError) else 'Сессия устарела.'}", back("stars"))
        await state.clear()
        return
    await state.clear()
    await show_payment_methods(call, order, payments, session, settings)


@router.callback_query(StarsCB.filter(F.action == "confirm"))
async def stars_confirm_stale(call: CallbackQuery) -> None:
    await call.answer("Этот заказ уже оформлен или устарел. Откройте «Мои заказы».", show_alert=True)
