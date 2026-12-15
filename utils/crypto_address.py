"""Offline validation of receiving addresses (format + checksum). No network access, no wallets.

TON user-friendly address: 36 bytes base64/base64url = flags(1) workchain(1) hash(32) crc16-xmodem(2).
TON raw address: "<workchain>:<64 hex>" with workchain 0 or -1.
TRON (TRC20) address: Base58Check, 25 bytes = 0x41 + 20 bytes + 4-byte double-SHA256 checksum, starts with "T".
"""
from __future__ import annotations

import base64
import hashlib
import re

_B58 = "123456789ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz"
_TON_FRIENDLY = re.compile(r"^[A-Za-z0-9_\-+/]{48}$")
_TON_RAW = re.compile(r"^(0|-1):[0-9a-fA-F]{64}$")
_TON_FLAGS = {0x11, 0x51}          # bounceable / non-bounceable, mainnet only (testnet flag 0x80 is refused)


def crc16_xmodem(data: bytes) -> int:
    crc = 0
    for byte in data:
        crc ^= byte << 8
        for _ in range(8):
            crc = ((crc << 1) ^ 0x1021) if crc & 0x8000 else (crc << 1)
            crc &= 0xFFFF
    return crc


def is_valid_ton(address: str) -> bool:
    address = address.strip()
    if _TON_RAW.fullmatch(address):
        return True
    if not _TON_FRIENDLY.fullmatch(address):
        return False
    try:
        raw = base64.b64decode(address.replace("-", "+").replace("_", "/"), validate=True)
    except (ValueError, base64.binascii.Error):
        return False
    if len(raw) != 36 or raw[0] not in _TON_FLAGS or raw[1] not in (0x00, 0xFF):
        return False
    return crc16_xmodem(raw[:34]) == int.from_bytes(raw[34:], "big")


def _b58decode(s: str) -> bytes | None:
    n = 0
    for ch in s:
        i = _B58.find(ch)
        if i < 0:
            return None
        n = n * 58 + i
    body = n.to_bytes((n.bit_length() + 7) // 8, "big") if n else b""
    return b"\x00" * (len(s) - len(s.lstrip("1"))) + body


def is_valid_tron(address: str) -> bool:
    address = address.strip()
    if not (address.startswith("T") and len(address) == 34):
        return False
    raw = _b58decode(address)
    if raw is None or len(raw) != 25 or raw[0] != 0x41:
        return False
    return hashlib.sha256(hashlib.sha256(raw[:21]).digest()).digest()[:4] == raw[21:]


VALIDATORS = {"TON": is_valid_ton, "TRC20": is_valid_tron}


def is_valid_address(network: str, address: str | None) -> bool:
    check = VALIDATORS.get(network)
    return bool(address and address.strip()) and check is not None and check(address)
