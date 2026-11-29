from __future__ import annotations

from datetime import timedelta


import pytest
from sqlalchemy import func, select

from database.models import Ban, BanStatus, Log, Order, OrderStatus, Payment, PaymentStatus, Review, User, utcnow
from database.repositories import UserRepository
from services.bans import BanError, BanService
from services.orders.service import OrderError, OrderService
from services.orders.workers import expire_bans_once
from services.payments import PaymentRegistry
from services.payments.checkout import CheckoutError, start_payment
from services.reviews import ReviewService

from .conftest import ADMIN_ID, OTHER_ID, USER_ID
from .test_miniapp import _client, auth
from .test_payments import FakeXRocket, xr, xsettings  # noqa: F401  (fixtures)

ADMINS = [ADMIN_ID]
A = dict(uid=ADMIN_ID, username="admin")


async def user(session, tg=USER_ID):
    u, _ = await UserRepository(session).upsert(tg, f"user{tg}", "Имя")
    await session.flush()
    return u


async def rewind(session, tg, minutes):
    ban = await session.scalar(select(Ban).where(Ban.telegram_id == tg, Ban.status == BanStatus.ACTIVE))
    ban.expires_at = utcnow() - timedelta(minutes=minutes)
    await session.flush()


# ---------------- service ----------------
async def test_permanent_ban(session):
    u = await user(session)
    res = await BanService(session).ban(USER_ID, "мошенничество", "forever", ADMIN_ID, ADMINS)
    assert not res.updated and res.ban.expires_at is None and res.ban.admin_id == ADMIN_ID
    assert (await BanService(session).active_ban(USER_ID)).reason == "мошенничество"
    await session.refresh(u)
    assert u.is_banned


@pytest.mark.parametrize("key,delta", [("1h", timedelta(hours=1)), ("24h", timedelta(hours=24)),
                                       ("7d", timedelta(days=7)), ("30d", timedelta(days=30))])
async def test_temporary_ban_durations(session, key, delta):
    before = utcnow()
    ban = (await BanService(session).ban(USER_ID, "спам", key, ADMIN_ID, ADMINS)).ban
    assert before + delta <= ban.expires_at <= utcnow() + delta


async def test_temporary_ban_expires_automatically(session):
    u = await user(session)
    svc = BanService(session)
    await svc.ban(USER_ID, "флуд", "1h", ADMIN_ID, ADMINS)
    await rewind(session, USER_ID, 1)
    assert await svc.active_ban(USER_ID) is None             # lazy expiry on any access check
    ban = await session.scalar(select(Ban))
    await session.refresh(u)
    assert ban.status == BanStatus.EXPIRED and ban.ended_at is not None and ban.ended_by is None
    assert not u.is_banned


async def test_worker_expires_and_notifies(sessionmaker, harness):
    async with sessionmaker() as s:
        await user(s)
        await BanService(s).ban(USER_ID, "флуд", "1h", ADMIN_ID, ADMINS)
        await rewind(s, USER_ID, 1)
        await s.commit()
    assert await expire_bans_once(sessionmaker, harness.dp["notifier"]) == 1
    assert any("истёк" in t for t in harness.mock.sent_to(ADMIN_ID))
    assert await expire_bans_once(sessionmaker, harness.dp["notifier"]) == 0


async def test_unban_keeps_history(session):
    await user(session)
    svc = BanService(session)
    await svc.ban(USER_ID, "спам", "forever", ADMIN_ID, ADMINS)
    lifted = await svc.unban(USER_ID, ADMIN_ID)
    assert lifted.status == BanStatus.LIFTED and lifted.ended_by == ADMIN_ID
    assert await svc.active_ban(USER_ID) is None and await svc.unban(USER_ID, ADMIN_ID) is None
    await svc.ban(USER_ID, "снова спам", "24h", ADMIN_ID, ADMINS)
    history = await svc.history(USER_ID)
    assert [b.status for b in history] == [BanStatus.ACTIVE, BanStatus.LIFTED]


async def test_reban_updates_active_ban(session):
    svc = BanService(session)
    first = (await svc.ban(USER_ID, "спам", "1h", ADMIN_ID, ADMINS)).ban
    res = await svc.ban(USER_ID, "злостный спам", "forever", ADMIN_ID, ADMINS)
    assert res.updated and res.ban.id == first.id
    assert res.ban.reason == "злостный спам" and res.ban.expires_at is None
    assert await session.scalar(select(func.count(Ban.id))) == 1
    assert await session.scalar(select(func.count(Log.id)).where(Log.action == "ban_updated")) == 1


