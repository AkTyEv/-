from __future__ import annotations

from config import Settings

from .base import Invoice, InvoiceState, PaymentProvider, PaymentProviderError
from .manual import ManualProvider
from .xrocket import XRocketProvider


class PaymentRegistry:
    def __init__(self, settings: Settings):
        self.providers: dict[str, PaymentProvider] = {}
        if settings.xrocket_enabled:
            self.providers["xrocket"] = XRocketProvider(
                settings.xrocket_api_token, settings.xrocket_api_base_url, settings.xrocket_asset,
                settings.xrocket_amount_decimals, settings.xrocket_webhook_url)
        if settings.manual_payment_enabled:
            self.providers["manual"] = ManualProvider(settings.manual_payment_details)

    def get(self, name: str) -> PaymentProvider | None:
        return self.providers.get(name)

    def available(self) -> list[PaymentProvider]:
        return list(self.providers.values())


__all__ = ["Invoice", "InvoiceState", "PaymentProvider", "PaymentProviderError", "ManualProvider",
           "XRocketProvider", "PaymentRegistry"]
