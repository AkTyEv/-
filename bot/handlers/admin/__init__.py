from aiogram import Router

from bot.filters import IsAdmin

from . import bans, broadcast, catalog, crypto, gifts, manual_payment, marketing, orders, panel, reviews, users


def build_admin_router() -> Router:
    router = Router(name="admin")
    router.message.filter(IsAdmin())
    router.callback_query.filter(IsAdmin())
    for module in (panel, orders, catalog, users, marketing, reviews, bans, manual_payment, gifts, broadcast, crypto):
        module.router._parent_router = None  # allow re-building the tree (tests, reloads)
        router.include_router(module.router)
    return router
