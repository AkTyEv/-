from __future__ import annotations

import json
import time
from decimal import Decimal

import pytest
from aiohttp.test_utils import TestClient, TestServer
from sqlalchemy import func, select

from database.models import Order, OrderStatus, Payment
from database.repositories import PromocodeRepository, UserRepository
from miniapp.api import Ctx, setup_miniapp
from miniapp.auth import InitDataError, sign_init_data, validate_init_data
from services.payments import PaymentRegistry
from services.payments.webhook import create_webhook_app
from utils.security import SecretBox

from .conftest import USER_ID
from .test_payments import FakeXRocket, xr, xsettings  # noqa: F401  (fixtures)

BOT_TOKEN = "123456:TEST-TOKEN"  # must equal the token in the `settings` fixture


def init_data(uid=USER_ID, username="buyer_one", auth_date=None, token=BOT_TOKEN, **extra) -> str:
    user = {"id": uid, "first_name": "Влад", "username": username, "language_code": "ru"}
    fields = {"auth_date": str(int(time.time()) if auth_date is None else auth_date),
              "query_id": "AAH", "user": json.dumps(user, ensure_ascii=False, separators=(",", ":")), **extra}
    return sign_init_data(fields, token)


def auth(uid=USER_ID, username="buyer_one", **kw) -> dict:
    return {"Authorization": "tma " + init_data(uid, username, **kw)}


async def _client(settings, sessionmaker) -> TestClient:
    app = create_webhook_app(sessionmaker, settings)
    setup_miniapp(app, Ctx(sessionmaker, settings, PaymentRegistry(settings), None,
                           SecretBox(settings.encryption_key)))
    client = TestClient(TestServer(app))
    await client.start_server()
    return client


@pytest.fixture
async def mini(xsettings, sessionmaker):  # noqa: F811
    client = await _client(xsettings, sessionmaker)
    yield client
    await client.close()


@pytest.fixture
async def mini_noxr(settings, sessionmaker):
    client = await _client(settings, sessionmaker)
    yield client
    await client.close()


# ---------------- initData validation ----------------
def test_init_data_valid_and_tampered():
    raw = init_data()
    user = validate_init_data(raw, BOT_TOKEN)
    assert user.id == USER_ID and user.username == "buyer_one" and user.first_name == "Влад"
    with pytest.raises(InitDataError, match="signature"):
        validate_init_data(raw.replace(str(USER_ID), "999999"), BOT_TOKEN)       # forged user id
    with pytest.raises(InitDataError, match="signature"):
        validate_init_data(init_data(token="654321:OTHER"), BOT_TOKEN)           # other bot
    with pytest.raises(InitDataError, match="expired"):
        validate_init_data(init_data(auth_date=int(time.time()) - 90000), BOT_TOKEN)
    with pytest.raises(InitDataError):
        validate_init_data("", BOT_TOKEN)
    with pytest.raises(InitDataError, match="hash"):
        validate_init_data("auth_date=1&user=%7B%7D", BOT_TOKEN)
    with pytest.raises(InitDataError, match="duplicate"):
        validate_init_data(raw + "&auth_date=1", BOT_TOKEN)


async def test_api_requires_valid_init_data(mini):
    assert (await mini.get("/api/miniapp/bootstrap")).status == 401
    bad = {"Authorization": "tma " + init_data().replace("buyer_one", "evil")}
    assert (await mini.get("/api/miniapp/bootstrap", headers=bad)).status == 401
    assert (await mini.get("/api/miniapp/bootstrap", headers=auth())).status == 200


# ---------------- catalog ----------------
async def test_bootstrap_prices_from_backend(mini, xsettings, sessionmaker):  # noqa: F811
    r = await mini.get("/api/miniapp/bootstrap", headers=auth())
    data = await r.json()
    assert data["shop"] == "Vladik shop" and data["symbol"] == "₸"
    assert data["user"]["telegram_id"] == USER_ID
    assert [p["stars"] for p in data["packs"]] == [50, 100, 250, 500, 1000]
    price = xsettings.star_price  # 1.50 in tests
    assert data["packs"][1]["total"] == str((price * 100).quantize(Decimal("0.01"))) == "150.00"
    assert data["packs"][1]["total_fmt"] == "150 ₸"
    assert data["payments"] == {"available": True, "reason": None, "testnet": True}
    async with sessionmaker() as s:   # user registered from initData, same users table as the bot
        assert (await UserRepository(s).get_by_tg(USER_ID)).username == "buyer_one"


