"""Main menu and «🛍 Магазин» navigation."""
from __future__ import annotations

from decimal import Decimal

from database.repositories import GiftRepository

from .conftest import ADMIN_ID, OTHER_ID

A = dict(uid=ADMIN_ID, username="admin")
USER_MAIN = ["🛍 Магазин", "📦 Мои заказы", "👤 Профиль", "🎁 Промокоды", "⭐ Отзывы", "💬 Поддержка"]
SHOP = ["⭐ Telegram Stars", "📱 Telegram Accounts", "🎁 Telegram-подарки", "₿ Криптовалюта", "◀️ Назад"]


async def test_main_menu_exact_buttons(harness):
    await harness.message("/start")
    assert list(harness.buttons()) == USER_MAIN                       # no Stars/Accounts/gifts, no admin
    await harness.message("/start", **A)
    assert list(harness.buttons()) == USER_MAIN + ["🛠 Админ-панель"]   # admin only for ADMIN_IDS
    await harness.message("/start", uid=OTHER_ID, username="other")
    assert "🛠 Админ-панель" not in harness.buttons()


async def test_shop_menu_and_back_to_main(harness):
    await harness.message("/start")
    await harness.click(harness.button("🛍 Магазин"))
    assert "Магазин" in harness.mock.last_text() and list(harness.buttons()) == SHOP
    await harness.click(harness.button("◀️ Назад"))
    assert "Добро пожаловать" in harness.mock.last_text() and list(harness.buttons()) == USER_MAIN


async def test_each_catalog_opens_and_back_returns_to_shop(harness, sessionmaker):
    async with sessionmaker() as s:
        await GiftRepository(s).create("💝", "Сердце", 15, Decimal("120"))
        await s.commit()
    expect = {"⭐ Telegram Stars": ("Курс", "⭐ 50"),
              "📱 Telegram Accounts": ("Telegram Accounts", "📋 Все аккаунты"),
              "🎁 Telegram-подарки": ("Telegram-подарки", "💝 Сердце — 15 Stars — 120 ₸"),
              "₿ Криптовалюта": ("Криптовалюта", "💵 USDT")}
    await harness.message("/start")
    for name, (text_part, button_part) in expect.items():
        await harness.click(harness.button("🛍 Магазин"))
        await harness.click(harness.button(name))
        assert text_part in harness.mock.last_text(), name
        assert any(b.startswith(button_part) for b in harness.buttons()), name
        assert not harness.mock.alerts(), name
        await harness.click(harness.button("◀️ Назад в магазин"))
        assert list(harness.buttons()) == SHOP, name                  # «Назад» → Shop, not main menu
        await harness.click(harness.button("◀️ Назад"))
        assert list(harness.buttons()) == USER_MAIN, name


async def test_old_direct_callbacks_still_work(harness):
    """Buttons from old messages (m:stars / m:accounts / m:gifts) keep working after the menu change."""
    await harness.message("/start")
    for section, part in [("stars", "Курс"), ("accounts", "Telegram Accounts"), ("gifts", "Telegram-подарки")]:
        await harness.click(f"m:{section}")
        assert part in harness.mock.last_text(), section
    assert not harness.mock.alerts()


async def test_main_menu_sections_still_work(harness):
    await harness.message("/start")
    menu = harness.buttons()
    for name in USER_MAIN[1:]:
        before = len(harness.mock.texts())
        await harness.click(menu[name])
        assert len(harness.mock.texts()) == before + 1 and not harness.mock.alerts(), name
    await harness.message("/start", **A)
    await harness.click(harness.button("🛠 Админ-панель"), **A)
    assert "Админ-панель" in harness.mock.last_text()
    await harness.click("m:admin", uid=OTHER_ID, username="other")     # non-admin can't open it
    assert harness.mock.alerts()[-1].startswith("Кнопка устарела")
