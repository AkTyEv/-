"""Bank transfer (KZT requisites) inside the Telegram bot."""
from __future__ import annotations

from decimal import Decimal

from sqlalchemy import func, select

from database.models import (AppSetting, Order, OrderStatus, Payment, PaymentStatus, Product, ProductStatus,
                             Transaction)
from services.admin import AdminService
from services.bans import BanService
from services.payments import manual_flow
from utils.security import SecretBox

from .conftest import ADMIN_ID, OTHER_ID, USER_ID

A = dict(uid=ADMIN_ID, username="admin")
REQS = "Kaspi: +7 700 111-22-33\nПолучатель: Владислав В."


async def set_reqs(harness):
    await harness.click("a:manual_pay:0:0", **A)
    await harness.click(harness.button("✏️ Изменить реквизиты"), **A)
    await harness.message(REQS, **A)


async def stars_order(harness, sessionmaker) -> int:
    await harness.message("/start")
    await harness.click("st:pack:100")
    await harness.message("durov")
    await harness.click(harness.button("✅ Подтвердить"))
    async with sessionmaker() as s:
        return (await s.scalar(select(Order).order_by(Order.id.desc()))).id


async def pay_manual(harness, oid: int) -> None:
    await harness.click(f"o:pay:{oid}:manual:0")


def admin_notes(harness) -> list[str]:
    return [t for t in harness.mock.sent_to(ADMIN_ID) if "проверьте поступление" in t]


# ---------------- admin settings ----------------
async def test_admin_sets_requisites_and_toggles(harness, sessionmaker, settings):
    await set_reqs(harness)
    text = harness.mock.last_text()
    assert "Реквизиты сохранены" in text and "Kaspi: +7 700 111-22-33" in text and "включён" in text
    async with sessionmaker() as s:
        row = await s.get(AppSetting, manual_flow.KEY_DETAILS)
        assert row.value == REQS and row.updated_by == ADMIN_ID
    await harness.click(harness.button("⏸ Выключить"), **A)
    assert "выключен" in harness.mock.last_text()
    assert any("выключил оплату переводом" in t for t in harness.mock.sent_to(ADMIN_ID))
    oid = await stars_order(harness, sessionmaker)
    assert not any(b.startswith("💳 Перевод") for b in harness.buttons())    # method hidden when disabled
    await pay_manual(harness, oid)                                            # direct callback refused
    assert harness.mock.alerts()[-1] == "Оплата недоступна"
    await harness.click("a:manual_pay_toggle:0:0", **A)
    async with sessionmaker() as s:
        assert (await manual_flow.get_config(s, settings)).enabled


async def test_env_defaults_until_admin_changes(session, settings):
    cfg = await manual_flow.get_config(session, settings)
    assert cfg.enabled and cfg.details == "Карта 0000" and cfg.usable       # from .env (test settings)
    await manual_flow.set_enabled(session, False, ADMIN_ID)
    assert not (await manual_flow.get_config(session, settings)).usable


async def test_cannot_enable_without_requisites(harness, settings, sessionmaker):
    async with sessionmaker() as s:
        await manual_flow.set_enabled(s, False, ADMIN_ID)
        s.add(AppSetting(key=manual_flow.KEY_DETAILS, value="", updated_by=ADMIN_ID))
        await s.commit()
    await harness.click("a:manual_pay_toggle:0:0", **A)
    assert harness.mock.alerts()[-1] == "Сначала укажите реквизиты"


async def test_non_admin_cannot_manage(harness, sessionmaker):
    await harness.message("/start", uid=OTHER_ID, username="other")
    for data in ["a:manual_pay:0:0", "a:manual_pay_toggle:0:0", "a:manual_pay_edit:0:0",
                 "a:manual_pay_history:0:0", "a:orders_awaiting:0:0"]:
        await harness.click(data, uid=OTHER_ID, username="other")
        assert harness.mock.alerts()[-1].startswith("Кнопка устарела"), data
    async with sessionmaker() as s:
        assert await s.scalar(select(func.count()).select_from(AppSetting)) == 0


