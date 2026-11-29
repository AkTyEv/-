from __future__ import annotations

import secrets
from decimal import Decimal

from .base import Invoice, InvoiceState


class ManualProvider:
    """Payment by bank/requisites transfer, confirmed by an administrator in the bot."""

    name = "manual"
    title = "💳 Перевод по реквизитам (KZT)"
    automatic = False

    def __init__(self, details: str = ""):
        # Requisites are read at runtime from app_settings (services.payments.manual_flow), not stored here.
        self.details = details

    async def create_invoice(self, order_id: int, amount: Decimal, currency: str, description: str,
                             expires_in: int, customer_tg_id: int | None = None) -> Invoice:
        return Invoice(external_id=f"M{order_id}-{secrets.token_hex(4)}", pay_url=None)

    async def get_invoice(self, external_id: str) -> InvoiceState:
        # Manual payments are never auto-confirmed: only an administrator can confirm.
        return InvoiceState(external_id=external_id, status="active")

    async def cancel_invoice(self, external_id: str) -> None:
        return None
