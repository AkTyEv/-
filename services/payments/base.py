from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal
from typing import Protocol


@dataclass
class Invoice:
    external_id: str
    pay_url: str | None


class PaymentProviderError(Exception):
    pass


class PaymentProvider(Protocol):
    name: str
    title: str

    async def create_invoice(self, order_id: int, amount: Decimal, currency: str, description: str,
                             expires_in: int) -> Invoice: ...

    async def is_paid(self, external_id: str) -> bool: ...