# ---------------- buyer flow ----------------
async def test_full_flow_double_tap_and_single_notification(harness, sessionmaker):
    await set_reqs(harness)
    oid = await stars_order(harness, sessionmaker)
    assert "💳 Перевод по реквизитам (KZT)" in harness.buttons()
    await pay_manual(harness, oid)
    text = harness.mock.last_text()
    assert REQS.split("\n")[0] in text and "150 ₸" in text and f"Заказ #{oid}" in text   # sum, requisites, purpose
    await pay_manual(harness, oid)                                  # repeated tap → same payment
    async with sessionmaker() as s:
        assert await s.scalar(select(func.count(Payment.id))) == 1
    await harness.click(harness.button("✅ Я оплатил"))
    await harness.photo()                                           # receipt → awaiting confirmation
    await harness.click(f"o:paid:{oid}::0")                         # repeated "Я оплатил"
    assert "уже на проверке" in harness.mock.alerts()[-1]
    async with sessionmaker() as s:
        o = await s.get(Order, oid)
        assert o.status == OrderStatus.AWAITING_CONFIRMATION       # NOT paid
        assert (await s.scalar(select(Payment))).status == PaymentStatus.PENDING
    notes = admin_notes(harness)
    assert len(notes) == 1
    assert f"#{oid}" in notes[0] and str(USER_ID) in notes[0] and "150 ₸" in notes[0]
    await harness.click(f"o:view:{oid}::0")
    assert "Ожидает подтверждения оплаты" in harness.mock.last_text()

    await harness.click("a:orders_awaiting:0:0", **A)
    assert any(f"#{oid}" in b for b in harness.buttons())
    await harness.click(f"ao:confirm:{oid}", **A)
    await harness.click(f"ao:confirm:{oid}", **A)                   # re-processing
    assert "уже обработан" in harness.mock.alerts()[-1]
    assert any("Оплата подтверждена" in t and f"#{oid}" in t for t in harness.mock.sent_to(USER_ID))
    async with sessionmaker() as s:
        assert (await s.get(Order, oid)).status == OrderStatus.PAID
        assert await s.scalar(select(func.count(Transaction.id))) == 1
        p = await s.scalar(select(Payment))
        assert p.status == PaymentStatus.CONFIRMED and p.confirmed_by == ADMIN_ID
    await harness.click("a:manual_pay_history:0:0", **A)
    assert f"#{oid}" in harness.mock.last_text() and "подтверждён" in harness.mock.last_text()


async def test_forged_confirmation_by_non_admin(harness, sessionmaker):
    oid = await stars_order(harness, sessionmaker)
    await pay_manual(harness, oid)
    await harness.pay_with_receipt(oid)
    for data in [f"ao:confirm:{oid}", f"ao:deliver:{oid}", f"ao:reject:{oid}", f"ao:receipt_again:{oid}"]:
        await harness.click(data, uid=USER_ID, username="buyer_one")    # the buyer himself
        await harness.click(data, uid=OTHER_ID, username="other")
    async with sessionmaker() as s:
        assert (await s.get(Order, oid)).status == OrderStatus.AWAITING_CONFIRMATION
        assert await s.scalar(select(func.count(Transaction.id))) == 0
    assert not any("Оплата подтверждена" in t for t in harness.mock.sent_to(USER_ID))


async def test_reject_releases_account_and_notifies(harness, sessionmaker, settings):
    async with sessionmaker() as s:
        pid = (await AdminService(s, SecretBox(settings.encryption_key)).add_product(
            ADMIN_ID, title="Аккаунт", country="USA", region="", characteristics="", description="",
            price=Decimal("5000"), category_name=None)).id
        await s.commit()
    await harness.message("/start")
    await harness.click(f"cat:buy::0:{pid}")
    await harness.click(harness.button("✅ Подтвердить"))
    async with sessionmaker() as s:
        oid = (await s.scalar(select(Order))).id
    await pay_manual(harness, oid)
    await harness.pay_with_receipt(oid)
    await harness.click(f"ao:reject:{oid}", **A)
    assert any("не подтверждена" in t and f"#{oid}" in t for t in harness.mock.sent_to(USER_ID))
    await harness.click(f"ao:confirm:{oid}", **A)                     # confirm after reject → refused
    await harness.click(f"o:paid:{oid}::0")                           # "Я оплатил" after reject → refused
    async with sessionmaker() as s:
        assert (await s.get(Order, oid)).status == OrderStatus.CANCELLED
        assert (await s.get(Product, pid)).status == ProductStatus.AVAILABLE
        p = await s.scalar(select(Payment))
        assert p.status == PaymentStatus.REJECTED and p.confirmed_by == ADMIN_ID
        assert await s.scalar(select(func.count(Transaction.id))) == 0
    await harness.click("a:manual_pay_history:0:0", **A)
    assert "отклонён" in harness.mock.last_text()


