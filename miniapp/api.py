"""JSON API for the Mini App. Everything is computed server-side: the client sends only
the pack size, an optional recipient and a request id; user identity comes from signed initData."""
from __future__ import annotations

import logging
import re
from pathlib import Path

from aiohttp import web
from sqlalchemy.ext.asyncio import AsyncSession

from config import Settings
from database.models import Order, OrderStatus, OrderType, PaymentStatus, User
from database.repositories import OrderRepository, ProductRepository, UserRepository
from services.bans import BanService
from services.notifications import Notifier
from services.orders.service import OrderError, OrderService
from services.payments import PaymentProviderError, PaymentRegistry
from services.payments.checkout import CheckoutError, refresh_payment, start_payment
from services.payments.effects import handle_outcome
from utils.formatting import STATUS_LABELS, money, plain_decimal
from utils.security import SecretBox
from utils.validators import parse_username

from .auth import InitDataError, validate_init_data

log = logging.getLogger(__name__)
STATIC = Path(__file__).parent / "static"
STAR_PACKS = (50, 100, 250, 500, 1000)
ACCOUNTS_PER_PAGE = 10
POPULAR = (250, 500, 1000)
REQUEST_ID_RE = re.compile(r"^[A-Za-z0-9-]{16,64}$")
STATUS_KEYS = {
    OrderStatus.PENDING_PAYMENT: "pending", OrderStatus.AWAITING_CONFIRMATION: "checking",
    OrderStatus.PAID: "paid", OrderStatus.COMPLETED: "completed",
    OrderStatus.CANCELLED: "cancelled", OrderStatus.EXPIRED: "expired",
}


class Ctx:
    def __init__(self, sessionmaker, settings: Settings, payments: PaymentRegistry, notifier: Notifier | None,
                 box: SecretBox):
        self.sessionmaker, self.settings, self.payments, self.notifier, self.box = \
            sessionmaker, settings, payments, notifier, box


def _error(status: int, message: str) -> web.Response:
    return web.json_response({"error": message}, status=status)


def _strip(label: str) -> str:
    return label.split(" ", 1)[1] if " " in label else label


def order_json(o: Order, payment=None) -> dict:
    data = {
        "id": o.id, "type": o.type.value, "status": STATUS_KEYS[o.status],
        "status_label": _strip(STATUS_LABELS[o.status]),
        "title": (f"{o.stars_amount} Stars" if o.type == OrderType.STARS
                  else (o.product.title if o.product else "Аккаунт")),
        "stars": o.stars_amount, "recipient": o.recipient_username,
        "amount": str(o.amount), "discount": str(o.discount), "total": str(o.total),
        "total_fmt": money(o.total), "amount_fmt": money(o.amount), "discount_fmt": money(o.discount),
        "product": ({"sku": o.product.sku, "country": o.product.country, "region": o.product.region}
                    if o.type == OrderType.ACCOUNT and o.product else None),
        "created_at": o.created_at.isoformat() + "Z",
        "expires_at": o.expires_at.isoformat() + "Z" if o.expires_at else None,
    }
    if payment is not None:
        data["payment"] = {
            "provider": payment.provider, "status": payment.status.value,
            "pay_url": payment.pay_url if payment.status == PaymentStatus.PENDING else None,
            "pay_amount": plain_decimal(payment.pay_amount) if payment.pay_amount is not None else None,
            "pay_asset": payment.pay_asset,
            "rate": format(payment.exchange_rate.normalize(), "f") if payment.exchange_rate else None,
        }
    return data


def product_json(p) -> dict:
    """Public product fields only (whitelist). No credentials of any kind are ever exposed."""
    return {
        "id": p.id, "sku": p.sku, "title": p.title, "country": p.country, "region": p.region,
        "characteristics": p.characteristics, "description": p.description,
        "category": p.category.name if p.category else None,
        "price": str(p.price), "price_fmt": money(p.price),
        "available": p.status.value == "available",
    }


