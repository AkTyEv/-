"""Application configuration loaded from environment / .env file."""
from __future__ import annotations

import os
from decimal import Decimal
from functools import lru_cache

from dotenv import load_dotenv
from pydantic import BaseModel, Field, field_validator, model_validator

load_dotenv()

XROCKET_TESTNET_URL = "https://pay.api.testnet.xrocket.exchange"
XROCKET_MAINNET_URL = "https://pay.api.xrocket.exchange"


class Settings(BaseModel):
    bot_token: str = Field(min_length=10, repr=False)
    admin_ids: list[int] = Field(default_factory=list)
    support_username: str = "support"
    shop_name: str = "Telegram Market"

    database_url: str = "sqlite+aiosqlite:///data/market.db"
    encryption_key: str = Field(min_length=32, repr=False)

    # The shop works only in Kazakhstani tenge; not overridable from .env
    currency: str = "KZT"
    star_price: Decimal = Decimal("1.65")
    stars_min: int = 50
    stars_max: int = 100_000
    reservation_minutes: int = 30

    manual_payment_enabled: bool = True
    manual_payment_details: str = ""
    # Bank transfers reported with «Я оплатил» but not decided by an admin:
    # remind admins every N hours (0 = off); cancel and release the reservation after M hours (0 = never),
    # but never earlier than GRACE hours after the first warning actually delivered to an admin.
    manual_confirmation_remind_hours: int = Field(default=12, ge=0, le=720)
    manual_confirmation_timeout_hours: int = Field(default=72, ge=0, le=2160)
    manual_confirmation_grace_hours: int = Field(default=24, ge=1, le=720)
    # xRocket Pay API (current Pay API, not Legacy). Testnet by default.
    xrocket_api_token: str = Field(default="", repr=False)
    xrocket_webhook_secret: str = Field(default="", repr=False)
    xrocket_api_base_url: str = XROCKET_TESTNET_URL
    # Real payments must be switched on explicitly, see README
    xrocket_allow_mainnet: bool = False
    xrocket_asset: str = "USDT"
    xrocket_amount_decimals: int = Field(default=4, ge=0, le=9)
    # Public HTTPS URL xRocket will POST webhooks to (per-invoice callbackUrl)
    xrocket_webhook_url: str = ""
    webhook_listen_host: str = "0.0.0.0"
    webhook_listen_port: int = 8080
    webhook_path: str = "/webhooks/xrocket"

    fragment_stars_url: str = "https://fragment.com/stars/buy"

    @field_validator("admin_ids", mode="before")
    @classmethod
    def _parse_admins(cls, v):
        if isinstance(v, str):
            return [int(x) for x in v.replace(" ", "").split(",") if x]
        return v

    @field_validator("currency")
    @classmethod
    def _only_kzt(cls, v: str) -> str:
        return "KZT"

    @field_validator("star_price")
    @classmethod
    def _positive_price(cls, v: Decimal) -> Decimal:
        if v <= 0:
            raise ValueError("STAR_PRICE must be positive")
        return v

    @model_validator(mode="after")
    def _check_manual_confirmation(self) -> "Settings":
        remind, timeout = self.manual_confirmation_remind_hours, self.manual_confirmation_timeout_hours
        if remind > 0 and timeout > 0 and remind >= timeout:
            raise ValueError(
                f"MANUAL_CONFIRMATION_REMIND_HOURS ({remind}) must be less than "
                f"MANUAL_CONFIRMATION_TIMEOUT_HOURS ({timeout}); set either of them to 0 to disable it")
        return self

    @model_validator(mode="after")
    def _guard_mainnet(self) -> "Settings":
        self.xrocket_api_base_url = self.xrocket_api_base_url.rstrip("/")
        if (self.xrocket_api_token and self.xrocket_api_base_url == XROCKET_MAINNET_URL
                and not self.xrocket_allow_mainnet):
            raise ValueError("xRocket production API requires XROCKET_ALLOW_MAINNET=true "
                             "(test on testnet first)")
        if self.xrocket_api_token and not self.xrocket_webhook_secret:
            raise ValueError("XROCKET_WEBHOOK_SECRET is required when XROCKET_API_TOKEN is set")
        return self

    @property
    def xrocket_enabled(self) -> bool:
        return bool(self.xrocket_api_token)

    @property
    def xrocket_is_testnet(self) -> bool:
        return self.xrocket_api_base_url != XROCKET_MAINNET_URL


def _env_bool(name: str, default: bool) -> bool:
    raw = os.getenv(name)
    if raw is None or raw == "":
        return default
    return raw.strip().lower() in {"1", "true", "yes", "on"}


@lru_cache
def get_settings() -> Settings:
    data: dict = {
        "bot_token": os.getenv("BOT_TOKEN", ""),
        "admin_ids": os.getenv("ADMIN_IDS", ""),
        "encryption_key": os.getenv("ENCRYPTION_KEY", ""),
        "manual_payment_enabled": _env_bool("MANUAL_PAYMENT_ENABLED", True),
        "xrocket_allow_mainnet": _env_bool("XROCKET_ALLOW_MAINNET", False),
    }
    for key in (
        "support_username", "shop_name", "database_url", "star_price",
        "stars_min", "stars_max", "reservation_minutes", "manual_payment_details",
        "manual_confirmation_remind_hours", "manual_confirmation_timeout_hours", "manual_confirmation_grace_hours",
        "fragment_stars_url", "xrocket_api_token", "xrocket_webhook_secret", "xrocket_api_base_url",
        "xrocket_asset", "xrocket_amount_decimals", "xrocket_webhook_url", "webhook_listen_host",
        "webhook_listen_port", "webhook_path",
    ):
        val = os.getenv(key.upper())
        if val not in (None, ""):
            data[key] = val
    return Settings(**data)
