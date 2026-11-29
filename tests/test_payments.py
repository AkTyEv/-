from __future__ import annotations

import json
import time
from decimal import Decimal

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from sqlalchemy import func, select

from database.models import (Order, OrderStatus, Payment, PaymentStatus, ProductStatus, Transaction,
                             WebhookEvent)
from database.repositories import UserRepository
from services.admin import AdminService
from services.orders.service import OrderService
from services.orders.workers import reconcile_once
from services.payments import PaymentProviderError, PaymentRegistry, XRocketProvider
from services.payments.processing import apply_invoice_state
from services.payments.webhook import (SignatureError, create_webhook_app, sign, verify_signature)
from services.payments.xrocket import crypto_amount
from utils.security import SecretBox

from .conftest import ADMIN_ID, USER_ID

SECRET = "whsec_test"
TOKEN = "xr_test_token"


class FakeXRocket:
    """Minimal fake of the documented xRocket Pay endpoints."""

    def __init__(self):
        self.rate = "458.865"
        self.invoices: dict[str, dict] = {}
        self.created: list[dict] = []
        self.auth: list[str | None] = []
        self.fail_create: tuple[int, str] | None = None
        self.deleted: list[str] = []

    def app(self) -> web.Application:
        app = web.Application()
        app.router.add_get("/api/v1/rates", self.rates)
        app.router.add_post("/api/v1/invoices", self.create)
        app.router.add_get("/api/v1/invoice", self.get)
        app.router.add_delete("/api/v1/invoice", self.delete)
        return app

    @staticmethod
    def problem(status: int, code: str) -> web.Response:
        return web.json_response({"type": f"/api/problems/{code}", "title": code, "status": status,
                                  "detail": code, "instance": "/api/problems/instances/x", "kind": "x"},
                                 status=status)

    async def rates(self, request):
        assert request.query["base"] == "KZT"
        return web.json_response([{"currency": request.query["assets"], "rate": self.rate}])

    def _authorized(self, request) -> bool:
        self.auth.append(request.headers.get("Authorization"))
        return request.headers.get("Authorization") == f"Bearer {TOKEN}"

    async def create(self, request):
        if not self._authorized(request):
            return self.problem(401, "unauthorized")
        if self.fail_create:
            return self.problem(*self.fail_create)
        body = await request.json()
        self.created.append(body)
        if any(i["clientInvoiceId"] == body["clientInvoiceId"] for i in self.invoices.values()):
            return self.problem(400, "client_id_already_taken")
        inv_id = f"inv_{len(self.invoices) + 1}"
        inv = {"id": inv_id, "priceAmount": body["priceAmount"], "priceCurrency": body["priceCurrency"],
               "payCurrencies": body.get("payCurrencies"), "clientInvoiceId": body["clientInvoiceId"],
               "description": body.get("description"), "expiresIn": body.get("expiresIn"),
               "createdAt": "2026-11-28T10:00:00.000Z", "status": "active", "callback": body.get("callback"),
               "links": {"telegramBotLink": f"https://t.me/xrocket?start={inv_id}"}}
        self.invoices[inv_id] = inv
        return web.json_response(inv, status=201)

    async def get(self, request):
        if not self._authorized(request):
            return self.problem(401, "unauthorized")
        inv = self.invoices.get(request.query.get("invoiceId", ""))
        return web.json_response(inv) if inv else self.problem(404, "invoice_not_found")

    async def delete(self, request):
        if not self._authorized(request):
            return self.problem(401, "unauthorized")
        inv = self.invoices.get(request.query.get("invoiceId", ""))
        if not inv:
            return self.problem(404, "invoice_not_found")
        inv["status"] = "cancelled"
        self.deleted.append(inv["id"])
        return web.Response(status=200)


@pytest.fixture
async def xr():
    fake = FakeXRocket()
    server = TestServer(fake.app())
    await server.start_server()
    fake.base_url = str(server.make_url("")).rstrip("/")
    yield fake
    await server.close()


@pytest.fixture
def xsettings(settings, xr):
    return settings.model_copy(update={
        "xrocket_api_token": TOKEN, "xrocket_webhook_secret": SECRET, "xrocket_api_base_url": xr.base_url,
        "xrocket_webhook_url": "https://shop.example/webhooks/xrocket"})


def provider(xsettings) -> XRocketProvider:
    return PaymentRegistry(xsettings).get("xrocket")


