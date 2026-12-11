"""Receiving payment receipts (photo / image / PDF) after «✅ Я оплатил».

Accepted only from the owner of the order, only while the bot waits for a receipt for that order.
A receipt never confirms the payment: it is forwarded to admins who check the money themselves.
"""
from __future__ import annotations

from aiogram import F, Router
from aiogram.filters import StateFilter
from aiogram.fsm.context import FSMContext
from aiogram.types import Message
from sqlalchemy.ext.asyncio import AsyncSession

from bot.handlers.orders import receipt_wait_kb
from bot.keyboards.main import order_actions
from bot.states import ReceiptFlow
from config import Settings
from database.models import User
from database.repositories import OrderRepository
from services.notifications import Notifier
from services.payments import manual_flow
from utils.formatting import h, order_card

router = Router(name="receipts")


def _file_of(message: Message) -> manual_flow.ReceiptFile | None:
    if message.photo:
        p = message.photo[-1]                     # the largest size
        return manual_flow.ReceiptFile("photo", p.file_id, p.file_unique_id, "image/jpeg", None, p.file_size)
    if message.document:
        d = message.document
        return manual_flow.ReceiptFile("document", d.file_id, d.file_unique_id, d.mime_type, d.file_name, d.file_size)
    return None


@router.message(StateFilter(ReceiptFlow.waiting), F.photo | F.document)
async def receipt_received(message: Message, state: FSMContext, user: User, session: AsyncSession,
                           settings: Settings, notifier: Notifier) -> None:
    order_id = (await state.get_data()).get("receipt_order_id")
    order = await OrderRepository(session).get_for_user(order_id, user.id) if order_id else None
    if order is None:                              # the order must belong to the sender
        await state.clear()
        await message.answer("Заказ не найден. Откройте «📦 Мои заказы» и нажмите «✅ Я оплатил» ещё раз.")
        return
    try:
        receipt, payment, resubmitted = await manual_flow.submit_receipt(
            session, settings, order, user.telegram_id, _file_of(message))
    except manual_flow.ReceiptFileError as e:          # wrong type/size: keep waiting for a proper file
        await message.answer(f"❌ {h(str(e))}", reply_markup=receipt_wait_kb(order.id))
        return
    except manual_flow.ManualPaymentError as e:        # status / ban / payment problems end the receipt step
        await state.clear()
        await message.answer(f"❌ {h(str(e))}")
        return
    await state.clear()
    await session.commit()
    await manual_flow.notify_admins_receipt(notifier, order, payment, receipt, resubmitted)
    await message.answer(order_card(order) + "\n\n✅ Чек получен и передан администратору на проверку. "
                                             "Мы сообщим, когда оплата будет подтверждена.",
                         reply_markup=order_actions(order))


@router.message(StateFilter(ReceiptFlow.waiting))
async def receipt_wrong_content(message: Message, state: FSMContext) -> None:
    order_id = (await state.get_data()).get("receipt_order_id", 0)
    await message.answer("❌ Нужен чек: фотография, скриншот или PDF-документ. Текст, стикеры, видео и другие "
                         "файлы не принимаются.", reply_markup=receipt_wait_kb(order_id))
