"""Telegram Market bot entry point."""
from __future__ import annotations

import asyncio
import logging
import sys

from aiogram.types import BotCommand, MenuButtonWebApp, WebAppInfo
from aiohttp import web

from bot.app import create_bot, create_dispatcher
from config import get_settings
from database.engine import create_engine, create_sessionmaker
from database.migrate import upgrade_to_head
from database.repositories import UserRepository
from services.orders.workers import run_workers
from services.payments.effects import handle_outcome
from services.payments.webhook import create_webhook_app
from miniapp.api import Ctx as MiniAppCtx, setup_miniapp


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
    runner = None
    if settings.xrocket_enabled or settings.miniapp_enabled:
        async def on_outcome(outcome):
            await handle_outcome(outcome, dp["notifier"], dp["box"], settings)

        web_app = create_webhook_app(sessionmaker, settings, on_outcome)
        if settings.miniapp_enabled:
            setup_miniapp(web_app, MiniAppCtx(sessionmaker, settings, dp["payments"], dp["notifier"], dp["box"]))
        runner = web.AppRunner(web_app, access_log=None)
        await runner.setup()
        await web.TCPSite(runner, settings.webhook_listen_host, settings.webhook_listen_port).start()
        logging.getLogger(__name__).info(
            "web server on %s:%s (xRocket: %s, Mini App: %s)", settings.webhook_listen_host,
            settings.webhook_listen_port,
            ("TESTNET" if settings.xrocket_is_testnet else "MAINNET") if settings.xrocket_enabled else "off",
            "on" if settings.miniapp_enabled else "off")
    try:
        await bot.set_my_commands([BotCommand(command="start", description="Главное меню"),
                                   BotCommand(command="cancel", description="Отменить действие")])
        if settings.miniapp_enabled:
            await bot.set_chat_menu_button(menu_button=MenuButtonWebApp(
                text="Vladik shop", web_app=WebAppInfo(url=settings.miniapp_url)))
        await bot.delete_webhook(drop_pending_updates=False)
        await dp.start_polling(bot, allowed_updates=dp.resolve_used_update_types())
    finally:
        worker.cancel()
        if runner is not None:
            await runner.cleanup()
        await bot.session.close()
        await engine.dispose()


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except (KeyboardInterrupt, SystemExit):
        pass
