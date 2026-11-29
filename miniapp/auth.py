"""Validation of Telegram Mini App initData.

https://core.telegram.org/bots/webapps#validating-data-received-via-the-mini-app
  data_check_string = "\\n".join(sorted(f"{k}={v}" for k, v in fields if k != "hash"))
  secret_key        = HMAC_SHA256(key="WebAppData", msg=bot_token)
  hash              = hex(HMAC_SHA256(key=secret_key, msg=data_check_string))
"""
from __future__ import annotations

import hashlib
import hmac
import json
import time
from dataclasses import dataclass
from urllib.parse import parse_qsl


class InitDataError(Exception):
    pass


@dataclass
class WebAppUser:
    id: int
    first_name: str
    username: str | None
    language_code: str | None = None


def _secret(bot_token: str) -> bytes:
    return hmac.new(b"WebAppData", bot_token.encode(), hashlib.sha256).digest()


def sign_init_data(fields: dict[str, str], bot_token: str) -> str:
    """Build a signed initData string (used by tests and local tooling)."""
    from urllib.parse import urlencode
    check = "\n".join(f"{k}={v}" for k, v in sorted(fields.items()))
    digest = hmac.new(_secret(bot_token), check.encode(), hashlib.sha256).hexdigest()
    return urlencode({**fields, "hash": digest})


def validate_init_data(init_data: str, bot_token: str, max_age: int = 86400,
                       now: float | None = None) -> WebAppUser:
    if not init_data or len(init_data) > 8192:
        raise InitDataError("missing initData")
    try:
        pairs = parse_qsl(init_data, keep_blank_values=True, strict_parsing=True)
    except ValueError:
        raise InitDataError("malformed initData") from None
    fields = dict(pairs)
    if len(fields) != len(pairs):
        raise InitDataError("duplicate keys")
    received = fields.pop("hash", "")
    if not received:
        raise InitDataError("missing hash")
    check = "\n".join(f"{k}={v}" for k, v in sorted(fields.items()))
    expected = hmac.new(_secret(bot_token), check.encode(), hashlib.sha256).hexdigest()
    if not hmac.compare_digest(expected, received.lower()):
        raise InitDataError("bad signature")
    auth_date = fields.get("auth_date", "")
    if not auth_date.isdigit():
        raise InitDataError("missing auth_date")
    now = time.time() if now is None else now
    if now - int(auth_date) > max_age or int(auth_date) - now > 300:
        raise InitDataError("initData expired")
    try:
        user = json.loads(fields.get("user", ""))
        uid = int(user["id"])
    except (ValueError, KeyError, TypeError):
        raise InitDataError("missing user") from None
    if user.get("is_bot"):
        raise InitDataError("bots are not allowed")
    return WebAppUser(id=uid, first_name=str(user.get("first_name") or "")[:128],
                      username=(str(user["username"])[:64] if user.get("username") else None),
                      language_code=user.get("language_code"))
