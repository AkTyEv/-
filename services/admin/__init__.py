from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal

from sqlalchemy.ext.asyncio import AsyncSession

from database.models import DeliveryMode, Product
from database.repositories import CategoryRepository, LogRepository, ProductRepository, StatsRepository, UserRepository
from utils.security import SecretBox


@dataclass
class Stats:
    users: int
    revenue_total: Decimal
    revenue_30d: Decimal
    revenue_today: Decimal
    orders: dict[str, int]
    sold: dict[str, int]
    stars_sold: int
    stock: dict[str, int]


class AdminService:
    def __init__(self, session: AsyncSession, box: SecretBox):
        self.s = session
        self.box = box
        self.products = ProductRepository(session)
        self.categories = CategoryRepository(session)
        self.logs = LogRepository(session)

    async def add_product(self, actor: int, *, title: str, country: str, region: str, characteristics: str,
                          description: str, price: Decimal, category_name: str | None,
                          miniapp_visible: bool = False) -> Product:
        """New products never store credentials: delivery is always manual."""
        category_id = None
        if category_name:
            cat = await self.categories.get_by_name(category_name) or await self.categories.create(category_name)
            category_id = cat.id
        product = await self.products.create(
            title=title, country=country, region=region, characteristics=characteristics,
            description=description, price=price, secret_data=None, delivery_mode=DeliveryMode.MANUAL,
            miniapp_visible=miniapp_visible, category_id=category_id)
        await self.s.refresh(product, ["category"])
        await self.logs.add("product_added", actor, f"{product.sku} {title} {price}")
        return product

    async def stats(self) -> Stats:
        st = StatsRepository(self.s)
        return Stats(
            users=await UserRepository(self.s).count(),
            revenue_total=await st.revenue(), revenue_30d=await st.revenue(30), revenue_today=await st.revenue(1),
            orders=await st.orders_by_status(), sold=await st.sold_by_type(), stars_sold=await st.stars_sold(),
            stock=await self.products.stock(),
        )
