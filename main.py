"""Telegram Market bot entry point."""
from __future__ import annotations

import asyncio
import logging
import sys

from aiogram.types import BotCommand

from bot.app import create_bot, create_dispatcher
from config import get_settings
from database.engine import create_engine, create_sessionmaker
from database.migrate import upgrade_to_head
from database.repositories import UserRepository
from services.orders.workers import run_workers


async def main() -> None:
    logging.basicConfig(level=logging.INFO, stream=sys.stdout,
                        format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    settings = get_settings()
    await asyncio.to_thread(upgrade_to_head, settings.database_url)

    engine = create_engine(settings.database_url)
    sessionmaker = create_sessionmaker(engine)
    async with sessionmaker() as session:
        await UserRepository(session).sync_admins(settings.admin_ids)
        await session.commit()

    bot = create_bot(settings)
    dp = create_dispatcher(settings, sessionmaker, bot)
    worker = asyncio.create_task(run_workers(sessionmaker, settings, dp["payments"], dp["notifier"], dp["box"]))
    try:
        await bot.set_my_commands([BotCommand(command="start", description="Главное меню"),
                                   BotCommand(command="cancel", description="Отменить действие")])
        await bot.delete_webhook(drop_pending_updates=False)
        await dp.start_polling(bot, allowed_updates=dp.resolve_used_update_types())
    finally:
        worker.cancel()
        await bot.session.close()
        await engine.dispose()


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except (KeyboardInterrupt, SystemExit):
        pass
