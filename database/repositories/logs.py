from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from database.models import Log


class LogRepository:
    def __init__(self, session: AsyncSession):
        self.s = session

    async def add(self, action: str, actor: int | None = None, details: str = "") -> None:
        self.s.add(Log(action=action, actor_telegram_id=actor, details=details[:2000]))

    async def recent(self, limit: int = 20) -> list[Log]:
        return list(await self.s.scalars(select(Log).order_by(Log.id.desc()).limit(limit)))
