"""«🎁 Telegram-подарки»: catalog, ordering, bank-transfer payment, manual delivery, admin management."""
from __future__ import annotations

import sqlite3
from decimal import Decimal

import pytest
from sqlalchemy import func, select

from database.models import Gift, Log, Order, OrderStatus, OrderType, Payment, PaymentStatus, Transaction
from database.repositories import GiftRepository, UserRepository
from services.bans import BanService
from services.orders.service import OrderError, OrderService

from .conftest import ADMIN_ID, OTHER_ID, USER_ID

A = dict(uid=ADMIN_ID, username="admin")
O = dict(uid=OTHER_ID, username="other")


async def seed(sessionmaker) -> dict[str, int]:
    async with sessionmaker() as s:
        repo = GiftRepository(s)
        ids = {}
        for emoji, title, stars, price in [("💝", "Сердце", 15, "120"), ("🌹", "Роза", 25, "200"),
                                           ("💍", "Кольцо", 100, "800")]:
            ids[title] = (await repo.create(emoji, title, stars, Decimal(price))).id
        await s.commit()
        return ids


async def set_active(sessionmaker, gift_id: int, active: bool) -> None:
    async with sessionmaker() as s:
        (await s.get(Gift, gift_id)).is_active = active
        await s.commit()


async def order_gift(harness, sessionmaker, gift_id: int, recipient: str = "@durov") -> int:
    await harness.message("/start")
    await harness.click(f"g:view:{gift_id}")
    await harness.click(harness.button("🎁 Выбрать"))
    await harness.message(recipient)
    await harness.click(harness.button("✅ Оформить заказ"))
    async with sessionmaker() as s:
        return (await s.scalar(select(Order).order_by(Order.id.desc()))).id


# ---------------- catalog ----------------
async def test_menu_and_catalog(harness, sessionmaker):
    ids = await seed(sessionmaker)
    await set_active(sessionmaker, ids["Роза"], False)
    await harness.message("/start")
    assert "🎁 Telegram-подарки" not in harness.buttons()               # lives inside «🛍 Магазин»
    await harness.click(harness.button("🛍 Магазин"))
    await harness.click(harness.buttons()["🎁 Telegram-подарки"])
    rows = list(harness.buttons())
    assert "💝 Сердце — 15 Stars — 120 ₸" in rows and "💍 Кольцо — 100 Stars — 800 ₸" in rows
    assert not any("Роза" in r for r in rows)                          # disabled gift hidden
    await harness.click(f"g:view:{ids['Роза']}")                      # and not openable directly
    assert harness.mock.alerts()[-1] == "Этот подарок сейчас недоступен"


