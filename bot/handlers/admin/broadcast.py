"""Admin section «📢 Рассылка». Access is restricted by the IsAdmin filter on the parent admin router."""
from __future__ import annotations

from aiogram import Bot, F, Router
from aiogram.exceptions import TelegramAPIError
from aiogram.filters import StateFilter
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, InlineKeyboardMarkup, Message
from aiogram.utils.keyboard import InlineKeyboardBuilder
from sqlalchemy.ext.asyncio import AsyncSession

from bot.keyboards.callbacks import AdminCB, BroadcastCB
from bot.states import BroadcastFlow
from bot.ui import render
from database.models import BroadcastStatus
from services.broadcasts import BroadcastError, BroadcastManager, Content, Stats, history, recipients, send_content
from utils.formatting import DIV, h

router = Router(name="admin_broadcast")
STATUS_LABELS = {BroadcastStatus.RUNNING: "🚀 идёт", BroadcastStatus.COMPLETED: "✅ завершена",
                 BroadcastStatus.CANCELLED: "⏹ остановлена", BroadcastStatus.INTERRUPTED: "⚠️ прервана перезапуском",
                 BroadcastStatus.FAILED: "❌ ошибка"}
KIND_LABELS = {"text": "текст", "photo": "фото", "video": "видео"}


def _kb(*buttons: tuple[str, object]) -> InlineKeyboardMarkup:
    kb = InlineKeyboardBuilder()
    for text, cb in buttons:
        kb.button(text=text, callback_data=cb)
    kb.adjust(1)
    return kb.as_markup()


def _stats_text(bid: int, st: Stats, title: str) -> str:
    return (f"{title} · рассылка #{bid}\n{DIV}\n"
            f"Всего получателей: <b>{st.total}</b>\n"
            f"Обработано: {st.done}/{st.total}\n"
            f"✅ Успешно отправлено: <b>{st.sent}</b>\n"
            f"❌ Не удалось отправить: <b>{st.failed}</b>\n"
            f"🚫 Заблокировали бота: <b>{st.blocked}</b>")


@router.callback_query(AdminCB.filter(F.section == "broadcast"))
async def broadcast_home(call: CallbackQuery, state: FSMContext, broadcasts: BroadcastManager) -> None:
    await state.clear()
    if broadcasts.busy:
        await render(call, f"📢 <b>Рассылка</b>\n{DIV}\nСейчас идёт рассылка #{broadcasts.current_id}. "
                           "Новую можно начать после её окончания.",
                     _kb(("⏹ Остановить рассылку", BroadcastCB(action="stop", broadcast_id=broadcasts.current_id)),
                         ("📜 История рассылок", BroadcastCB(action="history")),
                         ("‹ Админ-панель", AdminCB(section="menu"))))
        return
    await state.set_state(BroadcastFlow.content)
    await render(call, f"📢 <b>Рассылка</b>\n{DIV}\nОтправьте сообщение для рассылки: текст, фотографию "
                       "с подписью или видео.\n\nПеред отправкой будет показан предпросмотр и количество "
                       "получателей.",
                 _kb(("📜 История рассылок", BroadcastCB(action="history")),
                     ("❌ Отменить", BroadcastCB(action="cancel"))))


def _content_of(message: Message) -> Content | None:
    if message.photo:
        return Content("photo", message.html_text if message.caption else "", message.photo[-1].file_id)
    if message.video:
        return Content("video", message.html_text if message.caption else "", message.video.file_id)
    if message.text:
        return Content("text", message.html_text)
    return None


