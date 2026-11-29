from __future__ import annotations

import re
import sqlite3
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

import asyncio
from datetime import timedelta
from decimal import Decimal

import pytest

from database.models import OrderStatus, PaymentStatus, ProductStatus, Transaction, utcnow
from database.repositories import OrderRepository, ProductRepository, PromocodeRepository, UserRepository
from services.admin import AdminService
from services.fragment import stars_purchase_url
from services.orders.service import OrderError, OrderService
from utils.security import SecretBox
from utils.validators import parse_positive_int, parse_price, parse_promo_code, parse_username
from sqlalchemy import func, select


async def make_user(session, tg=2000, username="buyer"):
    user, _ = await UserRepository(session).upsert(tg, username, "Buyer")
    await session.flush()
    return user


async def make_product(session, settings, price="100"):
    return await AdminService(session, SecretBox(settings.encryption_key)).add_product(
        1, title="US account", country="USA", region="NY", characteristics="2019", description="d",
        price=Decimal(price), category_name="Old")


async def test_registration_is_idempotent(session):
    repo = UserRepository(session)
    u1, created1 = await repo.upsert(1, "a", "A")
    u2, created2 = await repo.upsert(1, "b", "B")
    assert created1 and not created2 and u1.id == u2.id and u2.username == "b"


async def test_new_products_store_no_credentials(session, settings):
    p = await make_product(session, settings)
    assert p.secret_data is None and p.delivery_mode.value == "manual"
    assert p.category.name == "Old" and p.sku.startswith("ACC-")


async def test_stars_order_price_and_idempotency(session, settings):
    user = await make_user(session)
    svc = OrderService(session, settings)
    o1 = await svc.create_stars_order(user, 100, "durov", "k1")
    o2 = await svc.create_stars_order(user, 100, "durov", "k1")
    assert o1.id == o2.id
    assert o1.total == Decimal("150.00") and o1.status == OrderStatus.PENDING_PAYMENT
    with pytest.raises(OrderError):
        await svc.create_stars_order(user, 10, "durov", "k2")


async def test_account_reservation_prevents_double_sale(session, settings):
    p = await make_product(session, settings)
    a = await make_user(session, 1, "a")
    b = await make_user(session, 2, "b")
    svc = OrderService(session, settings)
    order = await svc.create_account_order(a, p.id, "a1")
    await session.refresh(p)
    assert p.status == ProductStatus.RESERVED
    with pytest.raises(OrderError):
        await svc.create_account_order(b, p.id, "b1")
    # Cancel releases product to the catalog
    assert await svc.cancel_by_user(order.id, a)
    await session.refresh(p)
    assert p.status == ProductStatus.AVAILABLE
    order_b = await svc.create_account_order(b, p.id, "b2")
    assert order_b.product_id == p.id


async def test_concurrent_reservation(tmp_path, settings):
    from database.engine import create_engine, create_sessionmaker
    from database.models import Base
    engine = create_engine(f"sqlite+aiosqlite:///{tmp_path}/c.db")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    sessionmaker = create_sessionmaker(engine)
    async with sessionmaker() as s:
        p = await make_product(s, settings)
        for tg in range(10, 20):
            await make_user(s, tg, f"user{tg}")
        await s.commit()
        pid = p.id

    async def attempt(tg):
        async with sessionmaker() as s:
            user = await UserRepository(s).get_by_tg(tg)
            try:
                await OrderService(s, settings).create_account_order(user, pid, f"c{tg}")
                await s.commit()
                return True
            except OrderError:
                await s.rollback()
                return False

    results = await asyncio.gather(*(attempt(tg) for tg in range(10, 20)))
    await engine.dispose()
    assert results.count(True) == 1


