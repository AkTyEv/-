from __future__ import annotations

from config import Settings

from .base import Invoice, PaymentProvider, PaymentProviderError
from .cryptopay import CryptoPayProvider
from .manual import ManualProvider


class PaymentRegistry:
    def __init__(self, settings: Settings):
        self.providers: dict[str, PaymentProvider] = {}
        if settings.cryptopay_token:
            self.providers["cryptopay"] = CryptoPayProvider(settings.cryptopay_token, settings.cryptopay_url)
        if settings.manual_payment_enabled:
            self.providers["manual"] = ManualProvider(settings.manual_payment_details)

    def get(self, name: str) -> PaymentProvider | None:
        return self.providers.get(name)

    def available(self) -> list[PaymentProvider]:
        return list(self.providers.values())


__all__ = ["Invoice", "PaymentProvider", "PaymentProviderError", "CryptoPayProvider",
           "ManualProvider", "PaymentRegistry"]