async def test_bootstrap_applies_promocode(mini, sessionmaker):
    await mini.get("/api/miniapp/bootstrap", headers=auth())
    async with sessionmaker() as s:
        promo = await PromocodeRepository(s).create("VLAD10", 10, 0, None)
        (await UserRepository(s).get_by_tg(USER_ID)).active_promocode_id = promo.id
        await s.commit()
    data = await (await mini.get("/api/miniapp/bootstrap", headers=auth())).json()
    assert data["packs"][1]["total"] == "135.00" and data["promo"] == {"code": "VLAD10", "percent": 10}


# ---------------- order + payment ----------------
async def _order(mini, **body):
    payload = {"stars": 100, "request_id": "req-0123456789abcdef", **body}
    return await mini.post("/api/miniapp/orders", headers=auth(), json=payload)


async def test_create_order_is_idempotent_and_ignores_client_price(mini, sessionmaker):
    r1 = await _order(mini, price="1", total="1", user_id=1, status="paid")
    r2 = await _order(mini)
    o1, o2 = await r1.json(), await r2.json()
    assert r1.status == 201 and o1["id"] == o2["id"]
    assert o1["total"] == "150.00" and o1["status"] == "pending" and o1["recipient"] == "buyer_one"
    async with sessionmaker() as s:
        assert await s.scalar(select(func.count(Order.id))) == 1
        order = await s.get(Order, o1["id"])
        assert order.user.telegram_id == USER_ID and order.status == OrderStatus.PENDING_PAYMENT


@pytest.mark.parametrize("body,code", [
    ({"stars": 77}, 400), ({"stars": 5000}, 400), ({"stars": "x"}, 400),
    ({"request_id": "short"}, 400), ({"recipient": "bad name!"}, 400),
])
async def test_create_order_validation(mini, body, code):
    assert (await _order(mini, **body)).status == code


async def test_pay_creates_single_testnet_invoice(mini, xr, sessionmaker):  # noqa: F811
    order = await (await _order(mini, recipient="@durov")).json()
    p1 = await (await mini.post(f"/api/miniapp/orders/{order['id']}/pay", headers=auth())).json()
    p2 = await (await mini.post(f"/api/miniapp/orders/{order['id']}/pay", headers=auth())).json()
    assert len(xr.created) == 1                                        # repeated tap → same invoice
    assert p1["payment"]["pay_url"] == p2["payment"]["pay_url"] == "https://t.me/xrocket?start=inv_1"
    assert p1["payment"]["pay_asset"] == "USDT" and p1["payment"]["rate"] == "458.865"
    assert xr.created[0]["clientInvoiceId"] == f"order-{order['id']}"
    assert p1["status"] == "pending" and p1["recipient"] == "durov"


async def test_status_only_changes_after_confirmed_payment(mini, xr, sessionmaker):  # noqa: F811
    order = await (await _order(mini)).json()
    oid = order["id"]
    await mini.post(f"/api/miniapp/orders/{oid}/pay", headers=auth())
    r = await (await mini.post(f"/api/miniapp/orders/{oid}/refresh", headers=auth())).json()
    assert r["status"] == "pending"                                     # not paid yet → nothing delivered
    xr.invoices["inv_1"]["status"] = "paid"
    r = await (await mini.post(f"/api/miniapp/orders/{oid}/refresh", headers=auth())).json()
    assert r["status"] == "paid" and r["status_label"] == "Оплачен · выполняется"
    r = await (await mini.post(f"/api/miniapp/orders/{oid}/refresh", headers=auth())).json()
    assert r["status"] == "paid"
    async with sessionmaker() as s:
        assert (await s.scalar(select(Payment))).status.value == "confirmed"


