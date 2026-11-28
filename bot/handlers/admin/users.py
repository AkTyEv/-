from __future__ import annotations

from aiogram import F, Router
from aiogram.filters import StateFilter
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, Message
from sqlalchemy.ext.asyncio import AsyncSession

from bot.keyboards.admin import admin_user_actions, admin_users
from bot.keyboards.callbacks import AdminCB
from bot.states import FindUser
from bot.ui import render
from config import Settings
from database.repositories import LogRepository, OrderRepository, UserRepository
from utils.formatting import DIV, h

router = Router(name="admin_users")


@router.callback_query(AdminCB.filter(F.section == "users"))
async def users(call: CallbackQuery, state: FSMContext, session: AsyncSession) -> None:
    await state.clear()
    repo = UserRepository(session)
    recent = await repo.recent(10)
    rows = [f"• <code>{u.telegram_id}</code> {('@' + h(u.username)) if u.username else h(u.first_name)}"
            f"{' ⛔' if u.is_banned else ''}" for u in recent]
    await render(call, f"👥 <b>Пользователи</b> · всего {await repo.count()}\n{DIV}\nПоследние:\n" + "\n".join(rows),
                 admin_users())


@router.callback_query(AdminCB.filter(F.section == "user_find"))
async def find(call: CallbackQuery, state: FSMContext) -> None:
    await state.set_state(FindUser.tg_id)
    await render(call, "🔍 Отправьте Telegram ID пользователя:", admin_users())


async def _card(session: AsyncSession, tg_id: int):
    user = await UserRepository(session).get_by_tg(tg_id)
    if user is None:
        return None, None
    _, total = await OrderRepository(session).list_for_user(user.id, limit=1)
    text = (f"👤 <b>Пользователь</b>\n{DIV}\nID: <code>{user.telegram_id}</code>\n"
            f"Username: {('@' + h(user.username)) if user.username else '—'}\nИмя: {h(user.first_name) or '—'}\n"
            f"Регистрация: {user.created_at:%d.%m.%Y}\nЗаказов: {total}\n"
            f"Статус: {'⛔ заблокирован' if user.is_banned else '✅ активен'}")
    return text, admin_user_actions(user.telegram_id, user.is_banned)


@router.message(StateFilter(FindUser.tg_id), F.text)
async def find_result(message: Message, state: FSMContext, session: AsyncSession) -> None:
    if not message.text.strip().isdigit():
        await message.answer("❌ ID должен быть числом.")
        return
    await state.clear()
    text, kb = await _card(session, int(message.text.strip()))
    await message.answer(text or "Пользователь не найден.", reply_markup=kb or admin_users())


@router.callback_query(AdminCB.filter(F.section.in_({"ban", "unban"})))
async def ban(call: CallbackQuery, callback_data: AdminCB, session: AsyncSession, settings: Settings) -> None:
    banned = callback_data.section == "ban"
    if banned and callback_data.item_id in settings.admin_ids:
        await call.answer("Нельзя заблокировать администратора", show_alert=True)
        return
    await UserRepository(session).set_banned(callback_data.item_id, banned)
    await LogRepository(session).add("user_banned" if banned else "user_unbanned", call.from_user.id,
                                     str(callback_data.item_id))
    await session.flush()
    session.expire_all()
    text, kb = await _card(session, callback_data.item_id)
    await render(call, text or "Не найден", kb or admin_users())