@router.message(StateFilter(BroadcastFlow.content))
async def broadcast_content(message: Message, state: FSMContext, session: AsyncSession, bot: Bot) -> None:
    content = _content_of(message)
    cancel = _kb(("❌ Отменить", BroadcastCB(action="cancel")))
    if content is None:
        await message.answer("❌ Поддерживаются только текст, фотография с подписью или видео.", reply_markup=cancel)
        return
    try:
        content.validate()
    except BroadcastError as e:
        await message.answer(f"❌ {h(str(e))}", reply_markup=cancel)
        return
    count = len(await recipients(session))
    await state.update_data(kind=content.kind, text=content.text, file_id=content.file_id)
    await state.set_state(BroadcastFlow.confirm)
    await message.answer(f"👁 <b>Предпросмотр</b> — так сообщение увидят пользователи ({KIND_LABELS[content.kind]}):")
    await send_content(bot, message.chat.id, content)
    await message.answer(f"👥 Получателей: <b>{count}</b>\n\nНачать рассылку?",
                         reply_markup=_kb(("✅ Начать рассылку", BroadcastCB(action="start")),
                                          ("❌ Отменить", BroadcastCB(action="cancel"))))


@router.callback_query(BroadcastCB.filter(F.action == "cancel"))
async def broadcast_cancel(call: CallbackQuery, state: FSMContext) -> None:
    await state.clear()
    await render(call, "✖️ Рассылка отменена. Сообщения никому не отправлены.",
                 _kb(("‹ Админ-панель", AdminCB(section="menu"))))


@router.callback_query(StateFilter(BroadcastFlow.confirm), BroadcastCB.filter(F.action == "start"))
async def broadcast_start(call: CallbackQuery, state: FSMContext, bot: Bot, broadcasts: BroadcastManager) -> None:
    d = await state.get_data()
    await state.clear()                                          # a second click finds no state → refused
    content = Content(d.get("kind", ""), d.get("text", ""), d.get("file_id"))
    admin = call.from_user.id
    progress_msg = await bot.send_message(admin, "🚀 Запускаю рассылку…")

    async def progress(st: Stats) -> None:
        try:
            await bot.edit_message_text(_stats_text(bid, st, "🚀 Идёт рассылка"), chat_id=admin,
                                        message_id=progress_msg.message_id,
                                        reply_markup=_kb(("⏹ Остановить", BroadcastCB(action="stop", broadcast_id=bid))))
        except TelegramAPIError:
            pass

    async def finished(st: Stats) -> None:
        title = {BroadcastStatus.COMPLETED: "✅ Рассылка завершена", BroadcastStatus.CANCELLED: "⏹ Рассылка остановлена",
                 BroadcastStatus.FAILED: "❌ Рассылка прервана ошибкой"}.get(st.status, "⚠️ Рассылка прервана")
        await bot.send_message(admin, _stats_text(bid, st, title))

    try:
        bid, total = await broadcasts.start(admin, content, progress, finished)
    except BroadcastError as e:
        await call.answer(str(e), show_alert=True)
        return
    await call.answer(f"Рассылка #{bid} запущена: {total} получателей")


@router.callback_query(BroadcastCB.filter(F.action == "start"))
async def broadcast_start_stale(call: CallbackQuery) -> None:
    await call.answer("Эта рассылка уже запущена или отменена", show_alert=True)


@router.callback_query(BroadcastCB.filter(F.action == "stop"))
async def broadcast_stop(call: CallbackQuery, callback_data: BroadcastCB, broadcasts: BroadcastManager) -> None:
    if broadcasts.stop(callback_data.broadcast_id):
        await call.answer("Останавливаю рассылку…")
    else:
        await call.answer("Эта рассылка уже завершена", show_alert=True)


@router.callback_query(BroadcastCB.filter(F.action == "history"))
async def broadcast_history(call: CallbackQuery, session: AsyncSession) -> None:
    rows = await history(session, 10)
    lines = [f"📜 <b>История рассылок</b>\n{DIV}"]
    for b in rows:
        preview = h((b.text or "").replace("\n", " ")[:60]) or "—"
        lines.append(f"#{b.id} · {b.created_at:%d.%m.%Y %H:%M} UTC · {KIND_LABELS.get(b.kind, b.kind)} · "
                     f"{STATUS_LABELS[b.status]}\n   «{preview}»\n"
                     f"   получателей {b.total} · ✅ {b.sent} · ❌ {b.failed} · 🚫 {b.blocked}")
    if not rows:
        lines.append("Рассылок пока не было.")
    await render(call, "\n".join(lines), _kb(("‹ Админ-панель", AdminCB(section="menu"))))
