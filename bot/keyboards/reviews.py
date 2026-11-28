from __future__ import annotations

from aiogram.types import InlineKeyboardMarkup
from aiogram.utils.keyboard import InlineKeyboardBuilder

from database.models import Review, ReviewStatus

from .callbacks import AdminCB, AdminReviewCB, MenuCB, OrderCB, ReviewCB


def review_prompt(order_id: int) -> InlineKeyboardMarkup:
    kb = InlineKeyboardBuilder()
    kb.button(text="⭐ Оставить отзыв", callback_data=ReviewCB(action="start", order_id=order_id))
    return kb.as_markup()


def rating_kb(order_id: int) -> InlineKeyboardMarkup:
    kb = InlineKeyboardBuilder()
    for n in range(1, 6):
        kb.button(text="⭐" * n, callback_data=ReviewCB(action="rate", order_id=order_id, value=n))
    kb.button(text="✖️ Отмена", callback_data=OrderCB(action="view", order_id=order_id))
    kb.adjust(1)
    return kb.as_markup()


def text_kb(order_id: int) -> InlineKeyboardMarkup:
    kb = InlineKeyboardBuilder()
    kb.button(text="⏭ Без комментария", callback_data=ReviewCB(action="skip", order_id=order_id))
    kb.button(text="✖️ Отмена", callback_data=OrderCB(action="view", order_id=order_id))
    kb.adjust(1)
    return kb.as_markup()


def public_list(total: int, page: int, per_page: int) -> InlineKeyboardMarkup:
    kb = InlineKeyboardBuilder()
    nav = 0
    if page > 0:
        kb.button(text="‹", callback_data=ReviewCB(action="list", page=page - 1)); nav += 1
    if (page + 1) * per_page < total:
        kb.button(text="›", callback_data=ReviewCB(action="list", page=page + 1)); nav += 1
    kb.button(text="‹ Главное меню", callback_data=MenuCB(section="home"))
    kb.adjust(*([nav] if nav else []), 1)
    return kb.as_markup()


STATUS_TABS = [("🕓 На модерации", ReviewStatus.PENDING), ("✅ Опубликованные", ReviewStatus.APPROVED),
               ("🙈 Скрытые", ReviewStatus.HIDDEN)]


def admin_list(reviews: list[Review], status: ReviewStatus, total: int, page: int, per_page: int,
               counts: dict[str, int]) -> InlineKeyboardMarkup:
    kb = InlineKeyboardBuilder()
    for title, st in STATUS_TABS:
        mark = "• " if st == status else ""
        kb.button(text=f"{mark}{title} ({counts.get(st.value, 0)})",
                  callback_data=AdminReviewCB(action="list", status=st.value))
    for r in reviews:
        kb.button(text=f"#{r.id} · {'⭐' * r.rating} · {(r.text or 'без текста')[:24]}",
                  callback_data=AdminReviewCB(action="view", review_id=r.id, status=status.value, page=page))
    nav = 0
    if page > 0:
        kb.button(text="‹", callback_data=AdminReviewCB(action="list", status=status.value, page=page - 1)); nav += 1
    if (page + 1) * per_page < total:
        kb.button(text="›", callback_data=AdminReviewCB(action="list", status=status.value, page=page + 1)); nav += 1
    kb.button(text="‹ Админ-панель", callback_data=AdminCB(section="menu"))
    kb.adjust(1, 1, 1, *([1] * len(reviews)), *([nav] if nav else []), 1)
    return kb.as_markup()


def admin_actions(r: Review, back_status: str, page: int) -> InlineKeyboardMarkup:
    kb = InlineKeyboardBuilder()
    if r.status != ReviewStatus.APPROVED:
        kb.button(text="✅ Одобрить", callback_data=AdminReviewCB(action="approve", review_id=r.id,
                                                                  status=back_status, page=page))
    if r.status != ReviewStatus.HIDDEN:
        kb.button(text="🙈 Скрыть", callback_data=AdminReviewCB(action="hide", review_id=r.id,
                                                              status=back_status, page=page))
    kb.button(text="🗑 Удалить", callback_data=AdminReviewCB(action="delete", review_id=r.id,
                                                          status=back_status, page=page))
    kb.button(text="‹ К отзывам", callback_data=AdminReviewCB(action="list", status=back_status, page=page))
    kb.adjust(2, 1, 1)
    return kb.as_markup()