async def make_paid_ready_order(session, xsettings, kind="account"):
    user, _ = await UserRepository(session).upsert(USER_ID, "buyer", "Buyer")
    svc = OrderService(session, xsettings)
    if kind == "account":
        p = await AdminService(session, SecretBox(xsettings.encryption_key)).add_product(
            ADMIN_ID, title="US", country="USA", region="", characteristics="", description="",
            price=Decimal("15000"), secret="LOGIN/PASS", category_name=None)
        order = await svc.create_account_order(user, p.id, "x1")
    else:
        order = await svc.create_stars_order(user, 100, "durov", "s1")
    inv = await provider(xsettings).create_invoice(order.id, order.total, "KZT", "test", 1800, USER_ID)
    payment = await svc.attach_payment(order, "xrocket", inv.external_id, inv.pay_url, inv.pay_asset,
                                       inv.pay_amount, inv.exchange_rate)
    await session.commit()
    return order, payment


def envelope(xr, inv_id, status="paid", event_id="evt-1", event="invoice_status_changed"):
    inv = dict(xr.invoices[inv_id], status=status)
    return {"id": event_id, "type": "invoice", "timestamp": "2026-11-28T10:30:00.000Z",
            "data": {"event": event, "invoice": inv}}


def signed_headers(raw: bytes, secret=SECRET, ts: int | None = None, version="v1"):
    ts = str(int(time.time() * 1000) if ts is None else ts)
    return {"Signature": sign(secret, ts, raw), "Signature-Version": version, "Signature-Timestamp": ts,
            "Content-Type": "application/json"}


@pytest.fixture
async def webhook(sessionmaker, xsettings):
    outcomes = []

    async def on_outcome(o):
        outcomes.append(o.kind)

    client = TestClient(TestServer(create_webhook_app(sessionmaker, xsettings, on_outcome)))
    await client.start_server()
    client.outcomes = outcomes
    yield client
    await client.close()


async def post(client, payload: dict, **kw):
    raw = json.dumps(payload).encode()
    return await client.post("/webhooks/xrocket", data=raw, headers=signed_headers(raw, **kw))


# ---------------- amount conversion ----------------
def test_crypto_amount_rounds_up():
    assert crypto_amount(Decimal("15000"), Decimal("458.865"), 4) == Decimal("32.6894")  # 32.68935... rounded up
    assert crypto_amount(Decimal("459.03"), Decimal("459.03"), 4) == Decimal("1.0000")
    assert crypto_amount(Decimal("1"), Decimal("1000000"), 2) == Decimal("0.01")  # never zero
    amt = crypto_amount(Decimal("12345.67"), Decimal("458.865"), 4)
    assert amt * Decimal("458.865") >= Decimal("12345.67")
    with pytest.raises(PaymentProviderError):
        crypto_amount(Decimal("1"), Decimal("0"), 4)


# ---------------- invoice creation ----------------
async def test_create_invoice_request_and_link(xr, xsettings):
    inv = await provider(xsettings).create_invoice(42, Decimal("15000.00"), "KZT", "Заказ #42", 1800, USER_ID)
    body = xr.created[-1]
    assert xr.auth[-1] == f"Bearer {TOKEN}"
    assert body["priceCurrency"] == "USDT" and body["payCurrencies"] == ["USDT"]
    assert body["priceAmount"] == "32.6894" and body["clientInvoiceId"] == "order-42"
    assert body["expiresIn"] == 1800 * 1000
    assert body["callback"] == {"callbackUrl": "https://shop.example/webhooks/xrocket",
                                "payload": {"orderId": "42"}}
    assert body["customer"] == {"telegramId": str(USER_ID)}
    assert inv.external_id == "inv_1" and inv.pay_url == "https://t.me/xrocket?start=inv_1"
    assert inv.pay_amount == Decimal("32.6894") and inv.exchange_rate == Decimal("458.865")


@pytest.mark.parametrize("status,code", [(401, "unauthorized"), (400, "amount_too_small"),
                                         (429, "rate_limit_exceeded"), (500, "internal_error")])
async def test_create_invoice_api_errors(xr, xsettings, status, code):
    xr.fail_create = (status, code)
    with pytest.raises(PaymentProviderError) as e:
        await provider(xsettings).create_invoice(1, Decimal("100"), "KZT", "x", 60)
    assert e.value.http_status == status and e.value.problem_type == f"/api/problems/{code}"
    assert TOKEN not in str(e.value)


