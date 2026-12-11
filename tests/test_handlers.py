from __future__ import annotations

from decimal import Decimal

from sqlalchemy import select

from database.models import Order, OrderStatus, Product, ProductStatus, User
from services.admin import AdminService
from utils.security import SecretBox

from .conftest import ADMIN_ID, OTHER_ID, USER_ID

MAIN_BUTTONS = ["🛍 Магазин", "📦 Мои заказы", "👤 Профиль", "🎁 Промокоды", "⭐ Отзывы", "💬 Поддержка"]


async def add_product(sessionmaker, settings, country="USA", price="300"):
    async with sessionmaker() as s:
        p = await AdminService(s, SecretBox(settings.encryption_key)).add_product(
            ADMIN_ID, title="Аккаунт США", country=country, region="NY", characteristics="2018, Premium",
            description="Чистый аккаунт", price=Decimal(price), category_name=None)
        await s.commit()
        return p.id


async def test_start_registers_user_and_shows_menu(harness, sessionmaker):
    await harness.message("/start")
    assert "Добро пожаловать в Telegram Market!" in harness.mock.last_text()
    buttons = harness.buttons()
    for b in MAIN_BUTTONS:
        assert b in buttons
    assert "🛠 Админ-панель" not in buttons
    async with sessionmaker() as s:
        user = await s.scalar(select(User).where(User.telegram_id == USER_ID))
        assert user is not None and user.username == "buyer_one"


async def test_all_main_buttons_respond(harness):
    await harness.message("/start")
    menu = harness.buttons()
    for name in MAIN_BUTTONS:
        before = len(harness.mock.texts())
        await harness.click(menu[name])
        assert len(harness.mock.texts()) == before + 1, name
        assert not harness.mock.alerts(), name
        assert "ошибка" not in harness.mock.last_text().lower()


async def test_stars_full_flow_with_manual_confirmation(harness, sessionmaker):
    await harness.message("/start")
    await harness.click(harness.button("🛍 Магазин"))
    await harness.click(harness.button("⭐ Telegram Stars"))
    assert "Курс" in harness.mock.last_text()
    await harness.click(harness.button("✏️ Своё"))
    await harness.message("10")  # below minimum
    assert "❌" in harness.mock.last_text()
    await harness.message("200")
    await harness.message("bad name!")
    assert "Некорректный username" in harness.mock.last_text()
    await harness.message("@durov")
    text = harness.mock.last_text()
    assert "@durov" in text and "300" in text  # 200 * 1.50
    confirm = harness.button("✅ Подтвердить")
    await harness.click(confirm)
    await harness.click(confirm)  # double tap must not create a second order
    async with sessionmaker() as s:
        orders = list(await s.scalars(select(Order)))
    assert len(orders) == 1 and orders[0].stars_amount == 200
    order_id = orders[0].id

    await harness.click(f"o:pay:{order_id}:manual:0")
    assert "Карта 0000" in harness.mock.last_text()
    await harness.click(harness.button("✅ Я оплатил"))
    await harness.photo()                                           # receipt
    assert any("проверьте поступление" in t for t in harness.mock.sent_to(ADMIN_ID))

    # non-admin cannot confirm payment
    await harness.click(f"ao:confirm:{order_id}", uid=OTHER_ID, username="hacker")
    async with sessionmaker() as s:
        assert (await s.get(Order, order_id)).status == OrderStatus.AWAITING_CONFIRMATION

    await harness.click(f"ao:confirm:{order_id}", uid=ADMIN_ID, username="admin")
    await harness.click(f"ao:confirm:{order_id}", uid=ADMIN_ID, username="admin")  # repeated
    assert any("уже обработан" in a for a in harness.mock.alerts())
    assert any("Нужно отправить звёзды" in t for t in harness.mock.sent_to(ADMIN_ID))
    assert any("Оплата подтверждена" in t for t in harness.mock.sent_to(USER_ID))

    await harness.click(f"ao:deliver:{order_id}", uid=ADMIN_ID, username="admin")
    assert any("выполнен" in t for t in harness.mock.sent_to(USER_ID))
    async with sessionmaker() as s:
        assert (await s.get(Order, order_id)).status == OrderStatus.COMPLETED


