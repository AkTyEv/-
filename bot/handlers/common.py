from __future__ import annotations

from aiogram import F, Router
from aiogram.filters import Command, CommandStart, StateFilter
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, Message
from sqlalchemy.ext.asyncio import AsyncSession

from bot.keyboards.callbacks import MenuCB
from bot.keyboards.main import back, main_menu, promo_menu, shop_menu, support_kb
from bot.states import PromoFlow
from bot.ui import render
from config import Settings
from database.models import User
from database.repositories import LogRepository, OrderRepository, PromocodeRepository
from services.orders.service import promo_is_valid
from utils.formatting import DIV, h, money
from utils.validators import parse_promo_code

router = Router(name="common")


def _miniapp(settings: Settings) -> str:
    return settings.miniapp_url if settings.miniapp_enabled else ""


def welcome(settings: Settings, user: User) -> str:
    name = h(user.first_name or user.username or "друг")
    return (
        f"💎 <b>Добро пожаловать в {h(settings.shop_name)}!</b>\n{DIV}\n"
        f"Привет, {name}! Здесь можно быстро и безопасно купить:\n\n"
        "⭐ <b>Telegram Stars</b> — доставка через официальный Fragment\n"
        "📱 <b>Telegram Accounts</b> — проверенные аккаунты разных стран\n\n"
        "🔒 Безопасные платежи · ⚡ Быстрая выдача · 💬 Поддержка\n\n"
        "Выберите раздел 👇"
    )


@router.message(CommandStart())
async def cmd_start(message: Message, state: FSMContext, user: User, settings: Settings) -> None:
    await state.clear()
    await message.answer(welcome(settings, user), reply_markup=main_menu(message.from_user.id in settings.admin_ids, _miniapp(settings)))


@router.message(Command("menu"))
@router.message(Command("cancel"))
async def cmd_menu(message: Message, state: FSMContext, user: User, settings: Settings) -> None:
    await state.clear()
    await message.answer(welcome(settings, user), reply_markup=main_menu(message.from_user.id in settings.admin_ids, _miniapp(settings)))


@router.callback_query(MenuCB.filter(F.section == "home"))
async def cb_home(call: CallbackQuery, state: FSMContext, user: User, settings: Settings) -> None:
    await state.clear()
    await render(call, welcome(settings, user), main_menu(call.from_user.id in settings.admin_ids, _miniapp(settings)))


@router.callback_query(MenuCB.filter(F.section == "shop"))
async def cb_shop(call: CallbackQuery, state: FSMContext) -> None:
    await state.clear()
    await render(call, f"🛍 <b>Магазин</b>\n{DIV}\nВыберите категорию товаров:", shop_menu())


@router.callback_query(MenuCB.filter(F.section == "profile"))
async def cb_profile(call: CallbackQuery, user: User, session: AsyncSession, settings: Settings) -> None:
    orders, total = await OrderRepository(session).list_for_user(user.id, limit=1000)
    done = [o for o in orders if o.status.value in ("completed", "paid")]
    spent = sum((o.total for o in done), start=0)
    promo = user.active_promocode
    text = (
        f"👤 <b>Профиль</b>\n{DIV}\n"
        f"🆔 ID: <code>{user.telegram_id}</code>\n"
        f"👤 Username: {'@' + h(user.username) if user.username else '—'}\n"
        f"🗓 С нами с: {user.created_at:%d.%m.%Y}\n{DIV}\n"
        f"📦 Заказов: <b>{total}</b> · выполнено: <b>{len(done)}</b>\n"
        f"💰 Потрачено: <b>{money(spent, settings.currency)}</b>\n"
        f"🎁 Активный промокод: {('<code>' + h(promo.code) + '</code> −' + str(promo.discount_percent) + '%') if promo else '—'}"
    )
    await render(call, text, back())


@router.callback_query(MenuCB.filter(F.section == "support"))
async def cb_support(call: CallbackQuery, settings: Settings) -> None:
    text = (
        f"💬 <b>Поддержка</b>\n{DIV}\n"
        "Мы на связи и поможем с любым вопросом по заказу.\n\n"
        "При обращении укажите номер заказа — так мы ответим быстрее."
    )
    await render(call, text, support_kb(settings.support_username))


@router.callback_query(MenuCB.filter(F.section == "promo"))
async def cb_promo(call: CallbackQuery, state: FSMContext, user: User) -> None:
    await state.clear()
    promo = user.active_promocode
    active = (f"\n✅ Активен: <code>{h(promo.code)}</code> — скидка <b>{promo.discount_percent}%</b> на следующий заказ"
              if promo else "\nАктивного промокода нет.")
    await render(call, f"🎁 <b>Промокоды</b>\n{DIV}\nПромокод даёт скидку на следующий заказ.{active}",
                 promo_menu(bool(promo)))


@router.callback_query(MenuCB.filter(F.section == "promo_enter"))
async def cb_promo_enter(call: CallbackQuery, state: FSMContext) -> None:
    await state.set_state(PromoFlow.code)
    await render(call, "✏️ Отправьте промокод сообщением:", back("promo"))


@router.callback_query(MenuCB.filter(F.section == "promo_clear"))
async def cb_promo_clear(call: CallbackQuery, user: User) -> None:
    user.active_promocode_id = None
    user.active_promocode = None
    await render(call, "🗑 Промокод убран.", promo_menu(False))


@router.message(StateFilter(PromoFlow.code), F.text)
async def promo_entered(message: Message, state: FSMContext, user: User, session: AsyncSession) -> None:
    code = parse_promo_code(message.text)
    repo = PromocodeRepository(session)
    promo = await repo.get_by_code(code) if code else None
    if not promo_is_valid(promo):
        await message.answer("❌ Промокод не найден или недействителен. Попробуйте ещё раз:", reply_markup=back("promo"))
        return
    if await repo.used_by(promo.id, user.id):
        await message.answer("❌ Вы уже использовали этот промокод.", reply_markup=back("promo"))
        return
    user.active_promocode_id = promo.id
    await LogRepository(session).add("promo_activated", user.telegram_id, promo.code)
    await state.clear()
    await message.answer(f"🎉 Промокод <code>{h(promo.code)}</code> активирован!\n"
                         f"Скидка <b>{promo.discount_percent}%</b> применится к следующему заказу.",
                         reply_markup=back("home", "‹ Главное меню"))


@router.message(StateFilter(PromoFlow.code))
async def promo_bad(message: Message) -> None:
    await message.answer("Отправьте промокод текстом.")
