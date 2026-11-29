from __future__ import annotations

import secrets
from datetime import datetime
from decimal import Decimal

from sqlalchemy import and_, func, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from database.models import Category, DeliveryMode, Product, ProductStatus, utcnow


class CategoryRepository:
    def __init__(self, session: AsyncSession):
        self.s = session

    async def list(self) -> list[Category]:
        return list(await self.s.scalars(select(Category).order_by(Category.name)))

    async def get(self, cid: int) -> Category | None:
        return await self.s.get(Category, cid)

    async def create(self, name: str, emoji: str = "📱") -> Category:
        cat = Category(name=name, emoji=emoji)
        self.s.add(cat)
        await self.s.flush()
        return cat

    async def get_by_name(self, name: str) -> Category | None:
        exact = await self.s.scalar(select(Category).where(Category.name == name))
        if exact is not None:
            return exact
        # SQLite's lower() is ASCII-only, so compare case-insensitively in Python (Cyrillic names)
        wanted = name.casefold()
        return next((c for c in await self.list() if c.name.casefold() == wanted), None)


class ProductRepository:
    def __init__(self, session: AsyncSession):
        self.s = session

    @staticmethod
    def new_sku() -> str:
        return "ACC-" + secrets.token_hex(4).upper()

    async def create(self, **fields) -> Product:
        product = Product(sku=self.new_sku(), **fields)
        self.s.add(product)
        await self.s.flush()
        return product

    async def get(self, pid: int) -> Product | None:
        return await self.s.get(Product, pid)

    async def get_for_miniapp(self, pid: int) -> Product | None:
        return await self.s.scalar(select(Product).where(Product.id == pid, self._miniapp_filter()))

    async def get_by_sku(self, sku: str) -> Product | None:
        return await self.s.scalar(select(Product).where(Product.sku == sku.upper()))

    def _available_filter(self):
        return Product.status == ProductStatus.AVAILABLE

    @staticmethod
    def _miniapp_filter():
        return and_(Product.status == ProductStatus.AVAILABLE, Product.miniapp_visible.is_(True),
                    Product.delivery_mode == DeliveryMode.MANUAL)

    async def countries(self, miniapp_only: bool = False) -> list[tuple[str, int]]:
        where = self._miniapp_filter() if miniapp_only else self._available_filter()
        q = (select(Product.country, func.count(Product.id))
             .where(where).group_by(Product.country).order_by(Product.country))
        return [(c, n) for c, n in (await self.s.execute(q)).all()]

    async def search(self, *, country: str | None = None, category_id: int | None = None,
                     text: str | None = None, max_price: Decimal | None = None,
                     offset: int = 0, limit: int = 6, miniapp_only: bool = False) -> tuple[list[Product], int]:
        cond = [self._miniapp_filter() if miniapp_only else self._available_filter()]
        if country:
            cond.append(Product.country == country)
        if category_id:
            cond.append(Product.category_id == category_id)
        if max_price is not None:
            cond.append(Product.price <= max_price)
        if text:
            like = f"%{text.lower()}%"
            cond.append(or_(func.lower(Product.title).like(like), func.lower(Product.country).like(like),
                            func.lower(Product.region).like(like), func.lower(Product.characteristics).like(like),
                            func.lower(Product.sku).like(like)))
        where = and_(*cond)
        total = await self.s.scalar(select(func.count(Product.id)).where(where)) or 0
        items = await self.s.scalars(select(Product).where(where).order_by(Product.price, Product.id)
                                     .offset(offset).limit(limit))
        return list(items), total

    async def list_admin(self, offset: int = 0, limit: int = 10) -> tuple[list[Product], int]:
        where = Product.status != ProductStatus.DELETED
        total = await self.s.scalar(select(func.count(Product.id)).where(where)) or 0
        items = await self.s.scalars(select(Product).where(where).order_by(Product.id.desc()).offset(offset).limit(limit))
        return list(items), total

    async def try_reserve(self, product_id: int, until: datetime) -> bool:
        """Atomic compare-and-set: only one buyer can move a product out of AVAILABLE."""
        res = await self.s.execute(
            update(Product)
            .where(Product.id == product_id, Product.status == ProductStatus.AVAILABLE)
            .values(status=ProductStatus.RESERVED, reserved_until=until, updated_at=utcnow())
        )
        return res.rowcount == 1

    async def release(self, product_id: int) -> None:
        await self.s.execute(
            update(Product).where(Product.id == product_id, Product.status == ProductStatus.RESERVED)
            .values(status=ProductStatus.AVAILABLE, reserved_until=None, updated_at=utcnow()))

    async def mark_sold(self, product_id: int) -> bool:
        res = await self.s.execute(
            update(Product).where(Product.id == product_id, Product.status == ProductStatus.RESERVED)
            .values(status=ProductStatus.SOLD, reserved_until=None, updated_at=utcnow()))
        return res.rowcount == 1

    async def set_price(self, product_id: int, price: Decimal) -> bool:
        res = await self.s.execute(update(Product).where(Product.id == product_id,
                                                         Product.status != ProductStatus.DELETED).values(price=price))
        return res.rowcount == 1

    async def soft_delete(self, product_id: int) -> bool:
        res = await self.s.execute(update(Product).where(Product.id == product_id,
                                                         Product.status == ProductStatus.AVAILABLE)
                                   .values(status=ProductStatus.DELETED))
        return res.rowcount == 1

    async def stock(self) -> dict[str, int]:
        rows = await self.s.execute(select(Product.status, func.count(Product.id)).group_by(Product.status))
        return {st.value: n for st, n in rows.all()}
