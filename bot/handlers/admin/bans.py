"""Admin section «🚫 Блокировки». Access is restricted by the IsAdmin filter on the parent router."""
from __future__ import annotations

from aiogram import F, Router
from aiogram.filters import StateFilter
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, InlineKeyboardMarkup, Message
from aiogram.utils.keyboard import InlineKeyboardBuilder
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from bot.keyboards.callbacks import AdminCB, BanCB
from bot.states import BanFlow
from bot.ui import render
from config import Settings
from database.models import Ban, BanStatus, Order, OrderStatus, Review
from database.repositories import UserRepository
from services.bans import DURATIONS, MAX_REASON, BanError, BanService, ban_until_text
from services.notifications import Notifier
from utils.formatting import DIV, h, money

router = Router(name="admin_bans")
PER_PAGE = 8
STATUS_LABEL = {BanStatus.ACTIVE: "🚫 активна", BanStatus.EXPIRED: "⌛ истекла", BanStatus.LIFTED: "✅ снята"}


def _menu_kb(bans: list[Ban], total: int, page: int) -> InlineKeyboardMarkup:
    kb = InlineKeyboardBuilder()
    kb.button(text="➕ Заблокировать по ID", callback_data=BanCB(action="new"))
    kb.button(text="🔍 Поиск по Telegram ID", callback_data=BanCB(action="search"))
    for b in bans:
        until = "∞" if b.expires_at is None else f"до {b.expires_at:%d.%m %H:%M}"
        kb.button(text=f"🚫 {b.telegram_id} · {until} · {b.reason[:20]}",
                  callback_data=BanCB(action="view", tg_id=b.telegram_id, page=page))
    nav = 0
    if page > 0:
        kb.button(text="‹", callback_data=BanCB(action="list", page=page - 1)); nav += 1
    if (page + 1) * PER_PAGE < total:
        kb.button(text="›", callback_data=BanCB(action="list", page=page + 1)); nav += 1
    kb.button(text="‹ Админ-панель", callback_data=AdminCB(section="menu"))
    kb.adjust(1, 1, *([1] * len(bans)), *([nav] if nav else []), 1)
    return kb.as_markup()


async def _menu(event, session: AsyncSession, page: int = 0) -> None:
    bans, total = await BanService(session).list_active(page * PER_PAGE, PER_PAGE)
    text = (f"🚫 <b>Блокировки</b>\n{DIV}\nАктивных блокировок: <b>{total}</b>\n\n"
            "Блокировка закрывает доступ к боту, Mini App, созданию заказов и счетов. "
            "Заказы, платежи и отзывы пользователя сохраняются.")
    await render(event, text, _menu_kb(bans, total, page))


@router.callback_query(AdminCB.filter(F.section == "bans"))
async def bans_home(call: CallbackQuery, state: FSMContext, session: AsyncSession) -> None:
    await state.clear()
    await _menu(call, session)


@router.callback_query(BanCB.filter(F.action.in_({"menu", "list"})))
async def bans_list(call: CallbackQuery, callback_data: BanCB, state: FSMContext, session: AsyncSession) -> None:
    await state.clear()
    await _menu(call, session, max(0, callback_data.page))


def _card_kb(tg_id: int, banned: bool) -> InlineKeyboardMarkup:
    kb = InlineKeyboardBuilder()
    if banned:
        kb.button(text="✅ Разблокировать", callback_data=BanCB(action="unban", tg_id=tg_id))
        kb.button(text="✏️ Изменить блокировку", callback_data=BanCB(action="new", tg_id=tg_id))
    else:
        kb.button(text="🚫 Заблокировать", callback_data=BanCB(action="new", tg_id=tg_id))
    kb.button(text="‹ К блокировкам", callback_data=BanCB(action="list"))
    kb.adjust(1)
    return kb.as_markup()


