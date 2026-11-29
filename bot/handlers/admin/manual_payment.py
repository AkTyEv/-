"""Admin section «💳 Реквизиты (KZT)»: bank-transfer requisites, on/off switch, pending transfers
and the history of admin decisions. Access is restricted by the IsAdmin filter on the parent router."""
from __future__ import annotations

from aiogram import F, Router
from aiogram.filters import StateFilter
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, InlineKeyboardMarkup, Message
from aiogram.utils.keyboard import InlineKeyboardBuilder
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from bot.keyboards.callbacks import AdminCB
from bot.states import ManualPayFlow
from bot.ui import render
from config import Settings
from database.models import AppSetting, Order, OrderStatus, PaymentStatus
from services.notifications import Notifier
from services.payments import manual_flow
from utils.formatting import DIV, h, money

router = Router(name="admin_manual_payment")


async def _card(session: AsyncSession, settings: Settings, note: str = "") -> tuple[str, InlineKeyboardMarkup]:
    cfg = await manual_flow.get_config(session, settings)
    meta = await session.get(AppSetting, manual_flow.KEY_DETAILS)
    awaiting = await session.scalar(select(func.count(Order.id)).where(
        Order.status == OrderStatus.AWAITING_CONFIRMATION)) or 0
    state = "🟢 включён" if cfg.enabled else "⚪ выключен"
    if cfg.enabled and not cfg.details.strip():
        state += " (не показывается покупателям: реквизиты не заданы)"
    text = (f"💳 <b>Перевод по реквизитам (KZT)</b>\n{DIV}\n"
            f"Статус: {state}\n\n<b>Реквизиты, которые видит покупатель:</b>\n"
            f"{h(cfg.details) if cfg.details.strip() else '<i>не заданы</i>'}\n")
    if meta is not None:
        text += f"\n<i>Изменены {meta.updated_at:%d.%m.%Y %H:%M} UTC, админ <code>{meta.updated_by}</code></i>\n"
    elif cfg.details.strip():
        text += "\n<i>Значение по умолчанию из .env (MANUAL_PAYMENT_DETAILS)</i>\n"
    text += f"{DIV}\nОжидают подтверждения: <b>{awaiting}</b>{note}"
    kb = InlineKeyboardBuilder()
    kb.button(text="✏️ Изменить реквизиты", callback_data=AdminCB(section="manual_pay_edit"))
    kb.button(text="⏸ Выключить способ оплаты" if cfg.enabled else "▶️ Включить способ оплаты",
              callback_data=AdminCB(section="manual_pay_toggle"))
    kb.button(text=f"🔎 Ожидают подтверждения ({awaiting})", callback_data=AdminCB(section="orders_awaiting"))
    kb.button(text="📜 История решений", callback_data=AdminCB(section="manual_pay_history"))
    kb.button(text="‹ Админ-панель", callback_data=AdminCB(section="menu"))
    kb.adjust(1)
    return text, kb.as_markup()


def _back() -> InlineKeyboardMarkup:
    kb = InlineKeyboardBuilder()
    kb.button(text="‹ Реквизиты (KZT)", callback_data=AdminCB(section="manual_pay"))
    return kb.as_markup()


@router.callback_query(AdminCB.filter(F.section == "manual_pay"))
async def manual_home(call: CallbackQuery, state: FSMContext, session: AsyncSession, settings: Settings) -> None:
    await state.clear()
    await render(call, *await _card(session, settings))


@router.callback_query(AdminCB.filter(F.section == "manual_pay_toggle"))
async def manual_toggle(call: CallbackQuery, session: AsyncSession, settings: Settings,
                        notifier: Notifier) -> None:
    cfg = await manual_flow.get_config(session, settings)
    if not cfg.enabled and not cfg.details.strip():
        await call.answer("Сначала укажите реквизиты", show_alert=True)
        return
    await manual_flow.set_enabled(session, not cfg.enabled, call.from_user.id)
    await session.commit()
    verb = "включил" if not cfg.enabled else "выключил"
    await notifier.admins(f"💳 Администратор <code>{call.from_user.id}</code> {verb} оплату переводом по реквизитам.")
    await render(call, *await _card(session, settings))


@router.callback_query(AdminCB.filter(F.section == "manual_pay_edit"))
async def manual_edit(call: CallbackQuery, state: FSMContext) -> None:
    await state.set_state(ManualPayFlow.details)
    await render(call, "✏️ Отправьте реквизиты магазина одним сообщением (до "
                       f"{manual_flow.MAX_DETAILS} символов), например:\n\n"
                       "<code>Kaspi: +7 700 000-00-00\nПолучатель: Иван И.\nБанк: Kaspi Bank</code>\n\n"
                       "Это реквизиты получателя (магазина). Данные карт покупателей бот не запрашивает "
                       "и не хранит.", _back())


@router.message(StateFilter(ManualPayFlow.details), F.text)
async def manual_details(message: Message, state: FSMContext, session: AsyncSession, settings: Settings,
                         notifier: Notifier) -> None:
    try:
        await manual_flow.set_details(session, message.text, message.from_user.id)
    except manual_flow.ManualPaymentError as e:
        await message.answer(f"❌ {h(str(e))}", reply_markup=_back())
        return
    await state.clear()
    await session.commit()
    await notifier.admins(f"💳 Администратор <code>{message.from_user.id}</code> изменил реквизиты для перевода.")
    text, kb = await _card(session, settings, "\n\n✅ Реквизиты сохранены.")
    await message.answer(text, reply_markup=kb)


@router.callback_query(AdminCB.filter(F.section == "manual_pay_history"))
async def manual_history(call: CallbackQuery, session: AsyncSession) -> None:
    rows = await manual_flow.decisions(session, 20)
    lines = []
    for p in rows:
        if p.status == PaymentStatus.CONFIRMED:
            icon = "✅ подтверждён"
        elif p.confirmed_by is None:
            icon = "⌛ отменён по таймауту"
        else:
            icon = "❌ отклонён"
        who = f"админ <code>{p.confirmed_by}</code>" if p.confirmed_by else "автоматически"
        lines.append(f"• #{p.order_id} · {money(p.amount)} · {icon}\n"
                     f"   {p.confirmed_at:%d.%m.%Y %H:%M} UTC · {who}")
    await render(call, f"📜 <b>История решений по переводам</b>\n{DIV}\n" + ("\n".join(lines) or "Пока решений нет."),
                 _back())