async def test_account_purchase_reservation_and_delivery(harness, sessionmaker, settings):
    pid = await add_product(sessionmaker, settings)
    await harness.message("/start")
    await harness.click(harness.button("🛍 Магазин"))
    await harness.click(harness.button("📱 Telegram Accounts"))
    assert "В наличии: <b>1</b>" in harness.mock.last_text()
    await harness.click(harness.button("🌍 USA"))
    await harness.click(harness.button("USA ·"))
    card = harness.mock.last_text()
    assert "Аккаунт США" in card
    await harness.click(harness.button("🛒 Купить"))
    await harness.click(harness.button("✅ Подтвердить"))

    async with sessionmaker() as s:
        product = await s.get(Product, pid)
        order = await s.scalar(select(Order))
        assert product.status == ProductStatus.RESERVED and order.product_id == pid

    # second user cannot buy the reserved account
    await harness.message("/start", uid=OTHER_ID, username="second")
    await harness.click(f"cat:buy::0:{pid}", uid=OTHER_ID, username="second")
    assert harness.mock.alerts()[-1] == "Товар уже недоступен"

    await harness.click(f"o:pay:{order.id}:manual:0")
    await harness.click(harness.button("✅ Я оплатил"))
    await harness.photo()                                           # receipt
    await harness.click(f"ao:confirm:{order.id}", uid=ADMIN_ID, username="admin")
    to_user = harness.mock.sent_to(USER_ID)
    assert any(f"заказ #{order.id}" in t and "Менеджер свяжется" in t for t in to_user)
    assert not any("Данные для входа" in t or "пароль" in t.lower() for t in to_user)
    assert any("нужна ручная передача" in t for t in harness.mock.sent_to(ADMIN_ID))
    async with sessionmaker() as s:
        assert (await s.get(Product, pid)).status == ProductStatus.SOLD
        assert (await s.get(Order, order.id)).status == OrderStatus.PAID
    await harness.click(f"ao:deliver:{order.id}", uid=OTHER_ID, username="hacker")   # non-admin ignored
    await harness.click(f"ao:deliver:{order.id}", uid=ADMIN_ID, username="admin")
    assert any("выполнен" in t for t in harness.mock.sent_to(USER_ID))
    async with sessionmaker() as s:
        assert (await s.get(Order, order.id)).status == OrderStatus.COMPLETED


async def test_user_cancel_releases(harness, sessionmaker, settings):
    pid = await add_product(sessionmaker, settings)
    await harness.message("/start")
    await harness.click(f"cat:buy::0:{pid}")
    await harness.click(harness.button("✅ Подтвердить"))
    await harness.click(harness.button("✖️ Отменить заказ"))
    assert "отменён" in harness.mock.last_text()
    async with sessionmaker() as s:
        assert (await s.get(Product, pid)).status == ProductStatus.AVAILABLE


async def test_search(harness, sessionmaker, settings):
    await add_product(sessionmaker, settings, country="Germany")
    await harness.message("/start")
    await harness.click("cat:search::0:0")
    await harness.message("germ")
    assert "Найдено: <b>1</b>" in harness.mock.last_text()
    await harness.click("cat:search::0:0")
    await harness.message("zzz")
    assert "Ничего не найдено" in harness.mock.last_text()


async def test_admin_access_control(harness):
    await harness.message("/admin")
    assert "Админ-панель" not in harness.mock.last_text()
    await harness.click("a:stats:0:0")
    assert harness.mock.alerts()[-1].startswith("Кнопка устарела")
    await harness.message("/start", uid=ADMIN_ID, username="admin")
    assert "🛠 Админ-панель" in harness.buttons()
    await harness.message("/admin", uid=ADMIN_ID, username="admin")
    assert "Админ-панель" in harness.mock.last_text()


async def test_admin_sections_open(harness, sessionmaker, settings):
    await add_product(sessionmaker, settings)
    await harness.message("/admin", uid=ADMIN_ID, username="admin")
    sections = harness.buttons()
    for name, data in sections.items():
        if data.startswith("a:"):
            await harness.click(data, uid=ADMIN_ID, username="admin")
            assert not harness.mock.alerts(), name
            await harness.message("/admin", uid=ADMIN_ID, username="admin")


