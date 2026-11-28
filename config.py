"""Application configuration loaded from environment / .env file."""
from __future__ import annotations

import os
from decimal import Decimal
from functools import lru_cache

from dotenv import load_dotenv
from pydantic import BaseModel, Field, field_validator

load_dotenv()


class Settings(BaseModel):
    bot_token: str = Field(min_length=10)
    admin_ids: list[int] = Field(default_factory=list)
    support_username: str = "support"
    shop_name: str = "Telegram Market"

    database_url: str = "sqlite+aiosqlite:///data/market.db"
    encryption_key: str = Field(min_length=32)

    # The shop works only in Kazakhstani tenge; not overridable from .env
    currency: str = "KZT"
    star_price: Decimal = Decimal("1.65")
    stars_min: int = 50
    stars_max: int = 100_000
    reservation_minutes: int = 30

    manual_payment_enabled: bool = True
    manual_payment_details: str = ""
    cryptopay_token: str = ""
    cryptopay_testnet: bool = False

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

    @property
    def cryptopay_url(self) -> str:
        return "https://testnet-pay.crypt.bot/api" if self.cryptopay_testnet else "https://pay.crypt.bot/api"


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
        "cryptopay_testnet": _env_bool("CRYPTOPAY_TESTNET", False),
    }
    for key in (
        "support_username", "shop_name", "database_url", "star_price",
        "stars_min", "stars_max", "reservation_minutes", "manual_payment_details",
        "cryptopay_token", "fragment_stars_url",
    ):
        val = os.getenv(key.upper())
        if val not in (None, ""):
            data[key] = val
    return Settings(**data)