async def test_tampered_amount_is_refused(harness, sessionmaker):
    oid = await stars_order(harness, sessionmaker)
    await pay_manual(harness, oid)
    async with sessionmaker() as s:
        (await s.scalar(select(Payment))).amount = Decimal("1.00")
        await s.commit()
    await harness.click(f"o:paid:{oid}::0")
    assert "не совпадает" in harness.mock.alerts()[-1]
    await harness.click(f"ao:confirm:{oid}", **A)
    assert "не совпадает" in harness.mock.alerts()[-1]
    async with sessionmaker() as s:
        assert (await s.get(Order, oid)).status == OrderStatus.PENDING_PAYMENT


async def test_banned_buyer_cannot_report(harness, sessionmaker, settings):
    oid = await stars_order(harness, sessionmaker)
    await pay_manual(harness, oid)
    async with sessionmaker() as s:
        await BanService(s).ban(USER_ID, "спам", "forever", ADMIN_ID, [ADMIN_ID])
        await s.commit()
    await harness.click(f"o:paid:{oid}::0")
    assert "ограничен" in harness.mock.alerts()[-1]
    async with sessionmaker() as s:
        order = await s.get(Order, oid)
        assert order.status == OrderStatus.PENDING_PAYMENT
        try:                                                           # service-level check too
            await manual_flow.start_receipt(s, order, USER_ID)
            raise AssertionError("ban not enforced")
        except manual_flow.ManualPaymentError as e:
            assert "ограничен" in str(e)
    assert admin_notes(harness) == []


async def test_report_without_manual_payment_refused(harness, sessionmaker):
    oid = await stars_order(harness, sessionmaker)
    await harness.click(f"o:paid:{oid}::0")                           # no payment method chosen yet
    assert "Сначала выберите" in harness.mock.alerts()[-1]
    await harness.click(f"o:paid:{oid}::0", uid=OTHER_ID, username="other")   # someone else's order
    assert harness.mock.alerts()[-1] == "Заказ не найден"


# ---------------- report_manual_payment(): self-contained checks ----------------
async def _service_order(session, settings, with_payment=True):
    from database.repositories import UserRepository
    from services.orders.service import OrderService
    user, _ = await UserRepository(session).upsert(USER_ID, "buyer", "Buyer")
    svc = OrderService(session, settings)
    order = await svc.create_stars_order(user, 100, "durov", "svc-1")
    payment = await svc.attach_payment(order, "manual", "M-svc", None) if with_payment else None
    return svc, order, payment


async def test_report_manual_payment_checks_inside_service(session, settings):
    import pytest
    from services.orders.service import OrderError
    svc, order, _ = await _service_order(session, settings, with_payment=False)
    with pytest.raises(OrderError, match="Сначала выберите"):
        await svc.report_manual_payment(order)                       # no manual payment
    xr_pay = await svc.attach_payment(order, "xrocket", "inv_x", "https://t.me/x")
    with pytest.raises(OrderError, match="Сначала выберите"):
        await svc.report_manual_payment(order)                       # latest payment is not manual
    xr_pay.status = PaymentStatus.EXPIRED
    pay = await svc.attach_payment(order, "manual", "M-svc", None)
    pay.amount = Decimal("1.00")
    await session.flush()
    with pytest.raises(OrderError, match="не совпадает"):
        await svc.report_manual_payment(order)                       # tampered amount
    pay.amount = order.total
    await BanService(session).ban(USER_ID, "спам", "forever", ADMIN_ID, [ADMIN_ID])
    with pytest.raises(OrderError, match="ограничен"):
        await svc.report_manual_payment(order)                       # banned buyer
    await BanService(session).unban(USER_ID, ADMIN_ID)
    assert await svc.report_manual_payment(order) is True
    assert await svc.report_manual_payment(order) is False           # already reported
    await session.refresh(pay)
    assert order.status == OrderStatus.AWAITING_CONFIRMATION and pay.status == PaymentStatus.PENDING