async def test_admin_protection_and_validation(session):
    svc = BanService(session)
    with pytest.raises(BanError, match="администратора"):
        await svc.ban(ADMIN_ID, "x", "forever", ADMIN_ID, ADMINS)
    with pytest.raises(BanError, match="Причина"):
        await svc.ban(USER_ID, "  ", "forever", ADMIN_ID, ADMINS)
    with pytest.raises(BanError, match="срок"):
        await svc.ban(USER_ID, "x", "100y", ADMIN_ID, ADMINS)
    with pytest.raises(BanError):
        await svc.ban(USER_ID, "x" * 501, "forever", ADMIN_ID, ADMINS)


async def test_ban_unknown_user_applies_on_first_visit(harness):
    await harness.click("bn:new:0:0:", **A)
    await harness.message("4242", **A)
    await harness.message("мультиаккаунт", **A)
    await harness.click("bn:dur:4242:0:7d", **A)
    await harness.message("/start", uid=4242, username="newbie")
    assert "ограничен" in harness.mock.last_text()


async def test_banned_cannot_create_order_or_invoice(session, settings, xsettings):  # noqa: F811
    u = await user(session)
    svc = OrderService(session, settings)
    order = await svc.create_stars_order(u, 100, "durov", "before-ban")
    await BanService(session).ban(USER_ID, "спам", "forever", ADMIN_ID, ADMINS)
    with pytest.raises(OrderError, match="ограничен"):
        await svc.create_stars_order(u, 100, "durov", "after-ban")
    with pytest.raises(CheckoutError, match="ограничен"):
        await start_payment(session, xsettings, PaymentRegistry(xsettings).get("xrocket"), order, USER_ID)
    await BanService(session).unban(USER_ID, ADMIN_ID)
    assert (await svc.create_stars_order(u, 100, "durov", "after-unban")).id


async def test_ban_preserves_orders_payments_reviews(session, settings):
    u = await user(session)
    svc = OrderService(session, settings)
    paid = await svc.create_stars_order(u, 100, "durov", "p")
    pay = await svc.attach_payment(paid, "manual", "M-1", None)
    await svc.confirm_payment(paid.id, pay, ADMIN_ID)
    await svc.complete_stars(paid.id, ADMIN_ID)
    await ReviewService(session).create(u, paid.id, 5, "отлично")
    await BanService(session).ban(USER_ID, "спам", "forever", ADMIN_ID, ADMINS)
    await session.refresh(pay)
    assert (await session.get(Order, paid.id)).status == OrderStatus.COMPLETED
    assert pay.status == PaymentStatus.CONFIRMED
    assert await session.scalar(select(func.count(Review.id))) == 1
    assert await session.scalar(select(func.count(User.id))) == 1


# ---------------- bot ----------------
async def test_bot_blocked_and_restored(harness, sessionmaker):
    await harness.message("/start")
    await harness.click("a:bans:0:0", **A)
    await harness.click(harness.button("➕ Заблокировать"), **A)
    await harness.message("abc", **A)
    assert "число" in harness.mock.last_text()
    await harness.message(str(USER_ID), **A)
    await harness.message("спам в поддержку", **A)
    assert set(harness.buttons()) >= {"1 час", "24 часа", "7 дней", "30 дней", "Навсегда"}
    await harness.click(harness.button("24 часа"), **A)
    assert "Заблокирован" in harness.mock.last_text() and "спам в поддержку" in harness.mock.last_text()
    assert any("заблокировал" in t for t in harness.mock.sent_to(ADMIN_ID))

    await harness.message("/start")
    assert "ограничен до" in harness.mock.last_text() and "спам в поддержку" in harness.mock.last_text()
    await harness.click("st:pack:100")
    assert "ограничен" in harness.mock.alerts()[-1]

    await harness.click("a:bans:0:0", **A)
    assert any(str(USER_ID) in b for b in harness.buttons())
    await harness.click(f"bn:view:{USER_ID}:0:", **A)
    assert "История блокировок" in harness.mock.last_text()
    await harness.click(harness.button("✅ Разблокировать"), **A)
    assert any("снял блокировку" in t for t in harness.mock.sent_to(ADMIN_ID))
    assert any("восстановлен" in t for t in harness.mock.sent_to(USER_ID))
    await harness.message("/start")
    assert "Добро пожаловать" in harness.mock.last_text()