async def test_wrong_token_and_network_error(xr, xsettings):
    bad = xsettings.model_copy(update={"xrocket_api_token": "wrong"})
    with pytest.raises(PaymentProviderError) as e:
        await provider(bad).create_invoice(1, Decimal("100"), "KZT", "x", 60)
    assert e.value.http_status == 401
    down = xsettings.model_copy(update={"xrocket_api_base_url": "http://127.0.0.1:9"})
    with pytest.raises(PaymentProviderError, match="network"):
        await provider(down).get_invoice("inv_1")


def test_token_not_in_repr(xsettings):
    assert TOKEN not in repr(provider(xsettings)) and TOKEN not in repr(xsettings)
    assert SECRET not in repr(xsettings) and xsettings.bot_token not in repr(xsettings)


def test_mainnet_requires_explicit_opt_in(settings):
    from config import XROCKET_MAINNET_URL
    with pytest.raises(ValueError, match="XROCKET_ALLOW_MAINNET"):
        type(settings)(**{**settings.model_dump(), "xrocket_api_token": "t", "xrocket_webhook_secret": "s",
                          "xrocket_api_base_url": XROCKET_MAINNET_URL})
    ok = type(settings)(**{**settings.model_dump(), "xrocket_api_token": "t", "xrocket_webhook_secret": "s",
                           "xrocket_api_base_url": XROCKET_MAINNET_URL, "xrocket_allow_mainnet": True})
    assert not ok.xrocket_is_testnet
    with pytest.raises(ValueError, match="WEBHOOK_SECRET"):
        type(settings)(**{**settings.model_dump(), "xrocket_api_token": "t"})
    assert type(settings)(**settings.model_dump()).xrocket_is_testnet  # testnet is the default


def test_registry(settings, xsettings):
    assert [p.name for p in PaymentRegistry(settings).available()] == ["manual"]
    assert [p.name for p in PaymentRegistry(xsettings).available()] == ["xrocket", "manual"]


# ---------------- signature ----------------
def test_signature_verification():
    raw = b'{"id":"1","type":"invoice"}'
    now = 1_761_724_800_123
    good = {"Signature": sign(SECRET, str(now), raw), "Signature-Version": "v1", "Signature-Timestamp": str(now)}
    verify_signature(SECRET, good, raw, now_ms=now)
    verify_signature(SECRET, good, raw, now_ms=now + 299_000)
    cases = [
        ({**good, "Signature": "0" * 64}, raw, now, "invalid"),
        (good, raw + b" ", now, "invalid"),                          # body tampered / re-serialized
        ({**good, "Signature-Version": "v2"}, raw, now, "version"),
        ({k: v for k, v in good.items() if k != "Signature"}, raw, now, "missing"),
        (good, raw, now + 301_000, "stale"),                         # replay of an old webhook
        (good, raw, now - 301_000, "stale"),
        ({**good, "Signature-Timestamp": "abc"}, raw, now, "timestamp"),
    ]
    for headers, body, at, reason in cases:
        with pytest.raises(SignatureError, match=reason):
            verify_signature(SECRET, headers, body, now_ms=at)
    with pytest.raises(SignatureError, match="invalid"):
        verify_signature("other-secret", good, raw, now_ms=now)


# ---------------- webhook end-to-end ----------------
async def test_webhook_paid_delivers_once(xr, xsettings, sessionmaker, webhook):
    async with sessionmaker() as s:
        order, payment = await make_paid_ready_order(s, xsettings)
    evt = envelope(xr, payment.external_id)
    r1 = await post(webhook, evt)
    r2 = await post(webhook, evt)                                   # same delivery id (retry)
    r3 = await post(webhook, {**evt, "id": "evt-2"})                # different delivery, same state
    assert (r1.status, await r1.text()) == (200, "delivered")
    assert (r2.status, await r2.text()) == (200, "duplicate")
    assert (r3.status, await r3.text()) == (200, "duplicate")
    assert webhook.outcomes == ["delivered", "duplicate"]
    async with sessionmaker() as s:
        o = await s.get(Order, order.id)
        p = await s.get(Payment, payment.id)
        assert o.status == OrderStatus.COMPLETED and o.product.status == ProductStatus.SOLD
        assert p.status == PaymentStatus.CONFIRMED and p.provider_status == "paid"
        assert await s.scalar(select(func.count(Transaction.id))) == 1
        assert await s.scalar(select(func.count(WebhookEvent.id))) == 2


