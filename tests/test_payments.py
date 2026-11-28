from __future__ import annotations

from decimal import Decimal

import pytest
from aiohttp import web

from services.payments import CryptoPayProvider, PaymentProviderError, PaymentRegistry


@pytest.fixture
async def cryptopay_server(unused_tcp_port_factory=None):
    state = {"paid": False, "token": None, "payload": None}

    async def create(request):
        state["token"] = request.headers.get("Crypto-Pay-API-Token")
        state["payload"] = await request.json()
        return web.json_response({"ok": True, "result": {"invoice_id": 42, "bot_invoice_url": "https://t.me/CryptoBot?start=IV42"}})

    async def get(request):
        status = "paid" if state["paid"] else "active"
        return web.json_response({"ok": True, "result": {"items": [{"invoice_id": 42, "status": status}]}})

    async def bad(request):
        return web.json_response({"ok": False, "error": {"code": 401, "name": "UNAUTHORIZED"}})

    app = web.Application()
    app.router.add_post("/api/createInvoice", create)
    app.router.add_post("/api/getInvoices", get)
    app.router.add_post("/bad/createInvoice", bad)
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, "127.0.0.1", 0)
    await site.start()
    port = site._server.sockets[0].getsockname()[1]
    yield f"http://127.0.0.1:{port}", state
    await runner.cleanup()


async def test_cryptopay_invoice_and_status(cryptopay_server):
    base, state = cryptopay_server
    provider = CryptoPayProvider("tok", f"{base}/api")
    inv = await provider.create_invoice(7, Decimal("150.00"), "KZT", "order", 1800)
    assert inv.external_id == "42" and inv.pay_url.endswith("IV42")
    assert state["token"] == "tok" and state["payload"]["fiat"] == "KZT" and state["payload"]["amount"] == "150.00"
    assert not await provider.is_paid("42")
    state["paid"] = True
    assert await provider.is_paid("42")


async def test_cryptopay_error(cryptopay_server):
    base, _ = cryptopay_server
    with pytest.raises(PaymentProviderError):
        await CryptoPayProvider("tok", f"{base}/bad").create_invoice(1, Decimal("1"), "KZT", "x", 60)


def test_registry(settings):
    assert [p.name for p in PaymentRegistry(settings).available()] == ["manual"]
    s2 = settings.model_copy(update={"cryptopay_token": "abc", "manual_payment_enabled": False})
    assert [p.name for p in PaymentRegistry(s2).available()] == ["cryptopay"]
