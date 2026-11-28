from __future__ import annotations

from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from database.models import Admin, User, utcnow


class UserRepository:
    def __init__(self, session: AsyncSession):
        self.s = session

    async def get_by_tg(self, telegram_id: int) -> User | None:
        return await self.s.scalar(select(User).where(User.telegram_id == telegram_id))

    async def get(self, user_id: int) -> User | None:
        return await self.s.get(User, user_id)

    async def upsert(self, telegram_id: int, username: str | None, first_name: str | None) -> tuple[User, bool]:
        user = await self.get_by_tg(telegram_id)
        if user is None:
            user = User(telegram_id=telegram_id, username=username, first_name=first_name)
            self.s.add(user)
            await self.s.flush()
            return user, True
        user.username = username
        user.first_name = first_name
        user.last_seen_at = utcnow()
        return user, False

    async def set_banned(self, telegram_id: int, banned: bool) -> bool:
        res = await self.s.execute(update(User).where(User.telegram_id == telegram_id).values(is_banned=banned))
        return res.rowcount > 0

    async def count(self) -> int:
        return await self.s.scalar(select(func.count(User.id))) or 0

    async def all_active_ids(self) -> list[int]:
        rows = await self.s.scalars(select(User.telegram_id).where(User.is_banned.is_(False)))
        return list(rows)

    async def recent(self, limit: int = 10) -> list[User]:
        return list(await self.s.scalars(select(User).order_by(User.id.desc()).limit(limit)))

    async def sync_admins(self, ids: list[int]) -> None:
        existing = set(await self.s.scalars(select(Admin.telegram_id)))
        for tg in ids:
            if tg not in existing:
                self.s.add(Admin(telegram_id=tg))

    async def admin_ids(self) -> list[int]:
        return list(await self.s.scalars(select(Admin.telegram_id)))
