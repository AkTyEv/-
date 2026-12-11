from __future__ import annotations

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from database.models import PaymentReceipt, ReceiptStatus, utcnow

OPEN = (ReceiptStatus.SUBMITTED, ReceiptStatus.RESUBMIT_REQUESTED)


class ReceiptRepository:
    def __init__(self, session: AsyncSession):
        self.s = session

    async def add(self, receipt: PaymentReceipt) -> PaymentReceipt:
        self.s.add(receipt)
        await self.s.flush()
        return receipt

    async def latest(self, order_id: int) -> PaymentReceipt | None:
        return await self.s.scalar(select(PaymentReceipt).where(PaymentReceipt.order_id == order_id)
                                   .order_by(PaymentReceipt.id.desc()).limit(1))

    async def history(self, order_id: int) -> list[PaymentReceipt]:
        return list(await self.s.scalars(select(PaymentReceipt).where(PaymentReceipt.order_id == order_id)
                                         .order_by(PaymentReceipt.id)))

    async def transition(self, receipt_id: int, frm, to: ReceiptStatus, actor: int | None, note: str = "") -> bool:
        """Compare-and-set status change; False if the receipt was not in one of `frm` (duplicate click)."""
        res = await self.s.execute(
            update(PaymentReceipt).where(PaymentReceipt.id == receipt_id, PaymentReceipt.status.in_(list(frm)))
            .values(status=to, reviewed_by=actor, reviewed_at=utcnow(), note=note[:300])
            .execution_options(synchronize_session=False))
        return res.rowcount == 1

    async def close_open(self, order_id: int, to: ReceiptStatus, actor: int | None, note: str = "") -> int:
        """Close every still-open receipt of the order (on confirm / reject / timeout). History is kept."""
        res = await self.s.execute(
            update(PaymentReceipt).where(PaymentReceipt.order_id == order_id, PaymentReceipt.status.in_(OPEN))
            .values(status=to, reviewed_by=actor, reviewed_at=utcnow(), note=note[:300])
            .execution_options(synchronize_session=False))
        return res.rowcount
