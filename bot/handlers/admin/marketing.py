from __future__ import annotations

from aiogram import F, Router
from aiogram.filters import StateFilter
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, Message
from sqlalchemy.ext.asyncio import AsyncSession

from bot.keyboards.admin import admin_back, admin_promos
from bot.keyboards.callbacks import AdminCB
from bot.states import NewPromo
from bot.ui import render
from database.models import utcnow
from database.repositories import LogRepository, PromocodeRepository
from utils.formatting import DIV, h
from utils.validators import parse_days, parse_positive_int, parse_promo_code

router = Router(name="admin_marketing")


@router.callback_query(AdminCB.filter(F.section == "promos"))
async def promos(call: CallbackQuery, state: FSMContext, session: AsyncSession) -> None:
    await state.clear()
    items = await PromocodeRepository(session).list()
    rows = [f"{'🟢' if p.is_active else '⚪'} <code>{h(p.code)}</code> −{p.discount_percent}% · "
            f"{p.used_count}/{p.max_uses or '∞'}" + (f" · до {p.expires_at:%d.%m.%Y}" if p.expires_at else "")
            for p in items]
    await render(call, f"🎁 <b>Промокоды</b>\n{DIV}\n" + ("\n".join(rows) or "Пока нет промокодов"), admin_promos(items))


@router.callback_query(AdminCB.filter(F.section == "promo_off"))
async def promo_off(call: CallbackQuery, callback_data: AdminCB, state: FSMContext, session: AsyncSession) -> None:
    await PromocodeRepository(session).deactivate(callback_data.item_id)
    await LogRepository(session).add("promo_disabled", call.from_user.id, str(callback_data.item_id))
    await session.flush()
    session.expire_all()
    await promos(call, state, session)


@router.callback_query(AdminCB.filter(F.section == "promo_new"))
async def promo_new(call: CallbackQuery, state: FSMContext) -> None:
    await state.set_state(NewPromo.code)
    await render(call, "🎁 Введите код промокода (латиница/цифры, 3–32 символа):", admin_back("promos"))


@router.message(StateFilter(NewPromo.code), F.text)
async def promo_code(message: Message, state: FSMContext, session: AsyncSession) -> None:
    code = parse_promo_code(message.text)
    if not code:
        await message.answer("❌ Некорректный код.")
        return
    if await PromocodeRepository(session).get_by_code(code):
        await message.answer("❌ Такой код уже существует.")
        return
    await state.update_data(code=code)
    await state.set_state(NewPromo.discount)
    await message.answer("Скидка в процентах (1–90):", reply_markup=admin_back("promos"))


@router.message(StateFilter(NewPromo.discount), F.text)
async def promo_discount(message: Message, state: FSMContext) -> None:
    val = parse_positive_int(message.text, 1, 90)
    if val is None:
        await message.answer("❌ Введите число от 1 до 90.")
        return
    await state.update_data(discount=val)
    await state.set_state(NewPromo.max_uses)
    await message.answer("Максимум использований (0 — без ограничений):", reply_markup=admin_back("promos"))


@router.message(StateFilter(NewPromo.max_uses), F.text)
async def promo_uses(message: Message, state: FSMContext) -> None:
    val = parse_positive_int(message.text, 0, 1_000_000)
    if val is None:
        await message.answer("❌ Введите число ≥ 0.")
        return
    await state.update_data(max_uses=val)
    await state.set_state(NewPromo.days)
    await message.answer("Срок действия в днях (0 — бессрочно):", reply_markup=admin_back("promos"))


@router.message(StateFilter(NewPromo.days), F.text)
async def promo_days(message: Message, state: FSMContext, session: AsyncSession) -> None:
    days = parse_days(message.text)
    if days is None:
        await message.answer("❌ Введите число дней от 0 до 3650.")
        return
    d = await state.get_data()
    await state.clear()
    expires = utcnow() + days if days.days else None
    promo = await PromocodeRepository(session).create(d["code"], d["discount"], d["max_uses"], expires)
    await LogRepository(session).add("promo_created", message.from_user.id,
                                     f"{promo.code} -{promo.discount_percent}% uses={promo.max_uses}")
    await message.answer(f"✅ Промокод <code>{h(promo.code)}</code> создан.", reply_markup=admin_back("promos"))
