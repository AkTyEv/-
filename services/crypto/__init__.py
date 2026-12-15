"""Manual crypto purchase requests (USDT / GRAM).

Everything is processed by an admin by hand: the bot never sends crypto, never connects wallets and never
asks for seed phrases, private keys or passwords. A receiving address is just data for the admin; it is
not a confirmation of any payment.
"""
from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal, InvalidOperation

from sqlalchemy import func, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from database.models import CryptoRequest, CryptoRequestStatus, User, utcnow
from database.repositories import LogRepository
from services.bans import BanService
from utils.crypto_address import is_valid_address

PLATFORMS = {"xrocket": "xRocket", "cryptobot": "CryptoBot", "tonkeeper": "Tonkeeper"}
NETWORK_LABELS = {"TON": "TON", "TRC20": "TRON (TRC20)"}
# currency -> network -> platforms that can receive it there.
# Tonkeeper is a TON wallet: no TRON. GRAM is a TON token; CryptoBot is not offered for GRAM until its
# support is confirmed (edit this table to enable it).
COMPATIBILITY: dict[str, dict[str, tuple[str, ...]]] = {
    "USDT": {"TON": ("xrocket", "cryptobot", "tonkeeper"), "TRC20": ("xrocket", "cryptobot")},
    "GRAM": {"TON": ("xrocket", "tonkeeper")},
}
DECIMALS = {"USDT": 6, "GRAM": 9}
MAX_AMOUNT = Decimal("1000000")
MAX_COMMENT = 500
MAX_ACTIVE_PER_USER = 3
STATUS_LABELS = {CryptoRequestStatus.PENDING: "🕓 Ожидает обработки", CryptoRequestStatus.ACCEPTED: "✅ Принята",
                 CryptoRequestStatus.REJECTED: "❌ Отклонена", CryptoRequestStatus.COMPLETED: "🏁 Выполнена"}
# allowed admin transitions
TRANSITIONS = {
    CryptoRequestStatus.ACCEPTED: (CryptoRequestStatus.PENDING,),
    CryptoRequestStatus.REJECTED: (CryptoRequestStatus.PENDING, CryptoRequestStatus.ACCEPTED),
    CryptoRequestStatus.COMPLETED: (CryptoRequestStatus.ACCEPTED,),
}
ACTIVE = (CryptoRequestStatus.PENDING, CryptoRequestStatus.ACCEPTED)


class CryptoError(Exception):
    """User-facing error."""


@dataclass
class Draft:
    currency: str
    network: str
    platform: str
    address: str
    amount: Decimal
    comment: str

    def validate(self) -> None:
        if self.currency not in COMPATIBILITY:
            raise CryptoError("Выберите USDT или GRAM.")
        if self.network not in COMPATIBILITY[self.currency]:
            raise CryptoError(f"Сеть {self.network} не поддерживается для {self.currency}.")
        if self.platform not in COMPATIBILITY[self.currency][self.network]:
            raise CryptoError(f"{PLATFORMS.get(self.platform, self.platform)} не поддерживает "
                              f"{self.currency} в сети {NETWORK_LABELS[self.network]}.")
        if not is_valid_address(self.network, self.address):
            raise CryptoError(f"Некорректный адрес для сети {NETWORK_LABELS[self.network]}.")
        parse_amount(self.currency, str(self.amount))
        if not self.comment.strip() or len(self.comment) > MAX_COMMENT:
            raise CryptoError(f"Комментарий должен быть от 1 до {MAX_COMMENT} символов.")


def parse_amount(currency: str, raw: str) -> Decimal:
    try:
        value = Decimal((raw or "").strip().replace(",", ".").replace(" ", ""))
    except InvalidOperation:
        raise CryptoError("Введите число, например 25 или 10.5") from None
    if not value.is_finite() or value <= 0:
        raise CryptoError("Количество должно быть больше нуля.")
    if value > MAX_AMOUNT:
        raise CryptoError(f"Слишком большое количество (максимум {MAX_AMOUNT:,}).".replace(",", " "))
    if -value.as_tuple().exponent > DECIMALS[currency]:
        raise CryptoError(f"Для {currency} — не больше {DECIMALS[currency]} знаков после запятой.")
    return value


def fmt_amount(value: Decimal) -> str:
    return format(value.normalize(), "f")


async def create(session: AsyncSession, user: User, draft: Draft, idem_key: str) -> tuple[CryptoRequest, bool]:
    """Create a request. Returns (request, created). A repeated confirm with the same key returns the same row."""
    existing = await session.scalar(select(CryptoRequest).where(CryptoRequest.idempotency_key == idem_key))
    if existing is not None:
        return existing, False
    if await BanService(session).active_ban(user.telegram_id) is not None:
        raise CryptoError("Доступ к покупкам ограничен.")
    draft.validate()
    active = await session.scalar(select(func.count(CryptoRequest.id)).where(
        CryptoRequest.user_id == user.id, CryptoRequest.status.in_(ACTIVE))) or 0
    if active >= MAX_ACTIVE_PER_USER:
        raise CryptoError("У вас уже есть несколько заявок в работе. Дождитесь их обработки.")
    req = CryptoRequest(user_id=user.id, telegram_id=user.telegram_id, username=user.username,
                        currency=draft.currency, network=draft.network, platform=draft.platform,
                        amount=draft.amount, address=draft.address.strip(), comment=draft.comment.strip(),
                        idempotency_key=idem_key)
    try:
        async with session.begin_nested():
            session.add(req)
            await session.flush()
    except IntegrityError:
        existing = await session.scalar(select(CryptoRequest).where(CryptoRequest.idempotency_key == idem_key))
        if existing is None:
            raise
        return existing, False
    await LogRepository(session).add("crypto_request_created", user.telegram_id,
                                     f"request={req.id} {fmt_amount(req.amount)} {req.currency} {req.network} "
                                     f"via {req.platform}")
    return req, True


async def set_status(session: AsyncSession, request_id: int, to: CryptoRequestStatus, admin_id: int,
                     note: str = "") -> CryptoRequest | None:
    """Admin changes the status (compare-and-set). None if the request is not in an allowed source status."""
    req = await session.get(CryptoRequest, request_id)
    if req is None:
        return None
    if to == CryptoRequestStatus.ACCEPTED and not is_valid_address(req.network, req.address):
        raise CryptoError("Адрес получения пустой или некорректный — заявку нельзя принять.")
    res = await session.execute(
        update(CryptoRequest).where(CryptoRequest.id == request_id, CryptoRequest.status.in_(TRANSITIONS[to]))
        .values(status=to, admin_id=admin_id, status_note=note[:300], updated_at=utcnow())
        .execution_options(synchronize_session=False))
    if res.rowcount != 1:
        return None
    await LogRepository(session).add(f"crypto_request_{to.value}", admin_id, f"request={request_id} {note}"[:300])
    await session.refresh(req)
    return req


async def list_by_status(session: AsyncSession, statuses, offset: int = 0, limit: int = 10):
    where = CryptoRequest.status.in_(list(statuses))
    total = await session.scalar(select(func.count(CryptoRequest.id)).where(where)) or 0
    rows = await session.scalars(select(CryptoRequest).where(where)
                                 .order_by(CryptoRequest.id.desc()).offset(offset).limit(limit))
    return list(rows), total
