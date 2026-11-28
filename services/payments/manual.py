from __future__ import annotations

import secrets
from decimal import Decimal

from .base import Invoice


class ManualProvider:
    """Payment by bank/requisites transfer, confirmed by an administrator in the bot."""

    name = "manual"
    title = "💳 Перевод по реквизитам"

    def __init__(self, details: str):
        self.details = details

    async def create_invoice(self, order_id: int, amount: Decimal, currency: str, description: str,
                             expires_in: int) -> Invoice:
        return Invoice(external_id=f"M{order_id}-{secrets.token_hex(4)}", pay_url=None)

    async def is_paid(self, external_id: str) -> bool:
        # Manual payments are never auto-confirmed: only an administrator can confirm.
        return False
