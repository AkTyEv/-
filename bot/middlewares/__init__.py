from __future__ import annotations

import logging
import time
from typing import Any, Awaitable, Callable

from aiogram import BaseMiddleware
from aiogram.types import CallbackQuery, Message, TelegramObject, Update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from database.repositories import UserRepository

log = logging.getLogger(__name__)


class DbSessionMiddleware(BaseMiddleware):
    """One DB transaction per update: commit on success, rollback on error."""

    def __init__(self, sessionmaker: async_sessionmaker[AsyncSession]):
        self.sessionmaker = sessionmaker

    async def __call__(self, handler: Callable[[TelegramObject, dict[str, Any]], Awaitable[Any]],
                       event: TelegramObject, data: dict[str, Any]) -> Any:
        async with self.sessionmaker() as session:
            data["session"] = session
            try:
                result = await handler(event, data)
                await session.commit()
                return result
            except Exception:
                await session.rollback()
                raise


class UserMiddleware(BaseMiddleware):
    """Registers/updates the user and blocks banned users."""

    async def __call__(self, handler, event: TelegramObject, data: dict[str, Any]) -> Any:
        tg_user = data.get("event_from_user")
        if tg_user is None or tg_user.is_bot:
            return None
        session: AsyncSession = data["session"]
        user, created = await UserRepository(session).upsert(tg_user.id, tg_user.username, tg_user.first_name)
        if created:
            log.info("new user registered: %s", tg_user.id)
        data["user"] = user
        if user.is_banned and tg_user.id not in data["settings"].admin_ids:
            if isinstance(event, Update):
                inner = event.callback_query or event.message
                if isinstance(inner, CallbackQuery):
                    await inner.answer("⛔ Доступ ограничен", show_alert=True)
                elif isinstance(inner, Message):
                    await inner.answer("⛔ Ваш доступ к магазину ограничен. Обратитесь в поддержку.")
            await session.commit()
            return None
        return await handler(event, data)


class ThrottlingMiddleware(BaseMiddleware):
    """Simple per-user rate limit to protect from flood."""

    def __init__(self, rate: float = 0.4):
        self.rate = rate
        self._last: dict[int, float] = {}

    async def __call__(self, handler, event: TelegramObject, data: dict[str, Any]) -> Any:
        tg_user = data.get("event_from_user")
        if tg_user:
            now = time.monotonic()
            if now - self._last.get(tg_user.id, 0) < self.rate:
                if isinstance(event, Update) and event.callback_query:
                    await event.callback_query.answer("Не так быстро 🙂")
                return None
            self._last[tg_user.id] = now
            if len(self._last) > 50_000:
                self._last.clear()
        return await handler(event, data)