async def test_cancel_closes_invoice(mini, xr):  # noqa: F811
    oid = (await (await _order(mini)).json())["id"]
    await mini.post(f"/api/miniapp/orders/{oid}/pay", headers=auth())
    r = await mini.post(f"/api/miniapp/orders/{oid}/cancel", headers=auth())
    assert (await r.json())["status"] == "cancelled" and xr.deleted == ["inv_1"]
    assert (await mini.post(f"/api/miniapp/orders/{oid}/pay", headers=auth())).status == 409
    assert (await mini.post(f"/api/miniapp/orders/{oid}/cancel", headers=auth())).status == 409


async def test_foreign_orders_are_hidden(mini):
    oid = (await (await _order(mini)).json())["id"]
    other = auth(uid=777, username="other_user")
    for method, path in [("get", ""), ("post", "/pay"), ("post", "/refresh"), ("post", "/cancel")]:
        r = await getattr(mini, method)(f"/api/miniapp/orders/{oid}{path}", headers=other)
        assert r.status == 404, path
    assert (await (await mini.get("/api/miniapp/orders", headers=other)).json())["total"] == 0
    mine = await (await mini.get("/api/miniapp/orders", headers=auth())).json()
    assert mine["total"] == 1 and mine["items"][0]["id"] == oid


async def test_mainnet_blocked_in_miniapp(xsettings, sessionmaker, xr):  # noqa: F811
    from config import XROCKET_MAINNET_URL
    s = xsettings.model_copy(update={"xrocket_api_base_url": XROCKET_MAINNET_URL, "xrocket_allow_mainnet": True})
    client = await _client(s, sessionmaker)
    try:
        boot = await (await client.get("/api/miniapp/bootstrap", headers=auth())).json()
        assert boot["payments"]["available"] is False and "тестовом" in boot["payments"]["reason"]
        oid = (await (await _order(client)).json())["id"]
        assert (await client.post(f"/api/miniapp/orders/{oid}/pay", headers=auth())).status == 503
        assert xr.created == []
    finally:
        await client.close()


async def test_without_xrocket_payment_unavailable(mini_noxr):
    boot = await (await mini_noxr.get("/api/miniapp/bootstrap", headers=auth())).json()
    assert boot["payments"]["available"] is False
    oid = (await (await _order(mini_noxr)).json())["id"]
    assert (await mini_noxr.post(f"/api/miniapp/orders/{oid}/pay", headers=auth())).status == 503


async def test_banned_user_rejected(mini, sessionmaker):
    await mini.get("/api/miniapp/bootstrap", headers=auth())
    from services.bans import BanService
    async with sessionmaker() as s:
        await BanService(s).ban(USER_ID, "мошенничество", "7d", 1000, [1000])
        await s.commit()
    r = await mini.get("/api/miniapp/bootstrap", headers=auth())
    data = await r.json()
    assert r.status == 403 and data["banned"] is True and data["reason"] == "мошенничество"
    assert data["permanent"] is False and data["until"].endswith("Z")


async def test_static_and_security_headers(mini):
    r = await mini.get("/app/")
    html = await r.text()
    assert r.status == 200 and "Vladik shop" in html and "telegram-web-app.js" in html
    assert "frame-ancestors" in r.headers["Content-Security-Policy"]
    js = await (await mini.get("/app/static/app.js")).text()
    assert "tma " in js and "innerHTML" not in js
    for secret in ("xr_test_token", "whsec_test", BOT_TOKEN):
        assert secret not in html and secret not in js
    assert (await mini.get("/app/static/../../config.py")).status in (403, 404)


async def test_bot_menu_has_miniapp_button(settings, sessionmaker):
    from aiogram import Bot

    from bot.app import create_dispatcher

    from .conftest import Harness, MockSession
    s = settings.model_copy(update={"miniapp_url": "https://shop.example/app/"})
    mock = MockSession()
    h = Harness(create_dispatcher(s, sessionmaker, Bot(BOT_TOKEN, session=mock)), None, mock)
    h.bot = Bot(BOT_TOKEN, session=mock)
    await h.message("/start")
    row = mock.last_markup().inline_keyboard[0][0]
    assert row.text == "✨ Открыть Vladik shop" and row.web_app.url == "https://shop.example/app/"
