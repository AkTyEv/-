from __future__ import annotations

from aiogram import F, Router
from aiogram.filters import StateFilter
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, Message
from sqlalchemy.ext.asyncio import AsyncSession

from bot.keyboards.callbacks import AdminReviewCB, ReviewCB
from bot.keyboards.main import back
from bot.keyboards.reviews import public_list, rating_kb, text_kb
from bot.states import ReviewFlow
from bot.ui import render
from database.models import ReviewStatus, User
from database.repositories import ReviewRepository
from services.notifications import Notifier
from services.reviews import MAX_REVIEW_LEN, ReviewError, ReviewService
from utils.formatting import DIV, h, review_block, stars_line

from aiogram.utils.keyboard import InlineKeyboardBuilder

router = Router(name="reviews")
PER_PAGE = 5


@router.callback_query(ReviewCB.filter(F.action == "list"))
async def reviews_list(call: CallbackQuery, callback_data: ReviewCB, state: FSMContext, session: AsyncSession) -> None:
    await state.clear()
    repo = ReviewRepository(session)
    avg, count = await repo.published_stats()
    page = max(0, callback_data.page)
    items, total = await repo.list_by_status(ReviewStatus.APPROVED, page * PER_PAGE, PER_PAGE)
    head = f"⭐ <b>Отзывы покупателей</b>\n{DIV}\n"
    if count:
        pages = (total + PER_PAGE - 1) // PER_PAGE
        head += (f"Средний рейтинг: <b>{avg}</b> из 5  {stars_line(round(avg))}\n"
                 f"Всего отзывов: <b>{count}</b> · стр. {page + 1}/{pages}\n{DIV}\n\n")
        body = "\n\n".join(review_block(r) for r in items)
    else:
        body = "Пока нет опубликованных отзывов. Будьте первым — оставьте отзыв после покупки!"
    await render(call, head + body, public_list(total, page, PER_PAGE))


@router.callback_query(ReviewCB.filter(F.action == "start"))
async def review_start(call: CallbackQuery, callback_data: ReviewCB, state: FSMContext, user: User,
                       session: AsyncSession) -> None:
    try:
        order = await ReviewService(session).reviewable_order(callback_data.order_id, user)
    except ReviewError as e:
        await call.answer(str(e), show_alert=True)
        return
    await state.clear()
    await render(call, f"⭐ <b>Отзыв о заказе #{order.id}</b>\n{DIV}\nОцените покупку от 1 до 5 звёзд:",
                 rating_kb(order.id))


@router.callback_query(ReviewCB.filter(F.action == "rate"))
async def review_rate(call: CallbackQuery, callback_data: ReviewCB, state: FSMContext, user: User,
                      session: AsyncSession) -> None:
    if not 1 <= callback_data.value <= 5:
        await call.answer("Некорректная оценка", show_alert=True)
        return
    try:
        await ReviewService(session).reviewable_order(callback_data.order_id, user)
    except ReviewError as e:
        await call.answer(str(e), show_alert=True)
        return
    await state.set_state(ReviewFlow.text)
    await state.update_data(order_id=callback_data.order_id, rating=callback_data.value)
    await render(call, f"Ваша оценка: {stars_line(callback_data.value)}\n\n"
                       f"✏️ Напишите комментарий (до {MAX_REVIEW_LEN} символов) или нажмите «Без комментария»:",
                 text_kb(callback_data.order_id))


async def _save(event, state: FSMContext, user: User, session: AsyncSession, notifier: Notifier, text: str) -> None:
    data = await state.get_data()
    if "order_id" not in data:
        await render(event, "Сессия устарела. Откройте заказ и начните заново.", back("home", "‹ Главное меню"))
        return
    try:
        review = await ReviewService(session).create(user, int(data["order_id"]), int(data["rating"]), text)
    except ReviewError as e:
        if "не более" in str(e):
            await render(event, f"❌ {h(str(e))}", text_kb(int(data["order_id"])))
            return
        await state.clear()
        await render(event, f"❌ {h(str(e))}", back("home", "‹ Главное меню"))
        return
    await state.clear()
    await session.commit()
    await render(event, "🙏 <b>Спасибо за отзыв!</b>\nОн появится в разделе «⭐ Отзывы» после проверки модератором.",
                 back("home", "‹ Главное меню"))
    kb = InlineKeyboardBuilder()
    kb.button(text="✅ Одобрить", callback_data=AdminReviewCB(action="approve", review_id=review.id))
    kb.button(text="🙈 Скрыть", callback_data=AdminReviewCB(action="hide", review_id=review.id))
    kb.adjust(2)
    await notifier.admins(f"📝 <b>Новый отзыв #{review.id}</b> на модерацию\n{DIV}\n"
                          f"Заказ #{review.order_id}\n{review_block(review)}", kb.as_markup())


@router.callback_query(StateFilter(ReviewFlow.text), ReviewCB.filter(F.action == "skip"))
async def review_skip(call: CallbackQuery, state: FSMContext, user: User, session: AsyncSession,
                      notifier: Notifier) -> None:
    await _save(call, state, user, session, notifier, "")


@router.message(StateFilter(ReviewFlow.text), F.text)
async def review_text(message: Message, state: FSMContext, user: User, session: AsyncSession,
                      notifier: Notifier) -> None:
    await _save(message, state, user, session, notifier, message.text)


@router.message(StateFilter(ReviewFlow.text))
async def review_text_bad(message: Message) -> None:
    await message.answer("Отправьте комментарий текстом или нажмите «Без комментария».")


@router.callback_query(ReviewCB.filter(F.action == "skip"))
async def review_skip_stale(call: CallbackQuery) -> None:
    await call.answer("Сессия устарела. Откройте заказ и начните заново.", show_alert=True)
