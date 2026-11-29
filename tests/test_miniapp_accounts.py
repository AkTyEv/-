from __future__ import annotations

import asyncio
import json
import re
import sqlite3
from decimal import Decimal
from pathlib import Path

import pytest
from sqlalchemy import func, select

from database.models import Order, OrderStatus, Product, ProductStatus
from services.admin import AdminService
from services.bans import BanService
from utils.security import SecretBox

from .conftest import ADMIN_ID, OTHER_ID, USER_ID
from .test_miniapp import _client, auth
from .test_payments import FakeXRocket, envelope, post, webhook, xr, xsettings  # noqa: F401  (fixtures)

ROOT = Path(__file__).resolve().parent.parent
LEGACY_SECRET = "LEGACY-LOGIN:+15550101 PASS:hunter2 SESSION:abc 2FA:000000"


@pytest.fixture
def asettings(xsettings):  # noqa: F811
    return xsettings.model_copy(update={"miniapp_accounts_enabled": True})


@pytest.fixture
async def amini(asettings, sessionmaker):
    client = await _client(asettings, sessionmaker)
    yield client
    await client.close()


async def add(sessionmaker, settings, *, title="Аккаунт США", country="USA", visible=True, price="15000",
              legacy_secret: str | None = None, chars="2019, Premium") -> int:
    async with sessionmaker() as s:
        p = await AdminService(s, SecretBox(settings.encryption_key)).add_product(
            ADMIN_ID, title=title, country=country, region="NY", characteristics=chars,
            description="Описание", price=Decimal(price), category_name="Старые", miniapp_visible=visible)
        if legacy_secret is not None:  # emulate a product created by the old version
            p.secret_data = SecretBox(settings.encryption_key).encrypt(legacy_secret)
        await s.commit()
        return p.id


def rid(n: int) -> str:
    return f"req-acc-{n:016d}"


# ---------------- feature flag ----------------
async def test_category_disabled_by_default(xsettings, sessionmaker):  # noqa: F811
    assert xsettings.miniapp_accounts_enabled is False
    client = await _client(xsettings, sessionmaker)
    try:
        pid = await add(sessionmaker, xsettings)
        boot = await (await client.get("/api/miniapp/bootstrap", headers=auth())).json()
        assert boot["accounts"] == {"enabled": False}
        assert (await client.get("/api/miniapp/accounts", headers=auth())).status == 404
        assert (await client.get(f"/api/miniapp/accounts/{pid}", headers=auth())).status == 404
        r = await client.post("/api/miniapp/orders", headers=auth(), json={"product_id": pid, "request_id": rid(1)})
        assert r.status == 404
    finally:
        await client.close()


# ---------------- listing ----------------
async def test_list_only_visible_and_no_secrets(amini, asettings, sessionmaker):
    visible = await add(sessionmaker, asettings, legacy_secret=LEGACY_SECRET)
    await add(sessionmaker, asettings, title="Скрытый", visible=False)
    de = await add(sessionmaker, asettings, title="Германия", country="Germany", price="9000")
    boot = await (await amini.get("/api/miniapp/bootstrap", headers=auth())).json()
    assert boot["accounts"] == {"enabled": True}
    r = await amini.get("/api/miniapp/accounts", headers=auth())
    raw = await r.text()
    data = json.loads(raw)
    assert {i["id"] for i in data["items"]} == {visible, de} and data["total"] == 2
    assert {c["country"] for c in data["countries"]} == {"USA", "Germany"}
    assert data["items"][0]["price_fmt"] == "9 000 ₸"              # sorted by price
    assert set(data["items"][0]) == {"id", "sku", "title", "country", "region", "characteristics",
                                     "description", "category", "price", "price_fmt", "available"}
    assert "secret" not in raw and "hunter2" not in raw and "gAAAA" not in raw
    only_de = await (await amini.get("/api/miniapp/accounts?country=Germany", headers=auth())).json()
    assert [i["id"] for i in only_de["items"]] == [de]
    found = await (await amini.get("/api/miniapp/accounts?q=premium", headers=auth())).json()
    assert found["total"] == 2
    detail = await amini.get(f"/api/miniapp/accounts/{visible}", headers=auth())
    assert detail.status == 200 and "hunter2" not in await detail.text()


async def test_hidden_product_not_viewable_or_buyable(amini, asettings, sessionmaker):
    hidden = await add(sessionmaker, asettings, visible=False)
    assert (await amini.get(f"/api/miniapp/accounts/{hidden}", headers=auth())).status == 404
    r = await amini.post("/api/miniapp/orders", headers=auth(), json={"product_id": hidden, "request_id": rid(2)})
    assert r.status == 409
    async with sessionmaker() as s:
        assert (await s.get(Product, hidden)).status == ProductStatus.AVAILABLE
        assert await s.scalar(select(func.count(Order.id))) == 0


# ---------------- ordering ----------------
async def test_order_reserve_idempotent_and_price_from_server(amini, asettings, sessionmaker, xr):  # noqa: F811
    pid = await add(sessionmaker, asettings)
    body = {"product_id": pid, "request_id": rid(3), "price": "1", "total": "1"}
    o1 = await (await amini.post("/api/miniapp/orders", headers=auth(), json=body)).json()
    o2 = await (await amini.post("/api/miniapp/orders", headers=auth(), json=body)).json()   # double tap
    assert o1["id"] == o2["id"] and o1["total"] == "15000.00" and o1["type"] == "account"
    assert o1["product"]["country"] == "USA"
    async with sessionmaker() as s:
        assert await s.scalar(select(func.count(Order.id))) == 1
        assert (await s.get(Product, pid)).status == ProductStatus.RESERVED
    other = await amini.post("/api/miniapp/orders", headers=auth(uid=OTHER_ID, username="other"),
                             json={"product_id": pid, "request_id": rid(4)})
    assert other.status == 409
    listing = await (await amini.get("/api/miniapp/accounts", headers=auth())).json()
    assert listing["total"] == 0                                    # reserved → not listed