# ---------------- full flow ----------------
async def test_full_order_payment_and_manual_delivery(harness, sessionmaker):
    ids = await seed(sessionmaker)
    await harness.message("/start")
    await harness.click(f"g:view:{ids['Сердце']}")
    assert "Stars: <b>15</b>" in harness.mock.last_text() and "120 ₸" in harness.mock.last_text()
    await harness.click(harness.button("🎁 Выбрать"))
    for bad in ["   ", "ab", "bad name", "@1abc", "https://t.me/", "@" + "a" * 40]:
        await harness.message(bad)
        assert "Некорректный username" in harness.mock.last_text(), bad
    await harness.message("@Durov")
    confirm = harness.mock.last_text()
    assert "💝 Сердце" in confirm and "@Durov" in confirm and "Итого: 120 ₸" in confirm and "15" in confirm
    btn = harness.button("✅ Оформить заказ")
    await harness.click(btn)
    await harness.click(btn)                                            # double tap
    async with sessionmaker() as s:
        orders = list(await s.scalars(select(Order)))
        assert len(orders) == 1
        o = orders[0]
        assert (o.type, o.gift_title, o.stars_amount, o.recipient_username, o.total, o.currency) == \
               (OrderType.GIFT, "💝 Сердце", 15, "Durov", Decimal("120.00"), "KZT")
    oid = o.id
    assert list(b for b in harness.buttons() if b.startswith("💳") or b.startswith("🚀")) == \
        ["💳 Перевод по реквизитам (KZT)"]
    await harness.click(f"o:pay:{oid}:manual:0")
    pay_text = harness.mock.last_text()
    assert "120 ₸" in pay_text and "Карта 0000" in pay_text and f"Заказ #{oid}" in pay_text
    await harness.click(f"o:paid:{oid}::0")
    await harness.click(f"o:paid:{oid}::0")                             # repeated «Я оплатил»
    notes = [t for t in harness.mock.sent_to(ADMIN_ID) if "проверьте поступление" in t]
    assert len(notes) == 1 and f"#{oid}" in notes[0] and "120 ₸" in notes[0]

    for data in [f"ao:confirm:{oid}", f"ao:deliver:{oid}"]:              # non-admins can't confirm/complete
        await harness.click(data, **O)
        await harness.click(data)
    async with sessionmaker() as s:
        assert (await s.get(Order, oid)).status == OrderStatus.AWAITING_CONFIRMATION

    await harness.click(f"ao:confirm:{oid}", **A)
    await harness.click(f"ao:confirm:{oid}", **A)                       # repeated confirmation
    assert "уже обработан" in harness.mock.alerts()[-1]
    async with sessionmaker() as s:
        assert (await s.get(Order, oid)).status == OrderStatus.PAID
        assert await s.scalar(select(func.count(Transaction.id))) == 1
    admin_note = [t for t in harness.mock.sent_to(ADMIN_ID) if "Оплачен подарок" in t][-1]
    for part in [f"#{oid}", "💝 Сердце", "Stars: <b>15</b>", "120 ₸", "@Durov"]:
        assert part in admin_note, part
    assert any("Оплата подтверждена" in t and f"#{oid}" in t for t in harness.mock.sent_to(USER_ID))
    assert not any(f"Заказ #{oid} выполнен" in t for t in harness.mock.sent_to(USER_ID))  # nothing automatic

    await harness.click(f"ao:view:{oid}", **A)
    assert "🎁 Отметить как выполненный" in harness.buttons()
    await harness.click(f"ao:deliver:{oid}", **A)
    await harness.click(f"ao:deliver:{oid}", **A)                       # repeated completion
    assert "уже выполнен" in harness.mock.alerts()[-1]
    async with sessionmaker() as s:
        o = await s.get(Order, oid)
        assert o.status == OrderStatus.COMPLETED and o.completed_at is not None
        assert await s.scalar(select(func.count(Log.id)).where(Log.action == "gift_delivered")) == 1
    done = [t for t in harness.mock.sent_to(USER_ID) if f"Заказ #{oid} выполнен" in t]
    assert len(done) == 1 and "💝 Сердце" in done[0] and "@Durov" in done[0]


async def test_gift_order_offers_only_bank_transfer(sessionmaker, settings):
    from aiogram import Bot

    from bot.app import create_dispatcher

    from .conftest import Harness, MockSession
    xs = settings.model_copy(update={"xrocket_api_token": "t", "xrocket_webhook_secret": "s",
                                     "xrocket_api_base_url": "http://127.0.0.1:9"})
    mock = MockSession()
    h = Harness(create_dispatcher(xs, sessionmaker, Bot("123456:TEST-TOKEN", session=mock)), None, mock)
    h.bot = Bot("123456:TEST-TOKEN", session=mock)
    ids = await seed(sessionmaker)
    oid = await order_gift(h, sessionmaker, ids["Роза"])
    methods = [b for b in h.buttons() if b.startswith(("💳", "🚀"))]
    assert methods == ["💳 Перевод по реквизитам (KZT)"]               # xRocket not offered for gifts
    await h.click(f"o:pay:{oid}:xrocket:0")                            # and refused if forced
    assert h.mock.alerts()[-1] == "Оплата недоступна"
    async with sessionmaker() as s:
        assert await s.scalar(select(func.count(Payment.id))) == 0


# ---------------- availability, price, amount ----------------
async def test_gift_disabled_during_checkout(harness, sessionmaker):
    ids = await seed(sessionmaker)
    await harness.message("/start")
    await harness.click(f"g:view:{ids['Кольцо']}")
    await harness.click(harness.button("🎁 Выбрать"))
    await harness.message("durov")
    await set_active(sessionmaker, ids["Кольцо"], False)               # admin disables it now
    await harness.click(harness.button("✅ Оформить заказ"))
    assert "недоступен" in harness.mock.last_text()
    async with sessionmaker() as s:
        assert await s.scalar(select(func.count(Order.id))) == 0


