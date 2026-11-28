from aiogram.filters import BaseFilter
from aiogram.types import CallbackQuery, Message, TelegramObject

from config import Settings


class IsAdmin(BaseFilter):
    """Admin access is granted strictly by Telegram ID from ADMIN_IDS."""

    async def __call__(self, event: TelegramObject, settings: Settings) -> bool:
        user = getattr(event, "from_user", None)
        return bool(user and user.id in settings.admin_ids)


__all__ = ["IsAdmin", "Message", "CallbackQuery"]
