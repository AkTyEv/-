from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal
from typing import Protocol


@dataclass
class Invoice:
    external_id: str
    pay_url: str | None
    pay_asset: str | None = None
    pay_amount: Decimal | None = None
    exchange_rate: Decimal | None = None


@dataclass
class InvoiceState:
    """Provider-side invoice state, normalized."""
    external_id: str
    status: str                     # provider status verbatim (e.g. active, paid, expired, cancelled)
    price_amount: Decimal | None = None
    price_currency: str | None = None
    client_invoice_id: str | None = None


class PaymentProviderError(Exception):
    def __init__(self, message: str, problem_type: str | None = None, http_status: int | None = None):
        super().__init__(message)
        self.problem_type = problem_type
        self.http_status = http_status


class PaymentProvider(Protocol):
    name: str
    title: str
    automatic: bool  # True when payment status can be fetched from the provider API

    async def create_invoice(self, order_id: int, amount: Decimal, currency: str, description: str,
                             expires_in: int, customer_tg_id: int | None = None) -> Invoice: ...

    async def get_invoice(self, external_id: str) -> InvoiceState: ...

    async def cancel_invoice(self, external_id: str) -> None: ...
