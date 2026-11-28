from __future__ import annotations

import re
from datetime import datetime, timedelta
from decimal import Decimal, InvalidOperation

USERNAME_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_]{3,31}$")
PROMO_RE = re.compile(r"^[A-Za-z0-9_-]{3,32}$")


def parse_username(raw: str) -> str | None:
    raw = (raw or "").strip()
    for prefix in ("https://t.me/", "http://t.me/", "t.me/", "@"):
        if raw.lower().startswith(prefix):
            raw = raw[len(prefix):]
    raw = raw.strip("/ ")
    if not USERNAME_RE.fullmatch(raw) or "__" in raw or raw.endswith("_"):
        return None
    return raw


def parse_positive_int(raw: str, lo: int, hi: int) -> int | None:
    raw = (raw or "").strip().replace(" ", "").replace("_", "")
    if not raw.isdigit():
        return None
    val = int(raw)
    return val if lo <= val <= hi else None


def parse_price(raw: str) -> Decimal | None:
    try:
        val = Decimal((raw or "").strip().replace(",", ".").replace(" ", ""))
    except InvalidOperation:
        return None
    if not val.is_finite() or val <= 0 or val > Decimal("10000000"):
        return None
    return val.quantize(Decimal("0.01"))


def parse_promo_code(raw: str) -> str | None:
    raw = (raw or "").strip()
    return raw.upper() if PROMO_RE.fullmatch(raw) else None


def parse_days(raw: str) -> timedelta | None:
    n = parse_positive_int(raw, 0, 3650)
    if n is None:
        return None
    return timedelta(days=n)


def clean_text(raw: str, max_len: int) -> str | None:
    raw = (raw or "").strip()
    if not raw or len(raw) > max_len:
        return None
    return raw


def expiry_from_days(days: timedelta, now: datetime) -> datetime | None:
    return None if days.days == 0 else now + days