# ---------------- timeout / reminders ----------------
async def _awaiting_account_order(harness, sessionmaker, settings) -> tuple[int, int]:
    async with sessionmaker() as s:
        pid = (await AdminService(s, SecretBox(settings.encryption_key)).add_product(
            ADMIN_ID, title="Аккаунт", country="USA", region="", characteristics="", description="",
            price=Decimal("5000"), category_name=None)).id
        await s.commit()
    await harness.message("/start")
    await harness.click(f"cat:buy::0:{pid}")
    await harness.click(harness.button("✅ Подтвердить"))
    async with sessionmaker() as s:
        oid = (await s.scalar(select(Order).order_by(Order.id.desc()))).id
    await pay_manual(harness, oid)
    await harness.pay_with_receipt(oid)
    return oid, pid


async def _age(sessionmaker, oid: int, hours: float) -> None:
    from datetime import timedelta

    from sqlalchemy import update

    from database.models import utcnow
    async with sessionmaker() as s:
        await s.execute(update(Order).where(Order.id == oid).values(updated_at=utcnow() - timedelta(hours=hours)))
        await s.commit()


async def test_timeout_cannot_cancel_after_admin_confirmed_race(session, settings):
    """Worker selected the order, then an admin confirmed it before the cancel ran: cancel must be a no-op."""
    svc, order, pay = await _service_order(session, settings)
    assert await svc.report_manual_payment(order)
    await svc.confirm_payment(order.id, pay, ADMIN_ID)                # admin wins the race
    assert await svc.cancel_unconfirmed(order.id, "test") is None
    await session.refresh(order)
    await session.refresh(pay)
    assert order.status == OrderStatus.PAID and pay.status == PaymentStatus.CONFIRMED


# ---------------- timeout: reminders, grace period, restarts ----------------
async def _rewind_warnings(sessionmaker, oid: int, hours: float) -> None:
    """Move every delivered warning about the order `hours` into the past (simulates elapsed time)."""
    from datetime import timedelta

    from database.models import Log
    async with sessionmaker() as s:
        for row in await s.scalars(select(Log).where(Log.details == f"order={oid}",
                                                     Log.action.in_(manual_flow.WARNINGS))):
            row.created_at = row.created_at - timedelta(hours=hours)
        await s.commit()


async def _warning_count(sessionmaker, oid: int, action: str) -> int:
    from database.models import Log
    async with sessionmaker() as s:
        return await s.scalar(select(func.count(Log.id)).where(Log.details == f"order={oid}", Log.action == action))


async def _state(sessionmaker, oid: int, pid: int):
    async with sessionmaker() as s:
        return (await s.get(Order, oid)).status, (await s.get(Product, pid)).status


async def _run(sessionmaker, settings, harness, notifier=None):
    from services.orders.workers import manual_confirmations_once
    return await manual_confirmations_once(sessionmaker, settings, notifier or harness.dp["notifier"])


