"""Fragment (fragment.com) helpers.

Fragment has no public API for third-party purchases: Stars are bought for a
recipient in the official Fragment web interface with a connected TON wallet.
The bot therefore builds a direct deep link and the operator completes the
purchase on Fragment, then marks the order as delivered.
"""
from __future__ import annotations

from urllib.parse import urlencode


def stars_purchase_url(base_url: str, recipient: str, quantity: int) -> str:
    return f"{base_url}?{urlencode({'recipient': recipient, 'quantity': quantity})}"