async def test_price_changed_after_confirmation_screen(harness, sessionmaker):
    ids = await seed(sessionmaker)
    await harness.message("/start")
    await harness.click(f"g:view:{ids['Сердце']}")
    await harness.click(harness.button("🎁 Выбрать"))
    await harness.message("durov")
    async with sessionmaker() as s:
        (await s.get(Gift, ids["Сердце"])).price = Decimal("150")
        await s.commit()
    await harness.click(harness.button("✅ Оформить заказ"))
    assert "Цена подарка изменилась" in harness.mock.last_text()
    async with sessionmaker() as s:
        assert await s.scalar(select(func.count(Order.id))) == 0


async def test_tampered_payment_amount_refused(harness, sessionmaker):
    ids = await seed(sessionmaker)
    oid = await order_gift(harness, sessionmaker, ids["Сердце"])
    await harness.click(f"o:pay:{oid}:manual:0")
    async with sessionmaker() as s:
        (await s.scalar(select(Payment))).amount = Decimal("1.00")
        await s.commit()
    await harness.click(f"o:paid:{oid}::0")
    assert "не совпадает" in harness.mock.alerts()[-1]
    await harness.click(f"ao:confirm:{oid}", **A)
    assert "не совпадает" in harness.mock.alerts()[-1]
    async with sessionmaker() as s:
        assert (await s.get(Order, oid)).status == OrderStatus.PENDING_PAYMENT


async def test_service_rules(session, settings):
    async def mk(title, active=True):
        g = await GiftRepository(session).create("🎁", title, 25, Decimal("200"))
        g.is_active = active
        await session.flush()
        return g
    user, _ = await UserRepository(session).upsert(USER_ID, "buyer", "B")
    svc = OrderService(session, settings)
    g, off = await mk("Подарок"), await mk("Скрытый", False)
    o1 = await svc.create_gift_order(user, g.id, "durov", "k1", expected_price=Decimal("200"))
    assert (await svc.create_gift_order(user, g.id, "durov", "k1")).id == o1.id          # idempotent
    with pytest.raises(OrderError, match="недоступен"):
        await svc.create_gift_order(user, off.id, "durov", "k2")
    with pytest.raises(OrderError, match="недоступен"):
        await svc.create_gift_order(user, 999, "durov", "k3")
    with pytest.raises(OrderError, match="Цена"):
        await svc.create_gift_order(user, g.id, "durov", "k4", expected_price=Decimal("199"))
    await BanService(session).ban(USER_ID, "спам", "forever", ADMIN_ID, [ADMIN_ID])
    with pytest.raises(OrderError, match="ограничен"):
        await svc.create_gift_order(user, g.id, "durov", "k5")
    g.title = "Переименован"                                            # order keeps a snapshot
    await session.flush()
    await session.refresh(o1)
    assert o1.gift_title == "🎁 Подарок"


# ---------------- bans ----------------
async def test_banned_user_cannot_order_gifts(harness, sessionmaker):
    ids = await seed(sessionmaker)
    await harness.message("/start")
    async with sessionmaker() as s:
        await BanService(s).ban(USER_ID, "спам", "forever", ADMIN_ID, [ADMIN_ID])
        await s.commit()
    await harness.click("m:gifts")
    await harness.click(f"g:view:{ids['Сердце']}")
    await harness.click(f"g:pick:{ids['Сердце']}")
    assert all("ограничен" in a for a in harness.mock.alerts()[-3:])
    async with sessionmaker() as s:
        assert await s.scalar(select(func.count(Order.id))) == 0


async def test_ban_after_order_blocks_paid_report(harness, sessionmaker):
    ids = await seed(sessionmaker)
    oid = await order_gift(harness, sessionmaker, ids["Сердце"])
    await harness.click(f"o:pay:{oid}:manual:0")
    async with sessionmaker() as s:
        await BanService(s).ban(USER_ID, "спам", "forever", ADMIN_ID, [ADMIN_ID])
        await s.commit()
    await harness.click(f"o:paid:{oid}::0")
    async with sessionmaker() as s:
        assert (await s.get(Order, oid)).status == OrderStatus.PENDING_PAYMENT