async def test_confirm_payment_is_applied_once(session, settings):
    p = await make_product(session, settings)
    user = await make_user(session)
    svc = OrderService(session, settings)
    order = await svc.create_account_order(user, p.id, "x")
    pay = await svc.attach_payment(order, "manual", "M1", None)
    r1 = await svc.confirm_payment(order.id, pay, 1000)
    r2 = await svc.confirm_payment(order.id, pay, 1000)
    r3 = await svc.confirm_payment(order.id, None, 1000)
    assert r1.applied and not r2.applied and not r3.applied
    assert r1.order.status == OrderStatus.PAID  # waits for manual hand-over
    await session.refresh(p)
    await session.refresh(pay)
    assert p.status == ProductStatus.SOLD and pay.status == PaymentStatus.CONFIRMED
    assert await session.scalar(select(func.count(Transaction.id))) == 1


async def test_stars_lifecycle(session, settings):
    user = await make_user(session)
    svc = OrderService(session, settings)
    order = await svc.create_stars_order(user, 500, "someone", "s")
    await svc.attach_payment(order, "manual", "M2", None)
    assert await svc.report_manual_payment(order)
    assert not await svc.report_manual_payment(order)
    res = await svc.confirm_payment(order.id, await OrderRepository(session).latest_payment(order.id), 1000)
    assert res.order.status == OrderStatus.PAID
    assert not await svc.cancel_by_user(order.id, user)  # paid orders can't be cancelled
    done = await svc.complete_stars(order.id, 1000)
    assert done.status == OrderStatus.COMPLETED
    assert await svc.complete_stars(order.id, 1000) is None


async def test_reject_releases_product(session, settings):
    p = await make_product(session, settings)
    user = await make_user(session)
    svc = OrderService(session, settings)
    order = await svc.create_account_order(user, p.id, "r")
    rejected = await svc.reject_payment(order.id, 1000)
    assert rejected.status == OrderStatus.CANCELLED
    await session.refresh(p)
    assert p.status == ProductStatus.AVAILABLE
    assert await svc.reject_payment(order.id, 1000) is None


async def test_expiry_releases_reservation(session, settings):
    p = await make_product(session, settings)
    user = await make_user(session)
    svc = OrderService(session, settings)
    order = await svc.create_account_order(user, p.id, "e")
    order.expires_at = utcnow() - timedelta(minutes=1)
    await session.flush()
    expired = await svc.expire_stale()
    assert [o.id for o in expired] == [order.id]
    await session.refresh(p)
    await session.refresh(order)
    assert p.status == ProductStatus.AVAILABLE and order.status == OrderStatus.EXPIRED
    # late confirmation must not resurrect expired order
    assert not (await svc.confirm_payment(order.id, None, 1)).applied


async def test_promocode_discount_and_single_use(session, settings):
    user = await make_user(session)
    promo = await PromocodeRepository(session).create("SALE10", 10, 1, None)
    user.active_promocode_id = promo.id
    await session.flush()
    await session.refresh(user)
    svc = OrderService(session, settings)
    order = await svc.create_stars_order(user, 100, "durov", "p1")
    assert order.discount == Decimal("15.00") and order.total == Decimal("135.00")
    await svc.confirm_payment(order.id, None, 1000)
    await session.refresh(promo)
    await session.refresh(user)
    assert promo.used_count == 1 and user.active_promocode_id is None
    assert await PromocodeRepository(session).used_by(promo.id, user.id)
    q = await svc.quote(user, Decimal("100"))
    assert q.discount == 0


async def test_active_order_limit(session, settings):
    user = await make_user(session)
    svc = OrderService(session, settings)
    for i in range(5):
        await svc.create_stars_order(user, 50, "durov", f"lim{i}")
    with pytest.raises(OrderError):
        await svc.create_stars_order(user, 50, "durov", "lim6")


async def test_soft_delete_only_available(session, settings):
    p = await make_product(session, settings)
    repo = ProductRepository(session)
    user = await make_user(session)
    await OrderService(session, settings).create_account_order(user, p.id, "d")
    assert not await repo.soft_delete(p.id)


async def test_stats(session, settings):
    user = await make_user(session)
    svc = OrderService(session, settings)
    order = await svc.create_stars_order(user, 100, "durov", "st")
    await svc.confirm_payment(order.id, None, 1)
    st = await AdminService(session, SecretBox(settings.encryption_key)).stats()
    assert st.revenue_total == Decimal("150") and st.users == 1 and st.orders["paid"] == 1