async def test_bot_down_80h_reminds_first_and_cancels_only_after_grace(harness, sessionmaker, settings):
    oid, pid = await _awaiting_account_order(harness, sessionmaker, settings)
    await _age(sessionmaker, oid, 80)                         # bot was off; order is way past the 72 h timeout
    assert await _run(sessionmaker, settings, harness) == (1, 0, 0)          # first pass: remind, do NOT cancel
    assert await _state(sessionmaker, oid, pid) == (OrderStatus.AWAITING_CONFIRMATION, ProductStatus.RESERVED)
    note = [t for t in harness.mock.sent_to(ADMIN_ID) if "ждёт решения 80 ч" in t][-1]
    assert "не раньше чем через 24 ч" in note
    assert not any("не подтверждена в срок" in t for t in harness.mock.sent_to(USER_ID))
    await _rewind_warnings(sessionmaker, oid, 23)            # 23 h later: still inside the grace period
    assert (await _run(sessionmaker, settings, harness))[2] == 0
    assert await _state(sessionmaker, oid, pid) == (OrderStatus.AWAITING_CONFIRMATION, ProductStatus.RESERVED)
    await _rewind_warnings(sessionmaker, oid, 2)             # 25 h after the first reminder
    assert (await _run(sessionmaker, settings, harness))[2] == 1
    assert await _state(sessionmaker, oid, pid) == (OrderStatus.CANCELLED, ProductStatus.AVAILABLE)
    async with sessionmaker() as s:
        p = await s.scalar(select(Payment))
        assert p.status == PaymentStatus.REJECTED and p.confirmed_by is None
        assert await s.scalar(select(func.count(Transaction.id))) == 0
    assert any("не подтверждена в срок" in t and f"#{oid}" in t for t in harness.mock.sent_to(USER_ID))
    assert any("отменён по таймауту" in t for t in harness.mock.sent_to(ADMIN_ID))
    await harness.click(f"ao:confirm:{oid}", **A)            # late admin confirmation → no-op
    assert "уже обработан" in harness.mock.alerts()[-1]
    await harness.click("a:manual_pay_history:0:0", **A)
    assert "по таймауту" in harness.mock.last_text() and "автоматически" in harness.mock.last_text()


async def test_first_reminder_then_grace_before_cancel(harness, sessionmaker, settings):
    oid, pid = await _awaiting_account_order(harness, sessionmaker, settings)
    assert await _run(sessionmaker, settings, harness) == (0, 0, 0)          # fresh order: nothing
    await _age(sessionmaker, oid, 13)
    assert await _run(sessionmaker, settings, harness) == (1, 0, 0)          # first reminder at 13 h
    note = [t for t in harness.mock.sent_to(ADMIN_ID) if "ждёт решения 13 ч" in t][-1]
    assert "не раньше чем через 59 ч" in note                               # 72 - 13
    await _age(sessionmaker, oid, 73)                         # timeout passed, first reminder is "1 minute old"
    assert (await _run(sessionmaker, settings, harness))[2] == 0             # grace not over → no cancel
    await _rewind_warnings(sessionmaker, oid, 24)
    assert (await _run(sessionmaker, settings, harness))[2] == 1
    assert await _state(sessionmaker, oid, pid) == (OrderStatus.CANCELLED, ProductStatus.AVAILABLE)


async def test_repeated_reminder_every_period(harness, sessionmaker, settings):
    oid, pid = await _awaiting_account_order(harness, sessionmaker, settings)
    await _age(sessionmaker, oid, 30)
    assert await _run(sessionmaker, settings, harness) == (1, 0, 0)
    assert await _run(sessionmaker, settings, harness) == (0, 0, 0)          # same period: no duplicate
    await _rewind_warnings(sessionmaker, oid, 12)
    assert await _run(sessionmaker, settings, harness) == (1, 0, 0)          # next period: repeated
    assert await _warning_count(sessionmaker, oid, manual_flow.REMINDER) == 2
    assert len([t for t in harness.mock.sent_to(ADMIN_ID) if "ждёт решения" in t]) == 2
    assert await _state(sessionmaker, oid, pid) == (OrderStatus.AWAITING_CONFIRMATION, ProductStatus.RESERVED)


async def test_reminders_disabled_send_separate_warning_before_cancel(harness, sessionmaker, settings):
    st = settings.model_copy(update={"manual_confirmation_remind_hours": 0})
    oid, pid = await _awaiting_account_order(harness, sessionmaker, settings)
    await _age(sessionmaker, oid, 50)
    assert await _run(sessionmaker, st, harness) == (0, 0, 0)                # before timeout: silence
    await _age(sessionmaker, oid, 100)
    assert await _run(sessionmaker, st, harness) == (0, 1, 0)                # warning, no cancel
    assert any(f"Заказ #{oid} будет отменён через 24 ч" in t for t in harness.mock.sent_to(ADMIN_ID))
    assert await _run(sessionmaker, st, harness) == (0, 0, 0)                # warning only once
    assert await _state(sessionmaker, oid, pid) == (OrderStatus.AWAITING_CONFIRMATION, ProductStatus.RESERVED)
    await _rewind_warnings(sessionmaker, oid, 24)
    assert (await _run(sessionmaker, st, harness))[2] == 1
    assert await _state(sessionmaker, oid, pid) == (OrderStatus.CANCELLED, ProductStatus.AVAILABLE)