async def test_webhook_rejects_bad_signature_and_replay(xr, xsettings, sessionmaker, webhook):
    async with sessionmaker() as s:
        order, payment = await make_paid_ready_order(s, xsettings)
    evt = envelope(xr, payment.external_id)
    assert (await post(webhook, evt, secret="forged")).status == 401
    assert (await post(webhook, evt, ts=int(time.time() * 1000) - 10 * 60 * 1000)).status == 401
    assert (await post(webhook, evt, version="v0")).status == 401
    raw = json.dumps(evt).encode()
    assert (await webhook.post("/webhooks/xrocket", data=raw)).status == 401
    async with sessionmaker() as s:
        assert (await s.get(Order, order.id)).status == OrderStatus.PENDING_PAYMENT
        assert await s.scalar(select(func.count(WebhookEvent.id))) == 0


async def test_webhook_amount_mismatch_not_delivered(xr, xsettings, sessionmaker, webhook):
    async with sessionmaker() as s:
        order, payment = await make_paid_ready_order(s, xsettings)
    evt = envelope(xr, payment.external_id)
    evt["data"]["invoice"]["priceAmount"] = "1.00"
    r = await post(webhook, evt)
    assert await r.text() == "amount_mismatch"
    evt2 = envelope(xr, payment.external_id, event_id="evt-x")
    evt2["data"]["invoice"]["priceCurrency"] = "BTC"
    assert await (await post(webhook, evt2)).text() == "amount_mismatch"
    async with sessionmaker() as s:
        assert (await s.get(Order, order.id)).status == OrderStatus.PENDING_PAYMENT


@pytest.mark.parametrize("status,order_status,payment_status", [
    ("expired", OrderStatus.EXPIRED, PaymentStatus.EXPIRED),
    ("cancelled", OrderStatus.CANCELLED, PaymentStatus.REJECTED),
])
async def test_webhook_expired_cancelled_release(xr, xsettings, sessionmaker, webhook, status, order_status,
                                                 payment_status):
    async with sessionmaker() as s:
        order, payment = await make_paid_ready_order(s, xsettings)
    assert await (await post(webhook, envelope(xr, payment.external_id, status))).text() == "closed"
    async with sessionmaker() as s:
        o = await s.get(Order, order.id)
        assert o.status == order_status and o.product.status == ProductStatus.AVAILABLE
        assert (await s.get(Payment, payment.id)).status == payment_status
    # a late "paid" for the closed order must not deliver goods
    r = await post(webhook, envelope(xr, payment.external_id, "paid", event_id="evt-late"))
    assert await r.text() == "late_payment"
    async with sessionmaker() as s:
        assert (await s.get(Order, order.id)).status == order_status


async def test_webhook_partially_paid(xr, xsettings, sessionmaker, webhook):
    async with sessionmaker() as s:
        order, payment = await make_paid_ready_order(s, xsettings)
    r1 = await post(webhook, envelope(xr, payment.external_id, "partially_paid"))
    r2 = await post(webhook, envelope(xr, payment.external_id, "partially_paid", event_id="evt-2"))
    assert [await r1.text(), await r2.text()] == ["partially_paid", "noop"]
    async with sessionmaker() as s:
        o = await s.get(Order, order.id)
        assert o.status == OrderStatus.PENDING_PAYMENT and o.product.status == ProductStatus.RESERVED


async def test_webhook_ignores_other_events(xr, xsettings, sessionmaker, webhook):
    async with sessionmaker() as s:
        _, payment = await make_paid_ready_order(s, xsettings)
    pay_evt = envelope(xr, payment.external_id, event="payment_status_changed")
    assert await (await post(webhook, pay_evt)).text() == "ignored:event"
    assert await (await post(webhook, {"id": "c1", "type": "cheque", "data": {}})).text() == "ignored:type"
    unknown = envelope(xr, payment.external_id, event_id="u1")
    unknown["data"]["invoice"]["id"] = "inv_404"
    assert await (await post(webhook, unknown)).text() == "ignored:unknown-invoice"
    bad = b"not json"
    assert (await webhook.post("/webhooks/xrocket", data=bad, headers=signed_headers(bad))).status == 400


async def test_webhook_stars_order_goes_to_paid(xr, xsettings, sessionmaker, webhook):
    async with sessionmaker() as s:
        order, payment = await make_paid_ready_order(s, xsettings, kind="stars")
    assert await (await post(webhook, envelope(xr, payment.external_id))).text() == "delivered"
    async with sessionmaker() as s:
        assert (await s.get(Order, order.id)).status == OrderStatus.PAID


