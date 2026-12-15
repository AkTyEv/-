"""Admin section «₿ Криптозаявки» (manual processing only). Access: IsAdmin filter on the admin router."""
from __future__ import annotations

from aiogram import F, Router
from aiogram.filters import StateFilter
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, CopyTextButton, InlineKeyboardMarkup, Message
from aiogram.utils.keyboard import InlineKeyboardBuilder
from sqlalchemy.ext.asyncio import AsyncSession

from bot.handlers.crypto import admin_request_text
from bot.keyboards.callbacks import AdminCB, AdminCryptoCB
from bot.states import CryptoAdminFlow
from bot.ui import render
from database.models import CryptoRequest, CryptoRequestStatus as St
from database.repositories import LogRepository
from services import crypto
from services.notifications import Notifier
from utils.formatting import DIV, h

router = Router(name="admin_crypto")
PER_PAGE = 8
TABS = {"new": ("🕓 Новые", (St.PENDING,)), "work": ("✅ В работе", (St.ACCEPTED,)),
        "done": ("📁 Обработанные", (St.COMPLETED, St.REJECTED))}
MAX_MESSAGE = 1000
BUYER_TEXT = {
    St.ACCEPTED: "✅ <b>Заявка #{id} принята.</b>\nАдминистратор свяжется с вами для завершения покупки.",
    St.REJECTED: "❌ <b>Заявка #{id} отклонена.</b>\nЕсли у вас есть вопросы, напишите в поддержку.",
    St.COMPLETED: "🏁 <b>Заявка #{id} выполнена.</b>\nСпасибо за покупку!",
}


def _card_kb(req: CryptoRequest, tab: str) -> InlineKeyboardMarkup:
    kb = InlineKeyboardBuilder()
    if req.status == St.PENDING:
        kb.button(text="✅ Принять заявку", callback_data=AdminCryptoCB(action="accept", request_id=req.id, tab=tab))
    if req.status == St.ACCEPTED:
        kb.button(text="🏁 Отметить выполненной", callback_data=AdminCryptoCB(action="complete", request_id=req.id, tab=tab))
    if req.status in (St.PENDING, St.ACCEPTED):
        kb.button(text="❌ Отклонить заявку", callback_data=AdminCryptoCB(action="reject", request_id=req.id, tab=tab))
        kb.button(text="💬 Связаться с покупателем", callback_data=AdminCryptoCB(action="contact", request_id=req.id))
    kb.button(text="📋 Скопировать адрес", copy_text=CopyTextButton(text=req.address[:256]))
    kb.button(text="‹ К заявкам", callback_data=AdminCryptoCB(action="list", tab=tab))
    kb.adjust(1)
    return kb.as_markup()


@router.callback_query(AdminCB.filter(F.section == "crypto"))
@router.callback_query(AdminCryptoCB.filter(F.action == "list"))
async def crypto_list(call: CallbackQuery, state: FSMContext, session: AsyncSession,
                      callback_data: AdminCryptoCB | AdminCB) -> None:
    await state.clear()
    tab = getattr(callback_data, "tab", "new") if isinstance(callback_data, AdminCryptoCB) else "new"
    tab = tab if tab in TABS else "new"
    page = max(0, getattr(callback_data, "page", 0))
    items, total = await crypto.list_by_status(session, TABS[tab][1], page * PER_PAGE, PER_PAGE)
    kb = InlineKeyboardBuilder()
    for key, (label, statuses) in TABS.items():
        n = (await crypto.list_by_status(session, statuses, 0, 1))[1]
        kb.button(text=f"{'• ' if key == tab else ''}{label} ({n})", callback_data=AdminCryptoCB(action="list", tab=key))
    for r in items:
        kb.button(text=f"#{r.id} · {crypto.fmt_amount(r.amount)} {r.currency} · {crypto.PLATFORMS[r.platform]} · "
                       f"{'@' + r.username if r.username else r.telegram_id}"[:64],
                  callback_data=AdminCryptoCB(action="view", request_id=r.id, tab=tab))
    nav = 0
    if page > 0:
        kb.button(text="‹", callback_data=AdminCryptoCB(action="list", tab=tab, page=page - 1)); nav += 1
    if (page + 1) * PER_PAGE < total:
        kb.button(text="›", callback_data=AdminCryptoCB(action="list", tab=tab, page=page + 1)); nav += 1
    kb.button(text="‹ Админ-панель", callback_data=AdminCB(section="menu"))
    kb.adjust(1, 1, 1, *([1] * len(items)), *([nav] if nav else []), 1)
    await render(call, f"₿ <b>Криптозаявки</b> · {TABS[tab][0]}\n{DIV}\nВсего: {total}\n"
                       "Только ручная обработка: бот не отправляет криптовалюту.", kb.as_markup())


