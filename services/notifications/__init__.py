from __future__ import annotations

import asyncio
import logging

from aiogram import Bot
from aiogram.exceptions import TelegramAPIError, TelegramForbiddenError, TelegramRetryAfter
from aiogram.types import InlineKeyboardMarkup

log = logging.getLogger(__name__)


class Notifier:
    def __init__(self, bot: Bot, admin_ids: list[int]):
        self.bot = bot
        self.admin_ids = admin_ids

    async def send(self, chat_id: int, text: str, markup: InlineKeyboardMarkup | None = None) -> bool:
        for _ in range(3):
            try:
                await self.bot.send_message(chat_id, text, reply_markup=markup)
                return True
            except TelegramRetryAfter as e:
                await asyncio.sleep(e.retry_after)
            except TelegramForbiddenError:
                return False
            except TelegramAPIError as e:
                log.warning("send to %s failed: %s", chat_id, e)
                return False
        return False

    async def admins(self, text: str, markup: InlineKeyboardMarkup | None = None) -> int:
        """Send to every admin; returns how many admins actually received the message."""
        delivered = 0
        for admin_id in self.admin_ids:
            if await self.send(admin_id, text, markup):
                delivered += 1
        return delivered

    async def broadcast(self, chat_ids: list[int], text: str) -> tuple[int, int]:
        ok = fail = 0
        for cid in chat_ids:
            if await self.send(cid, text):
                ok += 1
            else:
                fail += 1
            await asyncio.sleep(0.05)  # stay under Telegram limits (~30 msg/s)
        return ok, fail