async def user_card(session: AsyncSession, tg_id: int, settings: Settings) -> tuple[str, InlineKeyboardMarkup]:
    svc = BanService(session)
    ban = await svc.active_ban(tg_id)
    user = await UserRepository(session).get_by_tg(tg_id)
    lines = [f"👤 <b>Пользователь</b> <code>{tg_id}</code>", DIV]
    if user is None:
        lines.append("В боте не зарегистрирован (блокировка применится при первом входе).")
    else:
        orders = await session.scalar(select(func.count(Order.id)).where(Order.user_id == user.id)) or 0
        spent = await session.scalar(select(func.coalesce(func.sum(Order.total), 0)).where(
            Order.user_id == user.id, Order.status.in_([OrderStatus.PAID, OrderStatus.COMPLETED]))) or 0
        reviews = await session.scalar(select(func.count(Review.id)).where(Review.user_id == user.id)) or 0
        lines += [f"Username: {('@' + h(user.username)) if user.username else '—'}",
                  f"Имя: {h(user.first_name) or '—'}",
                  f"Регистрация: {user.created_at:%d.%m.%Y}",
                  f"Последняя активность: {user.last_seen_at:%d.%m.%Y %H:%M} UTC",
                  f"Заказов: {orders} · оплачено на {money(spent)} · отзывов: {reviews}"]
    if tg_id in settings.admin_ids:
        lines.append("🛡 Администратор — блокировка невозможна.")
    lines.append(DIV)
    if ban:
        lines += ["🚫 <b>Заблокирован</b>", f"Причина: {h(ban.reason)}", f"Срок: {ban_until_text(ban)}",
                  f"Выдан: {ban.created_at:%d.%m.%Y %H:%M} UTC · админ <code>{ban.admin_id}</code>"]
    else:
        lines.append("✅ Доступ открыт")
    history = await svc.history(tg_id, 5)
    if history:
        lines += ["", "<b>История блокировок:</b>"]
        for b in history:
            lines.append(f"• {b.created_at:%d.%m.%Y} · {STATUS_LABEL[b.status]} · "
                         f"{'навсегда' if b.expires_at is None else f'до {b.expires_at:%d.%m.%Y %H:%M}'} · "
                         f"{h(b.reason[:60])}")
    return "\n".join(lines), _card_kb(tg_id, ban is not None)


@router.callback_query(BanCB.filter(F.action == "view"))
async def ban_view(call: CallbackQuery, callback_data: BanCB, state: FSMContext, session: AsyncSession,
                   settings: Settings) -> None:
    await state.clear()
    text, kb = await user_card(session, callback_data.tg_id, settings)
    await render(call, text, kb)


def _back_kb() -> InlineKeyboardMarkup:
    kb = InlineKeyboardBuilder()
    kb.button(text="✖️ Отмена", callback_data=BanCB(action="list"))
    return kb.as_markup()


def _parse_tg_id(raw: str) -> int | None:
    raw = (raw or "").strip()
    return int(raw) if raw.isdigit() and 0 < int(raw) < 10**15 else None


@router.callback_query(BanCB.filter(F.action == "search"))
async def search_start(call: CallbackQuery, state: FSMContext) -> None:
    await state.set_state(BanFlow.search)
    await render(call, "🔍 Отправьте Telegram ID пользователя:", _back_kb())


@router.message(StateFilter(BanFlow.search), F.text)
async def search_result(message: Message, state: FSMContext, session: AsyncSession, settings: Settings) -> None:
    tg_id = _parse_tg_id(message.text)
    if tg_id is None:
        await message.answer("❌ Telegram ID — это число. Попробуйте ещё раз:", reply_markup=_back_kb())
        return
    await state.clear()
    text, kb = await user_card(session, tg_id, settings)
    await message.answer(text, reply_markup=kb)


async def _ask_reason(event, state: FSMContext, tg_id: int, session: AsyncSession) -> None:
    current = await BanService(session).active_ban(tg_id)
    await state.set_state(BanFlow.reason)
    await state.update_data(tg_id=tg_id)
    note = f"\nТекущая блокировка: {h(current.reason)} ({ban_until_text(current)}) — будет обновлена." if current else ""
    await render(event, f"🚫 <b>Блокировка</b> <code>{tg_id}</code>{note}\n\n"
                        f"Укажите причину (до {MAX_REASON} символов):", _back_kb())


