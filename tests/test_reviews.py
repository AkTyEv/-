from __future__ import annotations

from decimal import Decimal

import pytest
from sqlalchemy import select

from database.models import Order, Review, ReviewStatus
from database.repositories import ReviewRepository, UserRepository
from services.orders.service import OrderService
from services.reviews import ReviewError, ReviewService

from .conftest import ADMIN_ID, OTHER_ID, USER_ID

A = dict(uid=ADMIN_ID, username="admin")


async def completed_order(session, settings, tg=USER_ID, key="k"):
    user, _ = await UserRepository(session).upsert(tg, f"user{tg}", f"Имя{tg}")
    svc = OrderService(session, settings)
    order = await svc.create_stars_order(user, 100, "durov", f"{key}{tg}")
    await svc.confirm_payment(order.id, None, ADMIN_ID)
    await svc.complete_stars(order.id, ADMIN_ID)
    return user, order


# ---------- service ----------
async def test_create_review_is_pending(session, settings):
    user, order = await completed_order(session, settings)
    review = await ReviewService(session).create(user, order.id, 5, "  Отлично!  ")
    assert review.status == ReviewStatus.PENDING and review.text == "Отлично!" and review.rating == 5
    assert await ReviewRepository(session).published_stats() == (Decimal("0"), 0)


async def test_one_review_per_order(session, settings):
    user, order = await completed_order(session, settings)
    svc = ReviewService(session)
    await svc.create(user, order.id, 4, "")
    with pytest.raises(ReviewError, match="уже оставили"):
        await svc.create(user, order.id, 5, "ещё раз")
    assert not await svc.can_review(order)


async def test_review_requires_completed_own_order(session, settings):
    user, _ = await UserRepository(session).upsert(USER_ID, "u", "U")
    order = await OrderService(session, settings).create_stars_order(user, 100, "durov", "pending")
    svc = ReviewService(session)
    with pytest.raises(ReviewError, match="после завершения"):
        await svc.create(user, order.id, 5, "")
    _, done = await completed_order(session, settings, tg=OTHER_ID)
    with pytest.raises(ReviewError, match="не найден"):
        await svc.create(user, done.id, 5, "чужой заказ")


@pytest.mark.parametrize("rating", [0, 6, -1])
async def test_rating_range(session, settings, rating):
    user, order = await completed_order(session, settings)
    with pytest.raises(ReviewError):
        await ReviewService(session).create(user, order.id, rating, "")


async def test_text_length_limit(session, settings):
    user, order = await completed_order(session, settings)
    with pytest.raises(ReviewError, match="не более"):
        await ReviewService(session).create(user, order.id, 5, "x" * 1001)


async def test_moderation_and_stats(session, settings):
    svc = ReviewService(session)
    ids = []
    for tg, rating in [(1, 5), (2, 4), (3, 1)]:
        user, order = await completed_order(session, settings, tg=tg)
        ids.append((await svc.create(user, order.id, rating, f"r{rating}")).id)
    repo = ReviewRepository(session)
    assert await svc.moderate(ids[0], ReviewStatus.APPROVED, ADMIN_ID)
    assert not await svc.moderate(ids[0], ReviewStatus.APPROVED, ADMIN_ID)  # already approved
    assert await svc.moderate(ids[1], ReviewStatus.APPROVED, ADMIN_ID)
    assert await svc.moderate(ids[2], ReviewStatus.HIDDEN, ADMIN_ID)
    assert await repo.published_stats() == (Decimal("4.5"), 2)
    published, total = await repo.list_by_status(ReviewStatus.APPROVED)
    assert total == 2 and {r.id for r in published} == set(ids[:2])
    assert await svc.moderate(ids[0], ReviewStatus.HIDDEN, ADMIN_ID)
    assert await repo.published_stats() == (Decimal("4.0"), 1)
    assert await svc.delete(ids[1], ADMIN_ID) and not await svc.delete(ids[1], ADMIN_ID)
    assert await repo.published_stats() == (Decimal("0"), 0)


async def test_db_unique_constraint(session, settings):
    from sqlalchemy.exc import IntegrityError
    user, order = await completed_order(session, settings)
    session.add_all([Review(order_id=order.id, user_id=user.id, rating=5),
                     Review(order_id=order.id, user_id=user.id, rating=4)])
    with pytest.raises(IntegrityError):
        await session.flush()


# ---------- bot flow ----------
async def _bot_completed_order(harness, sessionmaker) -> int:
    await harness.message("/start")
    await harness.click("st:pack:100")
    await harness.message("durov")
    await harness.click(harness.button("✅ Подтвердить"))
    async with sessionmaker() as s:
        oid = (await s.scalar(select(Order))).id
    await harness.click(f"o:pay:{oid}:manual:0")
    await harness.click(harness.button("✅ Я оплатил"))
    await harness.click(f"ao:confirm:{oid}", **A)
    await harness.click(f"ao:deliver:{oid}", **A)
    return oid


