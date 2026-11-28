"""Crypto Pay API (@CryptoBot) integration: https://help.crypt.bot/crypto-pay-api"""
from __future__ import annotations

from decimal import Decimal

import aiohttp

from .base import Invoice, PaymentProviderError


class CryptoPayProvider:
    name = "cryptopay"
    title = "🪙 Криптовалюта (CryptoBot)"

    def __init__(self, token: str, base_url: str, session: aiohttp.ClientSession | None = None):
        self.token = token
        self.base_url = base_url.rstrip("/")
        self._session = session

    async def _call(self, method: str, payload: dict) -> dict:
        own = self._session is None
        session = self._session or aiohttp.ClientSession()
        try:
            async with session.post(f"{self.base_url}/{method}", json=payload,
                                    headers={"Crypto-Pay-API-Token": self.token},
                                    timeout=aiohttp.ClientTimeout(total=15)) as resp:
                data = await resp.json(content_type=None)
        except (aiohttp.ClientError, TimeoutError) as e:
            raise PaymentProviderError(f"CryptoPay network error: {e}") from e
        finally:
            if own:
                await session.close()
        if not data.get("ok"):
            raise PaymentProviderError(f"CryptoPay error: {data.get('error')}")
        return data["result"]

    async def create_invoice(self, order_id: int, amount: Decimal, currency: str, description: str,
                             expires_in: int) -> Invoice:
        result = await self._call("createInvoice", {
            "currency_type": "fiat",
            "fiat": currency.upper(),
            "amount": str(amount),
            "description": description[:1024],
            "payload": f"order:{order_id}",
            "expires_in": max(60, expires_in),
            "allow_comments": False,
        })
        url = result.get("bot_invoice_url") or result.get("pay_url")
        return Invoice(external_id=str(result["invoice_id"]), pay_url=url)

    async def is_paid(self, external_id: str) -> bool:
        result = await self._call("getInvoices", {"invoice_ids": external_id})
        items = result.get("items", []) if isinstance(result, dict) else result
        return any(str(i.get("invoice_id")) == external_id and i.get("status") == "paid" for i in items)
