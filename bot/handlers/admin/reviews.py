from __future__ import annotations

from aiogram import F, Router
from aiogram.types import CallbackQuery
from sqlalchemy.ext.asyncio import AsyncSession

from bot.keyboards.admin import admin_back
from bot.keyboards.callbacks import AdminCB, AdminReviewCB
from bot.keyboards.reviews import admin_actions, admin_list
from bot.ui import render
from database.models import ReviewStatus
from database.repositories import ReviewRepository
from services.reviews import ReviewService
from utils.formatting import DIV, h, review_block

router = Router(name="admin_reviews")
PER_PAGE = 8
LABELS = {ReviewStatus.PENDING: "🕓 на модерации", ReviewStatus.APPROVED: "✅ опубликован",
          ReviewStatus.HIDDEN: "🙈 скрыт"}


def _status(raw: str) -> ReviewStatus:
    try:
        return ReviewStatus(raw)
    except ValueError:
        return ReviewStatus.PENDING


async def _render_list(call: CallbackQuery, session: AsyncSession, status: ReviewStatus, page: int) -> None:
    repo = ReviewRepository(session)
    items, total = await repo.list_by_status(status, page * PER_PAGE, PER_PAGE)
    avg, count = await repo.published_stats()
    text = (f"⭐ <b>Отзывы</b> · {LABELS[status]}\n{DIV}\n"
            f"Опубликовано: {count} · средний рейтинг: {avg if count else '—'}\nВ этом разделе: {total}")
    await render(call, text, admin_list(items, status, total, page, PER_PAGE, await repo.counts()))


@router.callback_query(AdminCB.filter(F.section == "reviews"))
async def reviews_home(call: CallbackQuery, session: AsyncSession) -> None:
    await _render_list(call, session, ReviewStatus.PENDING, 0)


@router.callback_query(AdminReviewCB.filter(F.action == "list"))
async def reviews_list(call: CallbackQuery, callback_data: AdminReviewCB, session: AsyncSession) -> None:
    await _render_list(call, session, _status(callback_data.status), max(0, callback_data.page))


async def _render_view(call: CallbackQuery, session: AsyncSession, callback_data: AdminReviewCB,
                       note: str = "") -> None:
    session.expire_all()
    r = await ReviewRepository(session).get(callback_data.review_id)
    if r is None:
        await render(call, "Отзыв не найден.", admin_back())
        return
    buyer = r.user
    text = (f"📝 <b>Отзыв #{r.id}</b> · {LABELS[r.status]}\n{DIV}\n{review_block(r)}\n{DIV}\n"
            f"Заказ #{r.order_id} · покупатель <code>{buyer.telegram_id}</code>"
            f"{(' @' + h(buyer.username)) if buyer.username else ''}{note}")
    await render(call, text, admin_actions(r, callback_data.status, callback_data.page))


@router.callback_query(AdminReviewCB.filter(F.action == "view"))
async def review_view(call: CallbackQuery, callback_data: AdminReviewCB, session: AsyncSession) -> None:
    await _render_view(call, session, callback_data)


@router.callback_query(AdminReviewCB.filter(F.action.in_({"approve", "hide"})))
async def review_moderate(call: CallbackQuery, callback_data: AdminReviewCB, session: AsyncSession) -> None:
    status = ReviewStatus.APPROVED if callback_data.action == "approve" else ReviewStatus.HIDDEN
    if not await ReviewService(session).moderate(callback_data.review_id, status, call.from_user.id):
        await call.answer("Отзыв не найден или уже в этом статусе", show_alert=True)
        return
    await session.flush()
    await _render_view(call, session, callback_data,
                       "\n\n✅ Опубликован." if status == ReviewStatus.APPROVED else "\n\n🙈 Скрыт.")


@router.callback_query(AdminReviewCB.filter(F.action == "delete"))
async def review_delete(call: CallbackQuery, callback_data: AdminReviewCB, session: AsyncSession) -> None:
    if not await ReviewService(session).delete(callback_data.review_id, call.from_user.id):
        await call.answer("Отзыв не найден", show_alert=True)
        return
    await session.flush()
    await _render_list(call, session, _status(callback_data.status), 0)
