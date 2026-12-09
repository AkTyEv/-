from __future__ import annotations

from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from database.models import ACTIVE_ORDER_STATUSES, Order, OrderStatus, Payment, PaymentStatus, utcnow


class OrderRepository:
    def __init__(self, session: AsyncSession):
        self.s = session

    async def get(self, order_id: int) -> Order | None:
        return await self.s.get(Order, order_id)

    async def get_for_user(self, order_id: int, user_id: int) -> Order | None:
        return await self.s.scalar(select(Order).where(Order.id == order_id, Order.user_id == user_id))

    async def by_idempotency(self, key: str) -> Order | None:
        return await self.s.scalar(select(Order).where(Order.idempotency_key == key))

    async def list_for_user(self, user_id: int, offset: int = 0, limit: int = 8) -> tuple[list[Order], int]:
        total = await self.s.scalar(select(func.count(Order.id)).where(Order.user_id == user_id)) or 0
        rows = await self.s.scalars(select(Order).where(Order.user_id == user_id)
                                    .order_by(Order.id.desc()).offset(offset).limit(limit))
        return list(rows), total

    async def list_by_status(self, statuses, offset: int = 0, limit: int = 10) -> tuple[list[Order], int]:
        total = await self.s.scalar(select(func.count(Order.id)).where(Order.status.in_(statuses))) or 0
        rows = await self.s.scalars(select(Order).where(Order.status.in_(statuses))
                                    .order_by(Order.id.desc()).offset(offset).limit(limit))
        return list(rows), total

    async def list_by_type(self, order_type, statuses, offset: int = 0, limit: int = 10) -> tuple[list[Order], int]:
        where = (Order.type == order_type, Order.status.in_(statuses))
        total = await self.s.scalar(select(func.count(Order.id)).where(*where)) or 0
        rows = await self.s.scalars(select(Order).where(*where).order_by(Order.id.desc()).offset(offset).limit(limit))
        return list(rows), total

    async def count_active_for_user(self, user_id: int) -> int:
        return await self.s.scalar(select(func.count(Order.id)).where(
            Order.user_id == user_id, Order.status.in_(ACTIVE_ORDER_STATUSES))) or 0

    async def transition(self, order_id: int, from_statuses, to: OrderStatus) -> bool:
        """Atomic status change; returns False if order was not in an expected state (idempotency)."""
        values = {"status": to, "updated_at": utcnow()}
        if to == OrderStatus.COMPLETED:
            values["completed_at"] = utcnow()
        res = await self.s.execute(update(Order).where(Order.id == order_id, Order.status.in_(list(from_statuses)))
                                   .values(**values).execution_options(synchronize_session=False))
        return res.rowcount == 1

    async def expired_candidates(self) -> list[Order]:
        rows = await self.s.scalars(select(Order).where(
            Order.status == OrderStatus.PENDING_PAYMENT, Order.expires_at.is_not(None), Order.expires_at < utcnow()))
        return list(rows)

    async def awaiting_confirmation_before(self, moment) -> list[Order]:
        """Orders whose buyer reported a bank transfer before `moment` (status unchanged since then)."""
        rows = await self.s.scalars(select(Order).where(
            Order.status == OrderStatus.AWAITING_CONFIRMATION, Order.updated_at < moment).order_by(Order.id))
        return list(rows)

    async def pending_payments(self, provider: str) -> list[Payment]:
        rows = await self.s.scalars(select(Payment).join(Order).where(
            Payment.provider == provider, Payment.status == PaymentStatus.PENDING,
            Order.status.in_(ACTIVE_ORDER_STATUSES)))
        return list(rows)

    async def add_payment(self, payment: Payment) -> Payment:
        self.s.add(payment)
        await self.s.flush()
        return payment

    async def latest_payment(self, order_id: int) -> Payment | None:
        return await self.s.scalar(select(Payment).where(Payment.order_id == order_id).order_by(Payment.id.desc()))

    async def set_payment_status(self, payment_id: int, frm: PaymentStatus, to: PaymentStatus,
                                 confirmed_by: int | None = None) -> bool:
        res = await self.s.execute(update(Payment).where(Payment.id == payment_id, Payment.status == frm)
                                   .values(status=to, confirmed_by=confirmed_by, confirmed_at=utcnow())
                                   .execution_options(synchronize_session=False))
        return res.rowcount == 1
