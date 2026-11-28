from __future__ import annotations

from datetime import datetime

from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from database.models import Promocode, PromocodeUsage


class PromocodeRepository:
    def __init__(self, session: AsyncSession):
        self.s = session

    async def get_by_code(self, code: str) -> Promocode | None:
        return await self.s.scalar(select(Promocode).where(func.upper(Promocode.code) == code.upper()))

    async def get(self, pid: int) -> Promocode | None:
        return await self.s.get(Promocode, pid)

    async def create(self, code: str, discount: int, max_uses: int, expires_at: datetime | None) -> Promocode:
        promo = Promocode(code=code.upper(), discount_percent=discount, max_uses=max_uses, expires_at=expires_at)
        self.s.add(promo)
        await self.s.flush()
        return promo

    async def list(self, limit: int = 20) -> list[Promocode]:
        return list(await self.s.scalars(select(Promocode).order_by(Promocode.id.desc()).limit(limit)))

    async def deactivate(self, pid: int) -> bool:
        res = await self.s.execute(update(Promocode).where(Promocode.id == pid).values(is_active=False))
        return res.rowcount == 1

    async def used_by(self, promo_id: int, user_id: int) -> bool:
        return bool(await self.s.scalar(select(func.count(PromocodeUsage.id)).where(
            PromocodeUsage.promocode_id == promo_id, PromocodeUsage.user_id == user_id)))

    async def consume(self, promo_id: int, user_id: int, order_id: int) -> bool:
        """Atomically increase usage counter respecting max_uses."""
        res = await self.s.execute(
            update(Promocode).where(Promocode.id == promo_id,
                                    (Promocode.max_uses == 0) | (Promocode.used_count < Promocode.max_uses))
            .values(used_count=Promocode.used_count + 1))
        if res.rowcount != 1:
            return False
        self.s.add(PromocodeUsage(promocode_id=promo_id, user_id=user_id, order_id=order_id))
        await self.s.flush()
        return True