# ---------------- reject with reason ----------------
async def test_admin_rejects_with_reason(harness, sessionmaker):
    ids = await seed(sessionmaker)
    oid = await order_gift(harness, sessionmaker, ids["Роза"])
    await harness.click(f"o:pay:{oid}:manual:0")
    await harness.click(f"o:paid:{oid}::0")
    await harness.click(f"ao:reject_reason:{oid}", **O)                 # non-admin
    await harness.click(f"ao:reject_reason:{oid}", **A)
    await harness.message("x" * 301, **A)
    assert "от 1 до 300" in harness.mock.last_text()
    await harness.message("Получатель скрыл подарки в настройках", **A)
    assert any("отклонён" in t and "Получатель скрыл подарки" in t for t in harness.mock.sent_to(USER_ID))
    async with sessionmaker() as s:
        assert (await s.get(Order, oid)).status == OrderStatus.CANCELLED
        assert (await s.scalar(select(Payment))).status == PaymentStatus.REJECTED
    await harness.click(f"ao:reject_reason:{oid}", **A)
    assert "уже обработан" in harness.mock.alerts()[-1]


# ---------------- admin management ----------------
async def test_admin_manages_catalog(harness, sessionmaker):
    await harness.click("a:gifts:0:0", **A)
    await harness.click(harness.button("➕ Добавить подарок"), **A)
    await harness.message("🧁", **A)
    await harness.message("Капкейк", **A)
    await harness.message("0", **A)
    assert "Некорректное значение" in harness.mock.last_text()
    await harness.message("30", **A)
    await harness.message("abc", **A)
    assert "Некорректное значение" in harness.mock.last_text()
    await harness.message("240", **A)
    assert "Подарок добавлен" in harness.mock.last_text()
    async with sessionmaker() as s:
        g = await s.scalar(select(Gift))
        assert (g.emoji, g.title, g.stars, g.price, g.is_active) == ("🧁", "Капкейк", 30, Decimal("240.00"), True)
    for field, value in [("title", "Кекс"), ("price", "260"), ("stars", "35"), ("emoji", "🍰")]:
        await harness.click(f"ag:edit:{g.id}:{field}:0", **A)
        await harness.message(value, **A)
        assert "✅ Изменено" in harness.mock.last_text()
    await harness.message("/start")
    await harness.click("m:gifts")
    assert "🍰 Кекс — 35 Stars — 260 ₸" in harness.buttons()
    await harness.click(f"ag:toggle:{g.id}::0", **A)
    await harness.click("m:gifts")
    assert not any("Кекс" in b for b in harness.buttons())
    oid = None
    await harness.click(f"ag:toggle:{g.id}::0", **A)
    oid = await order_gift(harness, sessionmaker, g.id)
    await harness.click("ag:orders:0::0", **A)
    assert any(f"#{oid}" in b for b in harness.buttons())


async def test_admin_functions_denied_to_users(harness, sessionmaker):
    ids = await seed(sessionmaker)
    await harness.message("/start", **O)
    for data in ["a:gifts:0:0", "ag:new:0::0", f"ag:toggle:{ids['Сердце']}::0",
                 f"ag:edit:{ids['Сердце']}:price:0", "ag:orders:0::0", f"ag:view:{ids['Сердце']}::0"]:
        await harness.click(data, **O)
        assert harness.mock.alerts()[-1].startswith("Кнопка устарела"), data
    async with sessionmaker() as s:
        g = await s.get(Gift, ids["Сердце"])
        assert g.is_active and g.price == Decimal("120.00")


# ---------------- migration ----------------
def test_migration_seeds_catalog_and_keeps_data(tmp_path):
    from alembic import command

    from database.migrate import alembic_config, upgrade_to_head
    db = tmp_path / "market.db"
    url = f"sqlite+aiosqlite:///{db}"
    command.upgrade(alembic_config(url), "0006")
    con = sqlite3.connect(db)
    con.execute("insert into users(id,telegram_id,is_banned,last_seen_at,created_at) values(1,5,0,'2026-01-01','2026-01-01')")
    con.execute("insert into orders(id,user_id,type,status,stars_amount,recipient_username,amount,discount,total,currency,"
                "idempotency_key,updated_at,created_at) values(1,1,'stars','completed',100,'durov',800,0,800,'KZT','k',"
                "'2026-01-01','2026-01-01')")
    con.commit()
    con.close()
    assert upgrade_to_head(url) is not None                            # backup before 0007
    con = sqlite3.connect(db)
    assert con.execute("select id,type,status,total from orders").fetchall() == [(1, "stars", "completed", 800)]
    gifts = con.execute("select emoji,title,stars,price from gifts order by sort_order").fetchall()
    assert len(gifts) == 10 and gifts[0] == ("💝", "Сердце", 15, 120) and gifts[-1] == ("💍", "Кольцо", 100, 800)
    con.close()