@router.callback_query(BanCB.filter(F.action == "new"))
async def ban_new(call: CallbackQuery, callback_data: BanCB, state: FSMContext, session: AsyncSession,
                  settings: Settings) -> None:
    if callback_data.tg_id:
        if callback_data.tg_id in settings.admin_ids:
            await call.answer("Нельзя заблокировать администратора", show_alert=True)
            return
        await _ask_reason(call, state, callback_data.tg_id, session)
        return
    await state.set_state(BanFlow.tg_id)
    await render(call, "🚫 Отправьте Telegram ID пользователя для блокировки:", _back_kb())


@router.message(StateFilter(BanFlow.tg_id), F.text)
async def ban_tg_id(message: Message, state: FSMContext, session: AsyncSession, settings: Settings) -> None:
    tg_id = _parse_tg_id(message.text)
    if tg_id is None:
        await message.answer("❌ Telegram ID — это число. Попробуйте ещё раз:", reply_markup=_back_kb())
        return
    if tg_id in settings.admin_ids:
        await state.clear()
        await message.answer("⛔ Нельзя заблокировать администратора.", reply_markup=_back_kb())
        return
    await _ask_reason(message, state, tg_id, session)


def _durations_kb(tg_id: int) -> InlineKeyboardMarkup:
    kb = InlineKeyboardBuilder()
    for key, (label, _) in DURATIONS.items():
        kb.button(text=label, callback_data=BanCB(action="dur", tg_id=tg_id, dur=key))
    kb.button(text="✖️ Отмена", callback_data=BanCB(action="list"))
    kb.adjust(2, 2, 1, 1)
    return kb.as_markup()


@router.message(StateFilter(BanFlow.reason), F.text)
async def ban_reason(message: Message, state: FSMContext) -> None:
    reason = message.text.strip()
    if not reason or len(reason) > MAX_REASON:
        await message.answer(f"❌ Причина должна быть от 1 до {MAX_REASON} символов.", reply_markup=_back_kb())
        return
    await state.update_data(reason=reason)
    tg_id = (await state.get_data())["tg_id"]
    await message.answer(f"Причина: <i>{h(reason)}</i>\n\nВыберите срок блокировки:", reply_markup=_durations_kb(tg_id))


@router.callback_query(StateFilter(BanFlow.reason), BanCB.filter(F.action == "dur"))
async def ban_apply(call: CallbackQuery, callback_data: BanCB, state: FSMContext, session: AsyncSession,
                    settings: Settings, notifier: Notifier) -> None:
    data = await state.get_data()
    if data.get("tg_id") != callback_data.tg_id or not data.get("reason"):
        await call.answer("Сессия устарела, начните заново", show_alert=True)
        return
    try:
        result = await BanService(session).ban(callback_data.tg_id, data["reason"], callback_data.dur,
                                               call.from_user.id, settings.admin_ids)
    except BanError as e:
        await state.clear()
        await call.answer(str(e), show_alert=True)
        return
    await state.clear()
    await session.commit()
    ban = result.ban
    verb = "обновил блокировку" if result.updated else "заблокировал"
    await notifier.admins(f"🚫 Администратор <code>{call.from_user.id}</code> {verb} "
                          f"<code>{ban.telegram_id}</code> {ban_until_text(ban)}.\nПричина: {h(ban.reason)}")
    text, kb = await user_card(session, ban.telegram_id, settings)
    await render(call, text, kb)


@router.callback_query(BanCB.filter(F.action == "dur"))
async def ban_apply_stale(call: CallbackQuery) -> None:
    await call.answer("Сессия устарела, начните заново", show_alert=True)


@router.callback_query(BanCB.filter(F.action == "unban"))
async def unban(call: CallbackQuery, callback_data: BanCB, session: AsyncSession, settings: Settings,
                notifier: Notifier) -> None:
    ban = await BanService(session).unban(callback_data.tg_id, call.from_user.id)
    if ban is None:
        await call.answer("Пользователь не заблокирован", show_alert=True)
        return
    await session.commit()
    await notifier.admins(f"✅ Администратор <code>{call.from_user.id}</code> снял блокировку "
                          f"<code>{ban.telegram_id}</code>.")
    await notifier.send(ban.telegram_id, "✅ Ваш доступ к магазину восстановлен. Откройте /start")
    text, kb = await user_card(session, callback_data.tg_id, settings)
    await render(call, text, kb)
