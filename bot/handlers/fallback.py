from aiogram import Router
from aiogram.types import CallbackQuery, Message

from bot.keyboards.main import back

router = Router(name="fallback")


@router.message()
async def unknown_message(message: Message) -> None:
    await message.answer("🤔 Не понял команду. Откройте меню:", reply_markup=back("home", "🏠 Главное меню"))


@router.callback_query()
async def unknown_callback(call: CallbackQuery) -> None:
    await call.answer("Кнопка устарела. Откройте /start", show_alert=True)