async def test_two_buyers_race(amini, asettings, sessionmaker):
    pid = await add(sessionmaker, asettings)
    r1, r2 = await asyncio.gather(
        amini.post("/api/miniapp/orders", headers=auth(), json={"product_id": pid, "request_id": rid(5)}),
        amini.post("/api/miniapp/orders", headers=auth(uid=OTHER_ID, username="other"),
                   json={"product_id": pid, "request_id": rid(6)}))
    assert sorted([r1.status, r2.status]) == [201, 409]


async def test_paid_via_xrocket_manual_handover_no_credentials(amini, asettings, sessionmaker, xr, harness):  # noqa: F811
    """Even a legacy product that still has stored credentials must never have them sent."""
    from services.payments import PaymentRegistry
    from services.orders.workers import reconcile_once
    pid = await add(sessionmaker, asettings, legacy_secret=LEGACY_SECRET)
    oid = (await (await amini.post("/api/miniapp/orders", headers=auth(),
                                   json={"product_id": pid, "request_id": rid(7)})).json())["id"]
    paid = await (await amini.post(f"/api/miniapp/orders/{oid}/pay", headers=auth())).json()
    assert paid["payment"]["pay_url"] and paid["payment"]["pay_asset"] == "USDT"
    xr.invoices["inv_1"]["status"] = "paid"
    await reconcile_once(sessionmaker, asettings, PaymentRegistry(asettings), harness.dp["notifier"],
                         SecretBox(asettings.encryption_key))
    order = await (await amini.get(f"/api/miniapp/orders/{oid}", headers=auth())).json()
    assert order["status"] == "paid" and order["payment"]["pay_amount"] == "32.6894"   # no trailing zeros
    to_user = harness.mock.sent_to(USER_ID)
    assert any(f"заказ #{oid}" in t for t in to_user)
    everything = " ".join(harness.mock.texts())
    for leak in ("hunter2", "LEGACY-LOGIN", "SESSION:", "2FA:000000", "Данные для входа"):
        assert leak not in everything
    assert any("нужна ручная передача" in t for t in harness.mock.sent_to(ADMIN_ID))
    async with sessionmaker() as s:
        p = await s.get(Product, pid)
        assert p.status == ProductStatus.SOLD and p.secret_data is not None   # legacy data kept, not sent


async def test_webhook_paid_account_waits_for_manual(amini, asettings, sessionmaker, xr, webhook):  # noqa: F811
    pid = await add(sessionmaker, asettings)
    oid = (await (await amini.post("/api/miniapp/orders", headers=auth(),
                                   json={"product_id": pid, "request_id": rid(8)})).json())["id"]
    await amini.post(f"/api/miniapp/orders/{oid}/pay", headers=auth())
    assert await (await post(webhook, envelope(xr, "inv_1"))).text() == "delivered"
    async with sessionmaker() as s:
        assert (await s.get(Order, oid)).status == OrderStatus.PAID


async def test_cancel_releases_and_ban_blocks(amini, asettings, sessionmaker, xr):  # noqa: F811
    pid = await add(sessionmaker, asettings)
    oid = (await (await amini.post("/api/miniapp/orders", headers=auth(),
                                   json={"product_id": pid, "request_id": rid(9)})).json())["id"]
    await amini.post(f"/api/miniapp/orders/{oid}/pay", headers=auth())
    assert (await (await amini.post(f"/api/miniapp/orders/{oid}/cancel", headers=auth())).json())["status"] == "cancelled"
    assert xr.deleted == ["inv_1"]
    async with sessionmaker() as s:
        assert (await s.get(Product, pid)).status == ProductStatus.AVAILABLE
        await BanService(s).ban(USER_ID, "спам", "forever", ADMIN_ID, [ADMIN_ID])
        await s.commit()
    for path in ("/api/miniapp/accounts", f"/api/miniapp/accounts/{pid}"):
        assert (await amini.get(path, headers=auth())).status == 403
    r = await amini.post("/api/miniapp/orders", headers=auth(), json={"product_id": pid, "request_id": rid(10)})
    assert r.status == 403


async def test_stars_unchanged_with_accounts_enabled(amini):
    r = await amini.post("/api/miniapp/orders", headers=auth(), json={"stars": 100, "request_id": rid(11)})
    o = await r.json()
    assert r.status == 201 and o["type"] == "stars" and o["total"] == "150.00" and o["product"] is None


# ---------------- whole-project guarantees ----------------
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
    frontend = "".join(p.read_text(encoding="utf-8") for p in (ROOT / "miniapp/static").iterdir())
    assert "secret" not in frontend.lower()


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
    assert backup is not None and backup.exists() and "before-0004-to-0005" in backup.name
    b = sqlite3.connect(backup)
    assert b.execute("select version_num from alembic_version").fetchone() == ("0004",)
    b.close()
    con = sqlite3.connect(db)
    assert con.execute("select secret_data, delivery_mode, miniapp_visible from products").fetchone() == ("cipher", "manual", 0)
    assert con.execute("select status from orders").fetchone() == ("completed",)
    con.close()
    assert upgrade_to_head(url) is None          # nothing pending → no extra backup