# ---------------- reconciliation (missed webhooks) ----------------
async def test_reconcile_catches_missed_webhook(xr, xsettings, sessionmaker, harness):
    async with sessionmaker() as s:
        order, payment = await make_paid_ready_order(s, xsettings)
    registry = PaymentRegistry(xsettings)
    box = SecretBox(xsettings.encryption_key)
    assert await reconcile_once(sessionmaker, xsettings, registry, harness.dp["notifier"], box) == {"noop": 1}
    xr.invoices[payment.external_id]["status"] = "paid"
    assert await reconcile_once(sessionmaker, xsettings, registry, harness.dp["notifier"], box) == {"delivered": 1}
    assert any("LOGIN/PASS" in t for t in harness.mock.sent_to(USER_ID))
    # nothing pending anymore → second run does nothing, no double delivery
    assert await reconcile_once(sessionmaker, xsettings, registry, harness.dp["notifier"], box) == {}
    async with sessionmaker() as s:
        assert (await s.get(Order, order.id)).status == OrderStatus.COMPLETED


async def test_apply_rejects_foreign_invoice_link(xr, xsettings, sessionmaker):
    async with sessionmaker() as s:
        order, payment = await make_paid_ready_order(s, xsettings)
    async with sessionmaker() as s:
        payment = await s.get(Payment, payment.id)
        state = await provider(xsettings).get_invoice(payment.external_id)
        state.status, state.client_invoice_id = "paid", "order-999"
        assert (await apply_invoice_state(s, xsettings, payment, state)).kind == "unknown"


# ---------------- bot flow ----------------
@pytest.fixture
async def xharness(xsettings, sessionmaker):
    from aiogram import Bot

    from bot.app import create_dispatcher

    from .conftest import Harness, MockSession
    mock = MockSession()
    bot = Bot("123456:TEST-TOKEN", session=mock)
    return Harness(create_dispatcher(xsettings, sessionmaker, bot), bot, mock)


async def test_bot_pay_with_xrocket_and_check(xr, xsettings, sessionmaker, xharness):
    h = xharness
    async with sessionmaker() as s:
        p = await AdminService(s, SecretBox(xsettings.encryption_key)).add_product(
            ADMIN_ID, title="US", country="USA", region="", characteristics="", description="",
            price=Decimal("15000"), secret="LOGIN/PASS", category_name=None)
        await s.commit()
    await h.message("/start")
    await h.click(f"cat:buy::0:{p.id}")
    await h.click(h.button("✅ Подтвердить"))
    await h.click(h.button("🚀 Криптовалюта (xRocket)"))
    text = h.mock.last_text()
    assert "15 000 ₸" in text and "32.6894 USDT" in text and "458.865 ₸" in text
    assert h.buttons()["💳 Перейти к оплате"] == "https://t.me/xrocket?start=inv_1"
    await h.click(h.button("🔄 Проверить оплату"))
    assert h.mock.alerts()[-1] == "⏳ Оплата пока не поступила"
    xr.invoices["inv_1"]["status"] = "paid"
    await h.click(h.button("🔄 Проверить оплату"))
    assert any("LOGIN/PASS" in t for t in h.mock.sent_to(USER_ID))
    assert "Выполнен" in h.mock.last_text() and not h.mock.alerts()[-1].startswith("⚠️")
    async with sessionmaker() as s:
        pay = await s.scalar(select(Payment))
        assert pay.external_id == "inv_1" and pay.order_id == 1 and pay.pay_amount == Decimal("32.6894")
        assert (await s.get(Order, 1)).status == OrderStatus.COMPLETED


async def test_bot_cancel_closes_invoice(xr, xsettings, sessionmaker, xharness):
    h = xharness
    await h.message("/start")
    await h.click("st:pack:100")
    await h.message("durov")
    await h.click(h.button("✅ Подтвердить"))
    await h.click(h.button("🚀"))
    await h.click(h.button("✖️ Отменить заказ"))
    assert xr.deleted == ["inv_1"]


async def test_bot_invoice_error_is_reported(xr, xsettings, sessionmaker, xharness):
    h = xharness
    xr.fail_create = (500, "internal_error")
    await h.message("/start")
    await h.click("st:pack:100")
    await h.message("durov")
    await h.click(h.button("✅ Подтвердить"))
    await h.click(h.button("🚀"))
    assert "недоступна" in h.mock.alerts()[-1]
    async with sessionmaker() as s:
        assert await s.scalar(select(func.count(Payment.id))) == 0
