from __future__ import annotations

from aiogram.exceptions import TelegramBadRequest
from aiogram.types import CallbackQuery, InlineKeyboardMarkup, Message


async def render(event: Message | CallbackQuery, text: str, markup: InlineKeyboardMarkup | None = None) -> None:
    """Edit the current screen for callbacks (smooth navigation), send a new message otherwise."""
    if isinstance(event, CallbackQuery):
        msg = event.message
        try:
            if isinstance(msg, Message):
                await msg.edit_text(text, reply_markup=markup, disable_web_page_preview=True)
            else:
                await event.bot.send_message(event.from_user.id, text, reply_markup=markup)
        except TelegramBadRequest as e:
            if "message is not modified" not in str(e):
                await event.bot.send_message(event.from_user.id, text, reply_markup=markup)
        try:
            await event.answer()
        except TelegramBadRequest:
            pass
        return
    await event.answer(text, reply_markup=markup, disable_web_page_preview=True)
