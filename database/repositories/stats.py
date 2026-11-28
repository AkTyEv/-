from __future__ import annotations

from datetime import timedelta
from decimal import Decimal

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from database.models import Order, OrderStatus, OrderType, Transaction, TransactionType, utcnow


class StatsRepository:
    def __init__(self, session: AsyncSession):
        self.s = session

    async def revenue(self, days: int | None = None) -> Decimal:
        q = select(func.coalesce(func.sum(Transaction.amount), 0)).where(Transaction.type == TransactionType.PAYMENT)
        if days:
            q = q.where(Transaction.created_at >= utcnow() - timedelta(days=days))
        return Decimal(str(await self.s.scalar(q) or 0))

    async def orders_by_status(self) -> dict[str, int]:
        rows = await self.s.execute(select(Order.status, func.count(Order.id)).group_by(Order.status))
        return {st.value: n for st, n in rows.all()}

    async def sold_by_type(self) -> dict[str, int]:
        rows = await self.s.execute(select(Order.type, func.count(Order.id))
                                    .where(Order.status.in_([OrderStatus.PAID, OrderStatus.COMPLETED]))
                                    .group_by(Order.type))
        return {t.value: n for t, n in rows.all()}

    async def stars_sold(self) -> int:
        return await self.s.scalar(select(func.coalesce(func.sum(Order.stars_amount), 0)).where(
            Order.type == OrderType.STARS, Order.status == OrderStatus.COMPLETED)) or 0
