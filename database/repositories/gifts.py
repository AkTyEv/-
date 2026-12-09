from __future__ import annotations

from decimal import Decimal

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from database.models import Gift


class GiftRepository:
    def __init__(self, session: AsyncSession):
        self.s = session

    async def get(self, gift_id: int) -> Gift | None:
        return await self.s.get(Gift, gift_id)

    async def list(self, only_active: bool = False) -> list[Gift]:
        q = select(Gift).order_by(Gift.sort_order, Gift.id)
        if only_active:
            q = q.where(Gift.is_active.is_(True))
        return list(await self.s.scalars(q))

    async def create(self, emoji: str, title: str, stars: int, price: Decimal) -> Gift:
        next_sort = (await self.s.scalar(select(func.max(Gift.sort_order))) or 0) + 1
        gift = Gift(emoji=emoji, title=title, stars=stars, price=price, is_active=True, sort_order=next_sort)
        self.s.add(gift)
        await self.s.flush()
        return gift
