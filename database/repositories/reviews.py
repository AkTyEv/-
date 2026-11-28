from __future__ import annotations

from decimal import ROUND_HALF_UP, Decimal

from sqlalchemy import delete, func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from database.models import Review, ReviewStatus, utcnow


class ReviewRepository:
    def __init__(self, session: AsyncSession):
        self.s = session

    async def get(self, review_id: int) -> Review | None:
        return await self.s.get(Review, review_id)

    async def get_for_order(self, order_id: int) -> Review | None:
        return await self.s.scalar(select(Review).where(Review.order_id == order_id))

    async def add(self, review: Review) -> Review:
        self.s.add(review)
        await self.s.flush()
        await self.s.refresh(review)
        return review

    async def list_by_status(self, status: ReviewStatus, offset: int = 0, limit: int = 5) -> tuple[list[Review], int]:
        where = Review.status == status
        total = await self.s.scalar(select(func.count(Review.id)).where(where)) or 0
        rows = await self.s.scalars(select(Review).where(where).order_by(Review.created_at.desc(), Review.id.desc())
                                    .offset(offset).limit(limit))
        return list(rows), total

    async def published_stats(self) -> tuple[Decimal, int]:
        avg, count = (await self.s.execute(select(func.avg(Review.rating), func.count(Review.id))
                                           .where(Review.status == ReviewStatus.APPROVED))).one()
        if not count:
            return Decimal("0"), 0
        return Decimal(str(avg)).quantize(Decimal("0.1"), ROUND_HALF_UP), count

    async def counts(self) -> dict[str, int]:
        rows = await self.s.execute(select(Review.status, func.count(Review.id)).group_by(Review.status))
        return {st.value: n for st, n in rows.all()}

    async def set_status(self, review_id: int, status: ReviewStatus, actor: int) -> bool:
        res = await self.s.execute(update(Review).where(Review.id == review_id, Review.status != status)
                                   .values(status=status, moderated_by=actor, moderated_at=utcnow())
                                   .execution_options(synchronize_session=False))
        return res.rowcount == 1

    async def delete(self, review_id: int) -> bool:
        res = await self.s.execute(delete(Review).where(Review.id == review_id)
                                   .execution_options(synchronize_session=False))
        return res.rowcount == 1