def setup_miniapp(app: web.Application, ctx: Ctx) -> None:
    settings = ctx.settings

    @web.middleware
    async def auth_mw(request: web.Request, handler):
        if not request.path.startswith("/api/miniapp/"):
            return await handler(request)
        raw = request.headers.get("Authorization", "")
        init_data = raw[4:] if raw.startswith("tma ") else ""
        try:
            wa = validate_init_data(init_data, settings.bot_token, settings.miniapp_init_data_max_age)
        except InitDataError as e:
            return _error(401, f"unauthorized: {e}")
        async with ctx.sessionmaker() as session:
            user, _ = await UserRepository(session).upsert(wa.id, wa.username, wa.first_name)
            ban = None if wa.id in settings.admin_ids else await BanService(session).active_ban(wa.id)
            if ban is not None:
                await session.commit()
                return web.json_response({
                    "error": "Доступ ограничен", "banned": True, "reason": ban.reason or None,
                    "permanent": ban.expires_at is None,
                    "until": ban.expires_at.isoformat() + "Z" if ban.expires_at else None,
                }, status=403)
            request["session"], request["user"], request["user_id"] = session, user, user.id
            request["tg_id"] = user.telegram_id
            try:
                response = await handler(request)
                await session.commit()
                return response
            except web.HTTPException:
                await session.rollback()
                raise
            except Exception:
                await session.rollback()
                log.exception("miniapp api error")
                return _error(500, "Внутренняя ошибка. Попробуйте ещё раз.")

    app.middlewares.append(auth_mw)
    routes = web.RouteTableDef()

    def xrocket():
        provider = ctx.payments.get("xrocket")
        if provider is None:
            return None, "Онлайн-оплата пока не подключена."
        if settings.miniapp_testnet_only and not settings.xrocket_is_testnet:
            return None, "Оплата в Mini App сейчас доступна только в тестовом режиме."
        return provider, None

    async def own_order(request) -> Order:
        try:
            oid = int(request.match_info["order_id"])
        except ValueError:
            raise web.HTTPNotFound() from None
        order = await OrderRepository(request["session"]).get_for_user(oid, request["user_id"])
        if order is None:
            raise web.HTTPNotFound(text='{"error": "Заказ не найден"}', content_type="application/json")
        return order

    @routes.get("/api/miniapp/bootstrap")
    async def bootstrap(request):
        session: AsyncSession = request["session"]
        user: User = request["user"]
        svc = OrderService(session, settings)
        packs = []
        for n in STAR_PACKS:
            if not settings.stars_min <= n <= settings.stars_max:
                continue
            q = await svc.quote(user, svc.stars_price(n))
            packs.append({"stars": n, "amount": str(q.amount), "total": str(q.total), "discount": str(q.discount),
                          "amount_fmt": money(q.amount), "total_fmt": money(q.total),
                          "popular": n in POPULAR})
        provider, reason = xrocket()
        promo = user.active_promocode
        return web.json_response({
            "shop": "Vladik shop", "currency": settings.currency, "symbol": "₸",
            "user": {"telegram_id": user.telegram_id, "first_name": user.first_name, "username": user.username},
            "packs": packs, "promo": ({"code": promo.code, "percent": promo.discount_percent} if promo else None),
            "payments": {"available": provider is not None, "reason": reason,
                         "testnet": settings.xrocket_is_testnet},
            "support": settings.support_username,
            "accounts": {"enabled": settings.miniapp_accounts_enabled},
        })

    def accounts_guard():
        if not settings.miniapp_accounts_enabled:
            raise web.HTTPNotFound(text='{"error": "Раздел недоступен"}', content_type="application/json")

    @routes.get("/api/miniapp/accounts")
    async def accounts_list(request):
        accounts_guard()
        repo = ProductRepository(request["session"])
        country = (request.query.get("country") or "").strip()[:64] or None
        text = (request.query.get("q") or "").strip()[:64] or None
        try:
            page = max(0, min(int(request.query.get("page", "0")), 1000))
        except ValueError:
            page = 0
        items, total = await repo.search(country=country, text=text, offset=page * ACCOUNTS_PER_PAGE,
                                         limit=ACCOUNTS_PER_PAGE, miniapp_only=True)
        countries = await repo.countries(miniapp_only=True)
        return web.json_response({
            "items": [product_json(p) for p in items], "total": total, "page": page, "per_page": ACCOUNTS_PER_PAGE,
            "countries": [{"country": c, "count": n} for c, n in countries],
        })

    @routes.get("/api/miniapp/accounts/{product_id}")
    async def account_view(request):
        accounts_guard()
        try:
            pid = int(request.match_info["product_id"])
        except ValueError:
            return _error(404, "Товар не найден")
        p = await ProductRepository(request["session"]).get_for_miniapp(pid)
        if p is None:
            return _error(404, "Товар недоступен")
        q = await OrderService(request["session"], settings).quote(request["user"], p.price)
        return web.json_response({**product_json(p), "total": str(q.total), "total_fmt": money(q.total),
                                  "discount": str(q.discount)})

    @routes.get("/api/miniapp/orders")
    async def list_orders(request):
        orders, total = await OrderRepository(request["session"]).list_for_user(request["user"].id, 0, 50)
        return web.json_response({"total": total, "items": [order_json(o) for o in orders]})

    @routes.post("/api/miniapp/orders")
    async def create_order(request):
        try:
            body = await request.json()
            request_id = str(body.get("request_id", ""))
            if body.get("product_id") is not None:
                return await create_account_order(request, int(body["product_id"]), request_id)
            stars = int(body.get("stars"))
        except (ValueError, TypeError, AttributeError):
            return _error(400, "Некорректный запрос")
        if stars not in STAR_PACKS:
            return _error(400, "Такого пакета нет")
        if not REQUEST_ID_RE.fullmatch(request_id):
            return _error(400, "Некорректный идентификатор запроса")
        user: User = request["user"]
        raw_recipient = body.get("recipient") or user.username or ""
        recipient = parse_username(str(raw_recipient))
        if not recipient:
            return _error(400, "Укажите корректный username получателя")
        try:
            order = await OrderService(request["session"], settings).create_stars_order(
                user, stars, recipient, f"mini:{user.id}:{request_id}")
        except OrderError as e:
            return _error(409, str(e))
        return web.json_response(order_json(order), status=201)

    async def create_account_order(request, product_id: int, request_id: str):
        accounts_guard()
        if not REQUEST_ID_RE.fullmatch(request_id):
            return _error(400, "Некорректный идентификатор запроса")
        session: AsyncSession = request["session"]
        user: User = request["user"]
        idem = f"mini-acc:{user.id}:{request_id}"
        existing = await OrderRepository(session).by_idempotency(idem)
        if existing is None and await ProductRepository(session).get_for_miniapp(product_id) is None:
            return _error(409, "Этот аккаунт уже зарезервирован или недоступен")
        try:
            order = await OrderService(session, settings).create_account_order(user, product_id, idem)
        except OrderError as e:
            return _error(409, str(e))
        return web.json_response(order_json(order), status=201)

    @routes.get("/api/miniapp/orders/{order_id}")
    async def get_order(request):
        order = await own_order(request)
        payment = await OrderRepository(request["session"]).latest_payment(order.id)
        return web.json_response(order_json(order, payment))

    @routes.post("/api/miniapp/orders/{order_id}/pay")
    async def pay(request):
        order = await own_order(request)
        provider, reason = xrocket()
        if provider is None:
            return _error(503, reason)
        try:
            payment = await start_payment(request["session"], settings, provider, order, request["tg_id"])
        except CheckoutError as e:
            return _error(409, str(e))
        return web.json_response(order_json(order, payment))

    @routes.post("/api/miniapp/orders/{order_id}/refresh")
    async def refresh(request):
        session: AsyncSession = request["session"]
        order = await own_order(request)
        payment = await OrderRepository(session).latest_payment(order.id)
        provider = ctx.payments.get(payment.provider) if payment else None
        if payment is not None and provider is not None and provider.automatic \
                and payment.status == PaymentStatus.PENDING:
            try:
                outcome, _ = await refresh_payment(session, settings, provider, payment)
            except CheckoutError as e:
                return _error(502, str(e))
            await session.commit()
            if ctx.notifier:
                await handle_outcome(outcome, ctx.notifier, ctx.box, settings)
            session.expire_all()
            order = await own_order(request)
            payment = await OrderRepository(session).latest_payment(order.id)
        return web.json_response(order_json(order, payment))

    @routes.post("/api/miniapp/orders/{order_id}/cancel")
    async def cancel(request):
        session: AsyncSession = request["session"]
        order = await own_order(request)
        payment = await OrderRepository(session).latest_payment(order.id)
        if not await OrderService(session, settings).cancel_by_user(order.id, request["user"]):
            return _error(409, "Этот заказ нельзя отменить")
        await session.commit()
        provider = ctx.payments.get(payment.provider) if payment else None
        if provider is not None and provider.automatic:
            try:
                await provider.cancel_invoice(payment.external_id)
            except PaymentProviderError as e:
                log.warning("could not cancel invoice for order %s: %s", order.id, e)
        session.expire_all()
        order = await own_order(request)
        return web.json_response(order_json(order))

    app.add_routes(routes)

    async def index(_):
        resp = web.FileResponse(STATIC / "index.html")
        resp.headers["Cache-Control"] = "no-cache"
        resp.headers["Content-Security-Policy"] = (
            "default-src 'self'; script-src 'self' https://telegram.org; "
            "style-src 'self' https://fonts.googleapis.com; font-src https://fonts.gstatic.com; "
            "img-src 'self' data:; connect-src 'self'; frame-ancestors https://web.telegram.org https://*.telegram.org")
        resp.headers["X-Content-Type-Options"] = "nosniff"
        resp.headers["Referrer-Policy"] = "no-referrer"
        return resp

    async def to_app(_):
        raise web.HTTPFound("/app/")

    app.router.add_get("/app", to_app)
    app.router.add_get("/app/", index)
    app.router.add_static("/app/static/", STATIC, show_index=False)