async def test_menu_has_reviews_button_and_empty_list(harness):
    await harness.message("/start")
    assert "⭐ Отзывы" in harness.buttons()
    await harness.click(harness.buttons()["⭐ Отзывы"])
    assert "Пока нет опубликованных отзывов" in harness.mock.last_text()


async def test_full_review_flow_with_moderation(harness, sessionmaker):
    oid = await _bot_completed_order(harness, sessionmaker)
    # prompt after completion
    assert any(r.reply_markup and "Оставить отзыв" in str(r.reply_markup)
               for r in harness.mock.requests if getattr(r, "chat_id", None) == USER_ID)
    # order card also offers a review
    await harness.click(f"o:view:{oid}::0")
    start = harness.button("⭐ Оставить отзыв")
    await harness.click(start)
    assert "Оцените покупку" in harness.mock.last_text()
    await harness.click(f"rv:rate:{oid}:9:0")
    assert harness.mock.alerts()[-1] == "Некорректная оценка"
    await harness.click(f"rv:rate:{oid}:4:0")
    await harness.message("x" * 1001)
    assert "не более" in harness.mock.last_text()
    await harness.message("Быстро и <b>надёжно</b>")
    assert any("Спасибо за отзыв" in t for t in harness.mock.texts()[-2:])
    assert any("Новый отзыв" in t for t in harness.mock.sent_to(ADMIN_ID))

    # second attempt is rejected, button disappears from order card
    await harness.click(start)
    assert "уже оставили" in harness.mock.alerts()[-1]
    await harness.click(f"o:view:{oid}::0")
    assert "⭐ Оставить отзыв" not in harness.buttons()

    # not published before moderation
    await harness.click("rv:list:0:0:0")
    assert "Пока нет опубликованных" in harness.mock.last_text()

    async with sessionmaker() as s:
        rid = (await s.scalar(select(Review))).id
    # regular user cannot moderate
    await harness.click(f"ar:approve:{rid}:pending:0", uid=OTHER_ID, username="other")
    async with sessionmaker() as s:
        assert (await s.get(Review, rid)).status == ReviewStatus.PENDING

    await harness.click("a:reviews:0:0", **A)
    assert f"#{rid}" in " ".join(harness.buttons())
    await harness.click(f"ar:view:{rid}:pending:0", **A)
    await harness.click(harness.button("✅ Одобрить"), **A)
    assert "Опубликован" in harness.mock.last_text()

    await harness.click("rv:list:0:0:0")
    text = harness.mock.last_text()
    assert "Средний рейтинг: <b>4.0</b>" in text and "Всего отзывов: <b>1</b>" in text
    assert "★★★★☆" in text
    assert "U2000" in text and "&lt;b&gt;надёжно&lt;/b&gt;" in text  # name shown, html escaped

    await harness.click(f"ar:hide:{rid}:approved:0", **A)
    await harness.click("rv:list:0:0:0")
    assert "Пока нет опубликованных" in harness.mock.last_text()

    await harness.click(f"ar:delete:{rid}:hidden:0", **A)
    async with sessionmaker() as s:
        assert await s.get(Review, rid) is None


async def test_skip_comment_and_not_completed(harness, sessionmaker):
    await harness.message("/start")
    await harness.click("st:pack:100")
    await harness.message("durov")
    await harness.click(harness.button("✅ Подтвердить"))
    async with sessionmaker() as s:
        oid = (await s.scalar(select(Order))).id
    await harness.click(f"rv:start:{oid}:0:0")
    assert "после завершения" in harness.mock.alerts()[-1]
    await harness.click(f"o:pay:{oid}:manual:0")
    await harness.click(harness.button("✅ Я оплатил"))
    await harness.click(f"ao:confirm:{oid}", **A)
    await harness.click(f"ao:deliver:{oid}", **A)
    await harness.click(f"rv:rate:{oid}:5:0")
    await harness.click(f"rv:skip:{oid}:0:0")
    assert any("Спасибо за отзыв" in t for t in harness.mock.texts()[-2:])
    async with sessionmaker() as s:
        r = await s.scalar(select(Review))
        assert r.rating == 5 and r.text == "" and r.status == ReviewStatus.PENDING


async def test_public_pagination(harness, sessionmaker, settings):
    async with sessionmaker() as s:
        svc = ReviewService(s)
        for tg in range(10, 17):
            user, order = await completed_order(s, settings, tg=tg)
            r = await svc.create(user, order.id, 5, f"отзыв {tg}")
            await svc.moderate(r.id, ReviewStatus.APPROVED, ADMIN_ID)
        await s.commit()
    await harness.message("/start")
    await harness.click("rv:list:0:0:0")
    assert "стр. 1/2" in harness.mock.last_text() and "Всего отзывов: <b>7</b>" in harness.mock.last_text()
    await harness.click(harness.button("›"))
    assert "стр. 2/2" in harness.mock.last_text()