@router.callback_query(AdminCryptoCB.filter(F.action == "view"))
async def crypto_view(call: CallbackQuery, callback_data: AdminCryptoCB, state: FSMContext,
                      session: AsyncSession) -> None:
    await state.clear()
    req = await session.get(CryptoRequest, callback_data.request_id)
    if req is None:
        await call.answer("Заявка не найдена", show_alert=True)
        return
    await render(call, admin_request_text(req, "₿ Криптозаявка"), _card_kb(req, callback_data.tab))


@router.callback_query(AdminCryptoCB.filter(F.action.in_({"accept", "reject", "complete"})))
async def crypto_set_status(call: CallbackQuery, callback_data: AdminCryptoCB, session: AsyncSession,
                            notifier: Notifier) -> None:
    to = {"accept": St.ACCEPTED, "reject": St.REJECTED, "complete": St.COMPLETED}[callback_data.action]
    try:
        req = await crypto.set_status(session, callback_data.request_id, to, call.from_user.id)
    except crypto.CryptoError as e:
        await call.answer(str(e), show_alert=True)
        return
    if req is None:
        await call.answer("Заявка уже обработана или статус нельзя изменить", show_alert=True)
        return
    await session.commit()
    await notifier.send(req.telegram_id, BUYER_TEXT[to].format(id=req.id))
    await render(call, admin_request_text(req, "₿ Криптозаявка") + f"\n\nСтатус изменён: {crypto.STATUS_LABELS[to]}",
                 _card_kb(req, callback_data.tab or "new"))


@router.callback_query(AdminCryptoCB.filter(F.action == "contact"))
async def crypto_contact(call: CallbackQuery, callback_data: AdminCryptoCB, state: FSMContext,
                         session: AsyncSession) -> None:
    req = await session.get(CryptoRequest, callback_data.request_id)
    if req is None or req.status not in (St.PENDING, St.ACCEPTED):
        await call.answer("Заявка уже закрыта", show_alert=True)
        return
    await state.set_state(CryptoAdminFlow.message)
    await state.update_data(request_id=req.id)
    kb = InlineKeyboardBuilder()
    kb.button(text="✖️ Отмена", callback_data=AdminCryptoCB(action="view", request_id=req.id))
    direct = f"\nНаписать напрямую: @{h(req.username)}" if req.username else ""
    await render(call, f"💬 Сообщение покупателю по заявке #{req.id} (до {MAX_MESSAGE} символов). "
                       f"Бот перешлёт его от имени магазина.{direct}\n\n"
                       "Не запрашивайте seed-фразы, ключи и пароли.", kb.as_markup())


@router.message(StateFilter(CryptoAdminFlow.message), F.text)
async def crypto_contact_send(message: Message, state: FSMContext, session: AsyncSession, notifier: Notifier) -> None:
    text = message.text.strip()
    if not text or len(text) > MAX_MESSAGE:
        await message.answer(f"❌ Сообщение должно быть от 1 до {MAX_MESSAGE} символов.")
        return
    req = await session.get(CryptoRequest, (await state.get_data()).get("request_id"))
    await state.clear()
    if req is None or req.status not in (St.PENDING, St.ACCEPTED):
        await message.answer("Заявка уже закрыта, сообщение не отправлено.")
        return
    ok = await notifier.send(req.telegram_id, f"💬 <b>Сообщение администратора по заявке #{req.id}</b>\n\n{h(text)}\n\n"
                                              "Ответить можно через «💬 Поддержка».")
    await LogRepository(session).add("crypto_request_message", message.from_user.id,
                                     f"request={req.id} delivered={ok} len={len(text)}")
    await message.answer("✅ Сообщение отправлено покупателю." if ok else
                         "⚠️ Не удалось доставить сообщение (возможно, покупатель заблокировал бота).",
                         reply_markup=_card_kb(req, "new"))
