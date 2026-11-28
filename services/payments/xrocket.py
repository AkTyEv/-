"""xRocket Pay API client (current Pay API, not Legacy).

Docs: https://docs.xrocket.exchange/api/pay/reference/pay-rest-api
Endpoints used:
  GET    /api/v1/rates?base=<FIAT>&assets=<ASSET>   -> [{"currency", "rate"}]  (price of 1 asset in fiat)
  POST   /api/v1/invoices                          -> InvoiceDto
  GET    /api/v1/invoice?invoiceId=<id>            -> InvoiceDto
  DELETE /api/v1/invoice?invoiceId=<id>
Auth: "Authorization: Bearer <token>". Errors: RFC 9457 problem details ({"type", "title", "status", ...}).
"""
from __future__ import annotations

import logging
from decimal import ROUND_CEILING, Decimal, InvalidOperation

import aiohttp

from .base import Invoice, InvoiceState, PaymentProviderError

log = logging.getLogger(__name__)

INVOICE_STATUSES = {"active", "paid", "partially_paid", "expired", "cancelled"}


def client_invoice_id(order_id: int) -> str:
    return f"order-{order_id}"


def order_id_from_client_invoice_id(value: str | None) -> int | None:
    if value and value.startswith("order-") and value[6:].isdigit():
        return int(value[6:])
    return None


def crypto_amount(fiat_amount: Decimal, rate: Decimal, decimals: int) -> Decimal:
    """Fiat → crypto, always rounded UP so the buyer can never pay less than the shop price."""
    if rate <= 0:
        raise PaymentProviderError("xRocket returned non-positive rate")
    quantum = Decimal(1).scaleb(-decimals)
    amount = (fiat_amount / rate).quantize(quantum, rounding=ROUND_CEILING)
    return max(amount, quantum)


def _dec(value) -> Decimal | None:
    if value is None:
        return None
    try:
        return Decimal(str(value))
    except InvalidOperation:
        return None


class XRocketProvider:
    name = "xrocket"
    title = "🚀 Криптовалюта (xRocket)"
    automatic = True

    def __init__(self, token: str, base_url: str, asset: str = "USDT", decimals: int = 4,
                 webhook_url: str = "", session: aiohttp.ClientSession | None = None):
        self._token = token  # never logged
        self.base_url = base_url.rstrip("/")
        self.asset = asset.upper()
        self.decimals = decimals
        self.webhook_url = webhook_url
        self._session = session

    def __repr__(self) -> str:  # keep the token out of reprs / tracebacks
        return f"XRocketProvider(base_url={self.base_url!r}, asset={self.asset!r})"

    async def _request(self, method: str, path: str, *, params=None, json=None, auth: bool = True):
        headers = {"Accept": "application/json"}
        if auth:
            headers["Authorization"] = f"Bearer {self._token}"
        own = self._session is None
        session = self._session or aiohttp.ClientSession()
        try:
            async with session.request(method, f"{self.base_url}{path}", params=params, json=json,
                                       headers=headers, timeout=aiohttp.ClientTimeout(total=15)) as resp:
                status = resp.status
                text = await resp.text()
        except (aiohttp.ClientError, TimeoutError) as e:
            raise PaymentProviderError(f"xRocket network error: {type(e).__name__}") from None
        finally:
            if own:
                await session.close()
        data = None
        if text:
            try:
                import json as _json
                data = _json.loads(text)
            except ValueError:
                data = None
        if not 200 <= status < 300:
            problem = data.get("type") if isinstance(data, dict) else None
            title = data.get("title") if isinstance(data, dict) else None
            log.warning("xRocket %s %s failed: HTTP %s %s", method, path, status, problem)
            raise PaymentProviderError(f"xRocket error {status}: {title or problem or 'unknown'}",
                                       problem_type=problem, http_status=status)
        return data

    async def get_rate(self, fiat: str) -> Decimal:
        data = await self._request("GET", "/api/v1/rates", params={"base": fiat.upper(), "assets": self.asset},
                                   auth=False)
        for item in data or []:
            if isinstance(item, dict) and str(item.get("currency", "")).upper() == self.asset:
                rate = _dec(item.get("rate"))
                if rate and rate > 0:
                    return rate
        raise PaymentProviderError(f"xRocket has no {self.asset}/{fiat} rate")

    async def create_invoice(self, order_id: int, amount: Decimal, currency: str, description: str,
                             expires_in: int, customer_tg_id: int | None = None) -> Invoice:
        rate = await self.get_rate(currency)
        pay_amount = crypto_amount(amount, rate, self.decimals)
        body: dict = {
            "priceAmount": str(pay_amount),
            "priceCurrency": self.asset,
            "payCurrencies": [self.asset],
            "clientInvoiceId": client_invoice_id(order_id),
            "description": description[:1000],
            "expiresIn": max(60, expires_in) * 1000,  # milliseconds
            "callback": {"payload": {"orderId": str(order_id)}},
        }
        if self.webhook_url:
            body["callback"]["callbackUrl"] = self.webhook_url
        if customer_tg_id:
            body["customer"] = {"telegramId": str(customer_tg_id)}
        data = await self._request("POST", "/api/v1/invoices", json=body)
        if not isinstance(data, dict) or not data.get("id"):
            raise PaymentProviderError("xRocket returned invoice without id")
        link = (data.get("links") or {}).get("telegramBotLink")
        if not link:
            raise PaymentProviderError("xRocket returned invoice without payment link")
        return Invoice(external_id=str(data["id"]), pay_url=link, pay_asset=self.asset,
                       pay_amount=pay_amount, exchange_rate=rate)

    async def get_invoice(self, external_id: str) -> InvoiceState:
        data = await self._request("GET", "/api/v1/invoice", params={"invoiceId": external_id})
        return parse_invoice(data)

    async def cancel_invoice(self, external_id: str) -> None:
        try:
            await self._request("DELETE", "/api/v1/invoice", params={"invoiceId": external_id})
        except PaymentProviderError as e:
            if e.http_status != 404:
                raise


def parse_invoice(data) -> InvoiceState:
    if not isinstance(data, dict) or not data.get("id"):
        raise PaymentProviderError("malformed xRocket invoice")
    return InvoiceState(external_id=str(data["id"]), status=str(data.get("status", "")),
                        price_amount=_dec(data.get("priceAmount")),
                        price_currency=(data.get("priceCurrency") or None),
                        client_invoice_id=data.get("clientInvoiceId"))
