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
        # Always registered; whether it is offered is decided at runtime by manual_flow.get_config()
        # (admin can switch it on/off and edit requisites in the bot).
        self.providers["manual"] = ManualProvider(settings.manual_payment_details)

    def get(self, name: str) -> PaymentProvider | None:
        return self.providers.get(name)

    def available(self) -> list[PaymentProvider]:
        return list(self.providers.values())

    async def offered(self, session, settings: Settings) -> list[PaymentProvider]:
        """Providers to show to a buyer right now (manual only when enabled and requisites are set)."""
        from .manual_flow import get_config
        cfg = await get_config(session, settings)
        return [p for p in self.providers.values() if p.name != "manual" or cfg.usable]


__all__ = ["Invoice", "InvoiceState", "PaymentProvider", "PaymentProviderError", "ManualProvider",
           "XRocketProvider", "PaymentRegistry"]
