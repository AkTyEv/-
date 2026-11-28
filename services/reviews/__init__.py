"""Customer reviews: one review per completed order, published after moderation."""
from __future__ import annotations

from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from database.models import Order, OrderStatus, Review, ReviewStatus, User
from database.repositories import LogRepository, OrderRepository, ReviewRepository

MAX_REVIEW_LEN = 1000


class ReviewError(Exception):
    """Business rule violation with a user-friendly message."""


class ReviewService:
    def __init__(self, session: AsyncSession):
        self.s = session
        self.reviews = ReviewRepository(session)
        self.orders = OrderRepository(session)
        self.logs = LogRepository(session)

    async def reviewable_order(self, order_id: int, user: User) -> Order:
        order = await self.orders.get_for_user(order_id, user.id)
        if order is None:
            raise ReviewError("Заказ не найден.")
        if order.status != OrderStatus.COMPLETED:
            raise ReviewError("Отзыв можно оставить только после завершения заказа.")
        if await self.reviews.get_for_order(order.id):
            raise ReviewError("Вы уже оставили отзыв на этот заказ.")
        return order

    async def can_review(self, order: Order) -> bool:
        return order.status == OrderStatus.COMPLETED and await self.reviews.get_for_order(order.id) is None

    async def create(self, user: User, order_id: int, rating: int, text: str) -> Review:
        if not isinstance(rating, int) or not 1 <= rating <= 5:
            raise ReviewError("Оценка должна быть от 1 до 5.")
        text = (text or "").strip()
        if len(text) > MAX_REVIEW_LEN:
            raise ReviewError(f"Текст отзыва — не более {MAX_REVIEW_LEN} символов.")
        order = await self.reviewable_order(order_id, user)
        try:
            async with self.s.begin_nested():
                review = await self.reviews.add(Review(order_id=order.id, user_id=user.id, rating=rating, text=text))
        except IntegrityError as e:
            raise ReviewError("Вы уже оставили отзыв на этот заказ.") from e
        await self.logs.add("review_created", user.telegram_id, f"review={review.id} order={order.id} rating={rating}")
        return review

    async def moderate(self, review_id: int, status: ReviewStatus, actor: int) -> bool:
        ok = await self.reviews.set_status(review_id, status, actor)
        if ok:
            await self.logs.add(f"review_{status.value}", actor, f"review={review_id}")
        return ok

    async def delete(self, review_id: int, actor: int) -> bool:
        ok = await self.reviews.delete(review_id)
        if ok:
            await self.logs.add("review_deleted", actor, f"review={review_id}")
        return ok
