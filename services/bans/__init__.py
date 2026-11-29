"""User bans: the single source of truth for "is this Telegram ID blocked?".

`users.is_banned` is kept in sync as a denormalized flag (broadcasts, lists),
but every access decision goes through BanService.active_ban().
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import timedelta

from sqlalchemy import func, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from database.models import Ban, BanStatus, User, utcnow
from database.repositories import LogRepository

DURATIONS: dict[str, tuple[str, timedelta | None]] = {
    "1h": ("1 час", timedelta(hours=1)),
    "24h": ("24 часа", timedelta(hours=24)),
    "7d": ("7 дней", timedelta(days=7)),
    "30d": ("30 дней", timedelta(days=30)),
    "forever": ("Навсегда", None),
}
MAX_REASON = 500


class BanError(Exception):
    """User-facing error."""


@dataclass
class BanResult:
    ban: Ban
    updated: bool  # True if an existing active ban was updated instead of a new one created


def ban_until_text(ban: Ban) -> str:
    return "навсегда" if ban.expires_at is None else f"до {ban.expires_at:%d.%m.%Y %H:%M} UTC"


class BanService:
    def __init__(self, session: AsyncSession):
        self.s = session
        self.logs = LogRepository(session)

    async def _sync_flag(self, telegram_id: int, banned: bool) -> None:
        await self.s.execute(update(User).where(User.telegram_id == telegram_id).values(is_banned=banned)
                             .execution_options(synchronize_session=False))

    async def _expire(self, ban: Ban) -> bool:
        res = await self.s.execute(
            update(Ban).where(Ban.id == ban.id, Ban.status == BanStatus.ACTIVE)
            .values(status=BanStatus.EXPIRED, ended_at=utcnow(), updated_at=utcnow())
            .execution_options(synchronize_session=False))
        if res.rowcount != 1:
            return False
        await self._sync_flag(ban.telegram_id, False)
        await self.logs.add("ban_expired", None, f"tg={ban.telegram_id} ban={ban.id}")
        await self.s.refresh(ban)
        return True

    async def active_ban(self, telegram_id: int) -> Ban | None:
        """Current ban or None. A temporary ban past its end is closed on the spot."""
        ban = await self.s.scalar(select(Ban).where(Ban.telegram_id == telegram_id, Ban.status == BanStatus.ACTIVE))
        if ban is None:
            return None
        if ban.expires_at is not None and ban.expires_at <= utcnow():
            await self._expire(ban)
            return None
        return ban

    async def ban(self, telegram_id: int, reason: str, duration: str, admin_id: int,
                  admin_ids: list[int]) -> BanResult:
        if telegram_id in admin_ids:
            raise BanError("Нельзя заблокировать администратора.")
        if not 0 < telegram_id < 10**15:
            raise BanError("Некорректный Telegram ID.")
        if duration not in DURATIONS:
            raise BanError("Некорректный срок блокировки.")
        reason = (reason or "").strip()
        if not reason or len(reason) > MAX_REASON:
            raise BanError(f"Причина обязательна (до {MAX_REASON} символов).")
        delta = DURATIONS[duration][1]
        expires = utcnow() + delta if delta else None
        current = await self.active_ban(telegram_id)
        if current is not None:
            old = f"{current.reason!r} {ban_until_text(current)}"
            current.reason, current.expires_at, current.admin_id = reason, expires, admin_id
            current.updated_at = utcnow()
            await self.s.flush()
            await self.logs.add("ban_updated", admin_id, f"tg={telegram_id} ban={current.id} was={old} "
                                                         f"now={reason!r} {ban_until_text(current)}")
            return BanResult(current, True)
        ban = Ban(telegram_id=telegram_id, reason=reason, expires_at=expires, admin_id=admin_id)
        try:
            async with self.s.begin_nested():
                self.s.add(ban)
                await self.s.flush()
        except IntegrityError:
            raise BanError("Блокировка уже изменяется другим администратором, повторите.") from None
        await self._sync_flag(telegram_id, True)
        await self.logs.add("ban_created", admin_id, f"tg={telegram_id} ban={ban.id} reason={reason!r} "
                                                     f"{ban_until_text(ban)}")
        return BanResult(ban, False)

    async def unban(self, telegram_id: int, admin_id: int) -> Ban | None:
        ban = await self.active_ban(telegram_id)
        if ban is None:
            return None
        res = await self.s.execute(
            update(Ban).where(Ban.id == ban.id, Ban.status == BanStatus.ACTIVE)
            .values(status=BanStatus.LIFTED, ended_at=utcnow(), ended_by=admin_id, updated_at=utcnow())
            .execution_options(synchronize_session=False))
        if res.rowcount != 1:
            return None
        await self._sync_flag(telegram_id, False)
        await self.logs.add("ban_lifted", admin_id, f"tg={telegram_id} ban={ban.id}")
        await self.s.refresh(ban)
        return ban

    async def expire_due(self) -> list[Ban]:
        due = list(await self.s.scalars(select(Ban).where(
            Ban.status == BanStatus.ACTIVE, Ban.expires_at.is_not(None), Ban.expires_at <= utcnow())))
        return [b for b in due if await self._expire(b)]

    async def list_active(self, offset: int = 0, limit: int = 8) -> tuple[list[Ban], int]:
        await self.expire_due()
        where = Ban.status == BanStatus.ACTIVE
        total = await self.s.scalar(select(func.count(Ban.id)).where(where)) or 0
        rows = await self.s.scalars(select(Ban).where(where).order_by(Ban.created_at.desc(), Ban.id.desc())
                                    .offset(offset).limit(limit))
        return list(rows), total

    async def history(self, telegram_id: int, limit: int = 10) -> list[Ban]:
        return list(await self.s.scalars(select(Ban).where(Ban.telegram_id == telegram_id)
                                         .order_by(Ban.id.desc()).limit(limit)))