async def test_admin_add_product_and_edit_price(harness, sessionmaker):
    a = dict(uid=ADMIN_ID, username="admin")
    await harness.click("a:add_product:0:0", **a)
    for value in ["Аккаунт Индия", "India", "Mumbai"]:
        await harness.message(value, **a)
    await harness.click("cf:skip:0", **a)  # category
    await harness.message("2020, чистый", **a)
    await harness.click("cf:skip:0", **a)  # description
    await harness.message("abc", **a)
    assert "Некорректная цена" in harness.mock.last_text()
    await harness.message("199.90", **a)
    assert "Сохранить?" in harness.mock.last_text() and "вручную" in harness.mock.last_text()
    assert not any("пароль" in t.lower() or "session" in t for t in harness.mock.texts())
    await harness.click("cf:add_product:1", **a)
    assert "Товар добавлен" in harness.mock.last_text()
    async with sessionmaker() as s:
        p = await s.scalar(select(Product))
        assert p.country == "India" and p.price == Decimal("199.90") and p.secret_data is None
        assert p.delivery_mode.value == "manual"
    await harness.click(f"a:price:0:{p.id}", **a)
    await harness.message("250", **a)
    await harness.click(f"a:delete:0:{p.id}", **a)
    async with sessionmaker() as s:
        p = await s.get(Product, p.id)
        assert p.price == Decimal("250") and p.status == ProductStatus.DELETED


async def test_promocode_flow(harness, sessionmaker):
    a = dict(uid=ADMIN_ID, username="admin")
    await harness.click("a:promo_new:0:0", **a)
    for v in ["WELCOME", "20", "0", "7"]:
        await harness.message(v, **a)
    assert "создан" in harness.mock.last_text()
    await harness.message("/start")
    await harness.click("m:promo_enter")
    await harness.message("nope")
    assert "недействителен" in harness.mock.last_text()
    await harness.message("welcome")
    assert "активирован" in harness.mock.last_text()
    await harness.click("st:pack:100")
    await harness.message("durov")
    assert "WELCOME" in harness.mock.last_text() and "120" in harness.mock.last_text()


async def test_ban_blocks_user(harness):
    await harness.message("/start")
    await harness.click(f"bn:new:{USER_ID}:0:", uid=ADMIN_ID, username="admin")
    await harness.message("спам", uid=ADMIN_ID, username="admin")
    await harness.click(f"bn:dur:{USER_ID}:0:forever", uid=ADMIN_ID, username="admin")
    await harness.message("/start")
    assert "ограничен" in harness.mock.last_text()
    await harness.click(f"bn:new:{ADMIN_ID}:0:", uid=ADMIN_ID, username="admin")
    assert "Нельзя" in harness.mock.alerts()[-1]


async def test_foreign_order_hidden(harness, sessionmaker):
    await harness.message("/start")
    await harness.click("st:pack:100")
    await harness.message("durov")
    await harness.click(harness.button("✅ Подтвердить"))
    async with sessionmaker() as s:
        oid = (await s.scalar(select(Order))).id
    await harness.click(f"o:view:{oid}::0", uid=OTHER_ID, username="other")
    assert harness.mock.alerts()[-1] == "Заказ не найден"
    await harness.click(f"o:cancel:{oid}::0", uid=OTHER_ID, username="other")
    async with sessionmaker() as s:
        assert (await s.get(Order, oid)).status == OrderStatus.PENDING_PAYMENT


async def test_prices_shown_in_tenge(harness, sessionmaker, settings):
    await add_product(sessionmaker, settings, price="15000")
    await harness.message("/start")
    await harness.click("cat:list::0:0")
    assert any("15 000 ₸" in b for b in harness.buttons())
    await harness.click(harness.button("USA ·"))
    assert "15 000 ₸" in harness.mock.last_text()
    await harness.click("a:products:0:0", uid=ADMIN_ID, username="admin")
    assert any("15 000 ₸" in b for b in harness.buttons())
    for t in harness.mock.texts():
        assert "₽" not in t and "RUB" not in t
