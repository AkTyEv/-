from __future__ import annotations

from aiogram import F, Router
from aiogram.filters import Command
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, Message
from sqlalchemy.ext.asyncio import AsyncSession

from bot.keyboards.admin import admin_back, admin_menu
from bot.keyboards.callbacks import AdminCB, MenuCB
from bot.ui import render
from config import Settings
from database.repositories import LogRepository
from services.admin import AdminService
from utils.formatting import DIV, h, money
from utils.security import SecretBox

router = Router(name="admin_panel")

PANEL_TEXT = f"🛠 <b>Админ-панель</b>\n{DIV}\nВыберите раздел:"


@router.message(Command("admin"))
async def cmd_admin(message: Message, state: FSMContext) -> None:
    await state.clear()
    await message.answer(PANEL_TEXT, reply_markup=admin_menu())


@router.callback_query(MenuCB.filter(F.section == "admin"))
@router.callback_query(AdminCB.filter(F.section == "menu"))
async def cb_admin(call: CallbackQuery, state: FSMContext) -> None:
    await state.clear()
    await render(call, PANEL_TEXT, admin_menu())


@router.callback_query(AdminCB.filter(F.section == "stats"))
async def cb_stats(call: CallbackQuery, session: AsyncSession, settings: Settings, box: SecretBox) -> None:
    st = await AdminService(session, box).stats()
    cur = settings.currency
    o = st.orders
    text = (
        f"📊 <b>Статистика</b>\n{DIV}\n"
        f"👥 Пользователей: <b>{st.users}</b>\n\n"
        f"💰 Выручка всего: <b>{money(st.revenue_total, cur)}</b>\n"
        f"📅 За 30 дней: {money(st.revenue_30d, cur)}\n"
        f"🕐 За 24 часа: {money(st.revenue_today, cur)}\n{DIV}\n"
        f"📦 Заказы: выполнено {o.get('completed', 0)} · к отправке {o.get('paid', 0)} · "
        f"на проверке {o.get('awaiting_confirmation', 0)} · ожидают оплаты {o.get('pending_payment', 0)} · "
        f"отменено {o.get('cancelled', 0) + o.get('expired', 0)}\n"
        f"⭐ Продано звёзд: <b>{st.stars_sold:,}</b> (заказов {st.sold.get('stars', 0)})\n".replace(",", " ")
        + f"📱 Продано аккаунтов: <b>{st.sold.get('account', 0)}</b>\n"
        f"🎁 Оплачено подарков: <b>{st.sold.get('gift', 0)}</b>\n{DIV}\n"
        f"🗂 Склад: в наличии {st.stock.get('available', 0)} · в резерве {st.stock.get('reserved', 0)} · "
        f"продано {st.stock.get('sold', 0)}"
    )
    await render(call, text, admin_back())


@router.callback_query(AdminCB.filter(F.section == "logs"))
async def cb_logs(call: CallbackQuery, session: AsyncSession) -> None:
    logs = await LogRepository(session).recent(25)
    rows = [f"<code>{l.created_at:%d.%m %H:%M}</code> {h(l.action)} · {l.actor_telegram_id or 'system'}\n"
            f"   <i>{h(l.details[:120])}</i>" for l in logs]
    await render(call, f"📜 <b>Журнал действий</b>\n{DIV}\n" + ("\n".join(rows) or "Пусто"), admin_back())