async def test_reminders_and_timeout_disabled_never_cancel(harness, sessionmaker, settings):
    off = settings.model_copy(update={"manual_confirmation_timeout_hours": 0, "manual_confirmation_remind_hours": 0})
    oid, pid = await _awaiting_account_order(harness, sessionmaker, settings)
    await _age(sessionmaker, oid, 1000)
    assert await _run(sessionmaker, off, harness) == (0, 0, 0)
    assert await _state(sessionmaker, oid, pid) == (OrderStatus.AWAITING_CONFIRMATION, ProductStatus.RESERVED)


async def test_undelivered_warning_never_starts_grace(harness, sessionmaker, settings):
    """Requirement: cancel only after admins could see a warning. Failed delivery records nothing."""
    from services.notifications import Notifier
    oid, pid = await _awaiting_account_order(harness, sessionmaker, settings)
    await _age(sessionmaker, oid, 500)
    nobody = Notifier(harness.bot, admin_ids=[])              # e.g. all admins blocked the bot
    for _ in range(3):
        assert await _run(sessionmaker, settings, harness, notifier=nobody) == (0, 0, 0)
    assert await _warning_count(sessionmaker, oid, manual_flow.REMINDER) == 0
    assert await _state(sessionmaker, oid, pid) == (OrderStatus.AWAITING_CONFIRMATION, ProductStatus.RESERVED)
    assert await _run(sessionmaker, settings, harness) == (1, 0, 0)          # once delivered → grace starts


async def test_admin_confirmed_before_autocancel(harness, sessionmaker, settings):
    oid, pid = await _awaiting_account_order(harness, sessionmaker, settings)
    await _age(sessionmaker, oid, 80)
    assert await _run(sessionmaker, settings, harness) == (1, 0, 0)
    await _rewind_warnings(sessionmaker, oid, 30)            # cancel would be due now…
    await harness.click(f"ao:confirm:{oid}", **A)            # …but the admin decides first
    assert await _run(sessionmaker, settings, harness) == (0, 0, 0)
    assert await _state(sessionmaker, oid, pid) == (OrderStatus.PAID, ProductStatus.SOLD)
    assert not any("не подтверждена в срок" in t for t in harness.mock.sent_to(USER_ID))


def test_invalid_timeout_settings(settings):
    import pytest
    base = settings.model_dump()
    for remind, timeout in [(72, 72), (100, 72), (73, 72)]:
        with pytest.raises(ValueError, match="must be less than"):
            type(settings)(**{**base, "manual_confirmation_remind_hours": remind,
                              "manual_confirmation_timeout_hours": timeout})
    for remind, timeout in [(12, 72), (0, 72), (12, 0), (0, 0), (71, 72)]:
        type(settings)(**{**base, "manual_confirmation_remind_hours": remind,
                          "manual_confirmation_timeout_hours": timeout})
    with pytest.raises(ValueError):
        type(settings)(**{**base, "manual_confirmation_grace_hours": 0})


def test_invalid_timeout_settings_from_env(monkeypatch):
    import pytest
    from cryptography.fernet import Fernet

    import config
    monkeypatch.setenv("BOT_TOKEN", "123456:TEST-TOKEN")
    monkeypatch.setenv("ENCRYPTION_KEY", Fernet.generate_key().decode())
    monkeypatch.setenv("MANUAL_CONFIRMATION_REMIND_HOURS", "80")
    monkeypatch.setenv("MANUAL_CONFIRMATION_TIMEOUT_HOURS", "72")
    config.get_settings.cache_clear()
    try:
        with pytest.raises(ValueError, match="MANUAL_CONFIRMATION_REMIND_HOURS"):
            config.get_settings()
    finally:
        config.get_settings.cache_clear()
