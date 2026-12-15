from __future__ import annotations

import logging

from aiogram import Bot, Dispatcher
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ParseMode
from aiogram.fsm.storage.memory import MemoryStorage
from aiogram.types import ErrorEvent
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from bot.handlers import accounts, common, crypto, fallback, gifts, orders, receipts, reviews, stars
from bot.handlers.admin import build_admin_router
from bot.middlewares import DbSessionMiddleware, ThrottlingMiddleware, UserMiddleware
from config import Settings
from services.broadcasts import BroadcastManager
from services.notifications import Notifier
from services.payments import PaymentRegistry
from utils.security import SecretBox

log = logging.getLogger(__name__)


def create_bot(settings: Settings) -> Bot:
    return Bot(settings.bot_token, default=DefaultBotProperties(parse_mode=ParseMode.HTML))


def create_dispatcher(settings: Settings, sessionmaker: async_sessionmaker[AsyncSession], bot: Bot,
                      storage=None) -> Dispatcher:
    dp = Dispatcher(storage=storage or MemoryStorage())
    dp["settings"] = settings
    dp["box"] = SecretBox(settings.encryption_key)
    dp["payments"] = PaymentRegistry(settings)
    dp["notifier"] = Notifier(bot, settings.admin_ids)
    dp["sessionmaker"] = sessionmaker
    dp["broadcasts"] = BroadcastManager(sessionmaker, bot)

    dp.update.outer_middleware(ThrottlingMiddleware())
    dp.update.outer_middleware(DbSessionMiddleware(sessionmaker))
    dp.update.outer_middleware(UserMiddleware())

    dp.include_router(build_admin_router())
    for module in (common, stars, accounts, gifts, crypto, orders, receipts, reviews, fallback):
        module.router._parent_router = None  # allow re-building the tree (tests, reloads)
        dp.include_router(module.router)

    @dp.errors()
    async def on_error(event: ErrorEvent) -> bool:
        log.exception("Unhandled error: %s", event.exception, exc_info=event.exception)
        update = event.update
        try:
            if update.callback_query:
                await update.callback_query.answer("⚠️ Произошла ошибка. Попробуйте ещё раз.", show_alert=True)
            elif update.message:
                await update.message.answer("⚠️ Произошла ошибка. Попробуйте ещё раз или откройте /start")
        except Exception:  # noqa: BLE001
            pass
        return True

    return dp