async def test_non_admin_cannot_manage_bans(harness, sessionmaker):
    await harness.message("/start", uid=OTHER_ID, username="other")
    for data in ["a:bans:0:0", f"bn:new:{USER_ID}:0:", f"bn:dur:{USER_ID}:0:forever",
                 f"bn:unban:{USER_ID}:0:", f"bn:view:{USER_ID}:0:"]:
        await harness.click(data, uid=OTHER_ID, username="other")
        assert harness.mock.alerts()[-1].startswith("Кнопка устарела"), data
    async with sessionmaker() as s:
        assert await s.scalar(select(func.count(Ban.id))) == 0


async def test_admin_search_and_admin_card(harness, settings):
    await harness.message("/start")
    await harness.click("bn:search:0:0:", **A)
    await harness.message(str(USER_ID), **A)
    assert "Доступ открыт" in harness.mock.last_text() and "@buyer_one" in harness.mock.last_text()
    await harness.click("bn:new:0:0:", **A)
    await harness.message(str(ADMIN_ID), **A)
    assert "Нельзя заблокировать администратора" in harness.mock.last_text()


# ---------------- Mini App ----------------
@pytest.fixture
async def mini(xsettings, sessionmaker):  # noqa: F811
    client = await _client(xsettings, sessionmaker)
    yield client
    await client.close()


async def test_miniapp_blocks_every_endpoint(mini, sessionmaker, xr):  # noqa: F811
    r = await mini.post("/api/miniapp/orders", headers=auth(), json={"stars": 100, "request_id": "req-aaaaaaaaaaaaaaaa"})
    oid = (await r.json())["id"]
    async with sessionmaker() as s:
        await BanService(s).ban(USER_ID, "чарджбэк", "forever", ADMIN_ID, ADMINS)
        await s.commit()
    calls = [("get", "/api/miniapp/bootstrap"), ("get", "/api/miniapp/orders"),
             ("post", "/api/miniapp/orders"), ("get", f"/api/miniapp/orders/{oid}"),
             ("post", f"/api/miniapp/orders/{oid}/pay"), ("post", f"/api/miniapp/orders/{oid}/refresh"),
             ("post", f"/api/miniapp/orders/{oid}/cancel")]
    for method, path in calls:
        r = await getattr(mini, method)(path, headers=auth(), json={"stars": 100, "request_id": "req-bbbbbbbbbbbbbbbb"})
        body = await r.json()
        assert r.status == 403 and body["banned"] and body["permanent"] and body["reason"] == "чарджбэк", path
    assert xr.created == []                                  # no invoice was created
    async with sessionmaker() as s:
        assert await s.scalar(select(func.count(Order.id))) == 1   # existing order kept, no new one
        assert await s.scalar(select(func.count(Payment.id))) == 0


async def test_miniapp_ban_uses_verified_identity_only(mini, sessionmaker):
    async with sessionmaker() as s:
        await BanService(s).ban(USER_ID, "спам", "forever", ADMIN_ID, ADMINS)
        await s.commit()
    # Another user cannot be denied (or impersonate) by tampering: only signed initData counts
    assert (await mini.get("/api/miniapp/bootstrap", headers=auth(uid=OTHER_ID, username="other"))).status == 200
    forged = {"Authorization": auth()["Authorization"].replace(str(USER_ID), str(OTHER_ID))}
    assert (await mini.get("/api/miniapp/bootstrap", headers=forged)).status == 401


async def test_miniapp_access_after_expiry(mini, sessionmaker):
    async with sessionmaker() as s:
        await BanService(s).ban(USER_ID, "флуд", "1h", ADMIN_ID, ADMINS)
        await s.commit()
    assert (await mini.get("/api/miniapp/bootstrap", headers=auth())).status == 403
    async with sessionmaker() as s:
        await rewind(s, USER_ID, 1)
        await s.commit()
    assert (await mini.get("/api/miniapp/bootstrap", headers=auth())).status == 200


async def test_miniapp_ban_page_markup(mini):
    js = await (await mini.get("/app/static/app.js")).text()
    assert "Доступ ограничен" in js and "showBanned" in js and "ban-reason" in js