def test_validators():
    assert parse_username("@Durov") == "Durov"
    assert parse_username("https://t.me/some_user") == "some_user"
    assert parse_username("ab") is None and parse_username("bad name") is None and parse_username("1abc") is None
    assert parse_positive_int("1 000", 50, 5000) == 1000
    assert parse_positive_int("-5", 1, 10) is None and parse_positive_int("abc", 1, 10) is None
    assert parse_price("12,5") == Decimal("12.50") and parse_price("0") is None and parse_price("nan") is None
    assert parse_promo_code("sale-10") == "SALE-10" and parse_promo_code("bad code") is None


def test_fragment_url():
    assert stars_purchase_url("https://fragment.com/stars/buy", "durov", 100) == \
        "https://fragment.com/stars/buy?recipient=durov&quantity=100"


def test_money_is_tenge():
    from utils.formatting import money
    assert money(Decimal("1500"), "KZT") == "1 500 ₸"
    assert money(Decimal("99.5")) == "99.50 ₸"
    assert money(10, "RUB") == "10 ₸"  # legacy stored codes are shown in tenge too


def test_currency_fixed_to_kzt(monkeypatch):
    from cryptography.fernet import Fernet
    import config
    monkeypatch.setenv("BOT_TOKEN", "123456:TEST-TOKEN")
    monkeypatch.setenv("ENCRYPTION_KEY", Fernet.generate_key().decode())
    monkeypatch.setenv("CURRENCY", "RUB")
    config.get_settings.cache_clear()
    try:
        assert config.get_settings().currency == "KZT"
    finally:
        config.get_settings.cache_clear()


# ---------------- whole-project guarantees (moved from the removed Mini App tests) ----------------
def test_secret_data_is_never_read_by_code():
    """secret_data may only appear in the model, migrations and tests — never read or sent."""
    offenders = []
    for path in ROOT.rglob("*.py"):
        rel = path.relative_to(ROOT).as_posix()
        if rel.startswith((".venv/", "tests/", "database/migrations/")) or rel == "database/models/entities.py":
            continue
        text = path.read_text(encoding="utf-8")
        if re.search(r"secret_data|\.decrypt\(", text) and rel not in ("utils/security.py", "services/admin/__init__.py"):
            offenders.append(rel)
        if rel == "services/admin/__init__.py" and re.search(r"secret_data=(?!None)", text):
            offenders.append(rel)
    assert offenders == []


def test_migration_backup_and_legacy_data_kept(tmp_path):
    from database.migrate import alembic_config, upgrade_to_head
    from alembic import command
    db = tmp_path / "market.db"
    url = f"sqlite+aiosqlite:///{db}"
    command.upgrade(alembic_config(url), "0004")
    con = sqlite3.connect(db)
    con.execute("insert into users(id,telegram_id,is_banned,last_seen_at,created_at) values(1,5,0,'2026-01-01','2026-01-01')")
    con.execute("insert into products(id,sku,title,country,region,characteristics,description,price,status,secret_data,"
                "updated_at,created_at) values(1,'ACC-OLD','Old','USA','','','',100,'sold','cipher','2026-01-01','2026-01-01')")
    con.execute("insert into orders(id,user_id,type,status,product_id,amount,discount,total,currency,idempotency_key,"
                "updated_at,created_at) values(1,1,'account','completed',1,100,0,100,'KZT','k','2026-01-01','2026-01-01')")
    con.commit()
    con.close()
    backup = upgrade_to_head(url)
    assert backup is not None and backup.exists() and "before-0004-to-" in backup.name
    b = sqlite3.connect(backup)
    assert b.execute("select version_num from alembic_version").fetchone() == ("0004",)
    b.close()
    con = sqlite3.connect(db)
    assert con.execute("select secret_data, delivery_mode, miniapp_visible from products").fetchone() == ("cipher", "manual", 0)
    assert con.execute("select status from orders").fetchone() == ("completed",)
    con.close()
    assert upgrade_to_head(url) is None          # nothing pending → no extra backup
