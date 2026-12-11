"""Payment receipts for bank transfers (KZT): request, upload, admin review, resubmission, history."""
from __future__ import annotations

from datetime import timedelta

import pytest
from sqlalchemy import func, select, update

from database.models import (Order, OrderStatus, Payment, PaymentReceipt, PaymentStatus, ReceiptStatus, Transaction,
                             utcnow)
from services.bans import BanService
from services.payments import manual_flow

from .conftest import ADMIN_ID, OTHER_ID, USER_ID

A = dict(uid=ADMIN_ID, username="admin")
O = dict(uid=OTHER_ID, username="other")
PROMPT = "Пожалуйста, отправьте чек об оплате."


async def new_order(harness, sessionmaker) -> int:
    await harness.message("/start")
    await harness.click("st:pack:100")
    await harness.message("durov")
    await harness.click(harness.button("✅ Подтвердить"))
    async with sessionmaker() as s:
        oid = (await s.scalar(select(Order).order_by(Order.id.desc()))).id
    await harness.click(f"o:pay:{oid}:manual:0")
    return oid


async def state_of(sessionmaker, oid):
    async with sessionmaker() as s:
        o = await s.get(Order, oid)
        p = await s.scalar(select(Payment).where(Payment.order_id == oid))
        rs = list(await s.scalars(select(PaymentReceipt).where(PaymentReceipt.order_id == oid)
                                  .order_by(PaymentReceipt.id)))
        return o.status, p.status, [(r.kind, r.file_id, r.status) for r in rs]


# ---------------- request ----------------
async def test_paid_asks_for_receipt_without_changing_status(harness, sessionmaker):
    oid = await new_order(harness, sessionmaker)
    await harness.click(f"o:paid:{oid}::0")
    text = harness.mock.last_text()
    assert PROMPT in text and "фотографию, скриншот или PDF-документ" in text
    assert "передан администратору на проверку" in text
    assert "❌ Отменить отправку чека" in harness.buttons()
    status, pay, receipts = await state_of(sessionmaker, oid)
    assert (status, pay, receipts) == (OrderStatus.PENDING_PAYMENT, PaymentStatus.PENDING, [])
    assert not [t for t in harness.mock.sent_to(ADMIN_ID) if "проверьте поступление" in t]   # admins not bothered yet


# ---------------- accepted files ----------------
async def test_photo_receipt_accepted_and_forwarded(harness, sessionmaker):
    oid = await new_order(harness, sessionmaker)
    await harness.click(f"o:paid:{oid}::0")
    file_id = await harness.photo()
    status, pay, receipts = await state_of(sessionmaker, oid)
    assert status == OrderStatus.AWAITING_CONFIRMATION and pay == PaymentStatus.PENDING   # NOT confirmed
    assert receipts == [("photo", file_id, ReceiptStatus.SUBMITTED)]                       # largest size stored
    files = harness.mock.files_to(ADMIN_ID)
    assert len(files) == 1 and files[0][:2] == ("photo", file_id)
    caption = files[0][2]
    for part in [f"Номер заказа: <b>#{oid}</b>", "Покупатель:", f"Telegram ID: <code>{USER_ID}</code>",
                 "Товар:", "Сумма: <b>150 ₸</b>", "Валюта: KZT"]:
        assert part in caption, part
    assert any("Чек получен" in t for t in harness.mock.sent_to(USER_ID))
    send = [r for r in harness.mock.requests if type(r).__name__ == "SendPhoto"][0]
    labels = [b.text for row in send.reply_markup.inline_keyboard for b in row]
    assert labels == ["✅ Подтвердить оплату", "❌ Отклонить оплату", "🔄 Запросить другой чек"]


@pytest.mark.parametrize("mime,name", [("application/pdf", "kaspi-check.pdf"), ("image/png", "screen.PNG"),
                                       ("image/jpeg", "scan.jpeg"), ("image/webp", "check.webp"),
                                       ("application/pdf", None)])
async def test_document_receipts_accepted(harness, sessionmaker, mime, name):
    oid = await new_order(harness, sessionmaker)
    await harness.click(f"o:paid:{oid}::0")
    file_id = await harness.document(mime, name)
    status, _, receipts = await state_of(sessionmaker, oid)
    assert status == OrderStatus.AWAITING_CONFIRMATION and receipts == [("document", file_id, ReceiptStatus.SUBMITTED)]
    assert harness.mock.files_to(ADMIN_ID)[0][:2] == ("document", file_id)


# ---------------- rejected content ----------------
@pytest.mark.parametrize("mime,name,size", [
    ("application/x-msdownload", "check.exe", 50_000),
    ("application/x-msdownload", "check.pdf", 50_000),     # renamed executable
    ("application/pdf", "check.exe", 50_000),              # wrong extension
    ("application/zip", "check.zip", 50_000),
    ("image/svg+xml", "check.svg", 5_000),
    ("text/html", "check.html", 5_000),
    (None, "check", 5_000),
    ("application/pdf", "big.pdf", 25 * 1024 * 1024),      # > 20 MB
    ("application/pdf", "empty.pdf", 0),
])
async def test_unsupported_files_rejected(harness, sessionmaker, mime, name, size):
    oid = await new_order(harness, sessionmaker)
    await harness.click(f"o:paid:{oid}::0")
    await harness.document(mime, name, size=size)
    assert harness.mock.last_text().startswith("❌")
    status, _, receipts = await state_of(sessionmaker, oid)
    assert (status, receipts) == (OrderStatus.PENDING_PAYMENT, [])
    assert harness.mock.files_to(ADMIN_ID) == []
    await harness.photo()                                    # still waiting: a valid file is accepted afterwards
    assert (await state_of(sessionmaker, oid))[0] == OrderStatus.AWAITING_CONFIRMATION


async def test_text_and_oversized_photo_rejected(harness, sessionmaker):
    oid = await new_order(harness, sessionmaker)
    await harness.click(f"o:paid:{oid}::0")
    await harness.message("я оплатил, честно")
    assert "Нужен чек" in harness.mock.last_text()
    await harness.photo(size=21 * 1024 * 1024)
    assert "слишком большой" in harness.mock.last_text()
    assert (await state_of(sessionmaker, oid))[2] == []


async def test_photo_without_request_is_ignored(harness, sessionmaker):
    oid = await new_order(harness, sessionmaker)
    await harness.photo()                                    # no «Я оплатил» yet
    assert (await state_of(sessionmaker, oid))[2] == []


# ---------------- ownership ----------------
async def test_receipt_from_another_user(harness, sessionmaker):
    oid = await new_order(harness, sessionmaker)
    await harness.click(f"o:paid:{oid}::0")                  # buyer is waiting
    await harness.message("/start", **O)
    await harness.click(f"o:paid:{oid}::0", **O)             # someone else's order
    assert harness.mock.alerts()[-1] == "Заказ не найден"
    await harness.click(f"o:receipt:{oid}::0", **O)
    assert harness.mock.alerts()[-1] == "Заказ не найден"
    await harness.photo(**O)                                 # other user's photo is not attached
    assert (await state_of(sessionmaker, oid))[2] == []
    async with sessionmaker() as s:
        order = await s.get(Order, oid)
        with pytest.raises(manual_flow.ManualPaymentError, match="не найден"):
            await manual_flow.submit_receipt(s, harness.dp["settings"], order, OTHER_ID,
                                             manual_flow.ReceiptFile("photo", "x", "y", None, None, 10))


# ---------------- repeated buttons / cancel ----------------
async def test_repeated_buttons_and_cancel(harness, sessionmaker):
    oid = await new_order(harness, sessionmaker)
    await harness.click(f"o:paid:{oid}::0")
    await harness.click(f"o:paid:{oid}::0")                  # double tap: same prompt, nothing created
    assert PROMPT in harness.mock.last_text()
    await harness.click(harness.button("❌ Отменить отправку чека"))
    assert "Отправка чека отменена" in harness.mock.last_text()
    await harness.photo()                                    # not waiting anymore
    assert (await state_of(sessionmaker, oid))[2] == []
    await harness.pay_with_receipt(oid)
    await harness.click(f"o:paid:{oid}::0")                  # receipt already under review
    assert "уже на проверке" in harness.mock.alerts()[-1]
    await harness.photo()                                    # second photo is not taken
    async with sessionmaker() as s:
        assert await s.scalar(select(func.count(PaymentReceipt.id))) == 1
        assert await s.scalar(select(func.count(Payment.id))) == 1
        assert await s.scalar(select(func.count(Order.id))) == 1
    assert len(harness.mock.files_to(ADMIN_ID)) == 1


# ---------------- resubmission ----------------
async def test_admin_requests_another_receipt(harness, sessionmaker):
    oid = await new_order(harness, sessionmaker)
    first = await harness.pay_with_receipt(oid)
    await harness.click(f"ao:receipt_again:{oid}", **O)       # non-admin
    assert harness.mock.alerts()[-1].startswith("Кнопка устарела")
    await harness.click(f"ao:receipt_again:{oid}", **A)
    await harness.click(f"ao:receipt_again:{oid}", **A)       # duplicate callback
    assert "уже запрошен" in harness.mock.alerts()[-1]
    status, pay, receipts = await state_of(sessionmaker, oid)
    assert (status, pay) == (OrderStatus.AWAITING_CONFIRMATION, PaymentStatus.PENDING)
    assert receipts == [("photo", first, ReceiptStatus.RESUBMIT_REQUESTED)]
    note = [t for t in harness.mock.sent_to(USER_ID) if "Нужен другой чек" in t]
    assert len(note) == 1 and f"#{oid}" in note[0]
    second = await harness.document("application/pdf", "new.pdf")   # bot already waits for a new file
    status, pay, receipts = await state_of(sessionmaker, oid)
    assert (status, pay) == (OrderStatus.AWAITING_CONFIRMATION, PaymentStatus.PENDING)
    assert receipts == [("photo", first, ReceiptStatus.REJECTED), ("document", second, ReceiptStatus.SUBMITTED)]
    resent = harness.mock.files_to(ADMIN_ID)[-1]
    assert resent[:2] == ("document", second) and "повторно" in resent[2]
    async with sessionmaker() as s:                          # same order, same payment
        assert await s.scalar(select(func.count(Order.id))) == 1
        assert await s.scalar(select(func.count(Payment.id))) == 1


async def test_resubmit_button_works_after_state_loss(harness, sessionmaker):
    oid = await new_order(harness, sessionmaker)
    await harness.pay_with_receipt(oid)
    await harness.click(f"ao:receipt_again:{oid}", **A)
    await harness.message("/start")                          # state reset (e.g. bot restart / /start)
    await harness.photo()
    assert len((await state_of(sessionmaker, oid))[2]) == 1
    await harness.click(f"o:receipt:{oid}::0")               # «📸 Отправить новый чек»
    assert PROMPT in harness.mock.last_text()
    await harness.photo()
    assert [r[2] for r in (await state_of(sessionmaker, oid))[2]] == [ReceiptStatus.REJECTED, ReceiptStatus.SUBMITTED]


# ---------------- admin decisions ----------------
async def test_confirm_after_receipt_and_history(harness, sessionmaker):
    oid = await new_order(harness, sessionmaker)
    first = await harness.pay_with_receipt(oid)
    await harness.click(f"ao:receipt_again:{oid}", **A)
    second = await harness.photo()
    for data in [f"ao:confirm:{oid}"]:
        await harness.click(data, **O)                       # non-admin can't confirm
        await harness.click(data)
    assert (await state_of(sessionmaker, oid))[0] == OrderStatus.AWAITING_CONFIRMATION
    await harness.click(f"ao:confirm:{oid}", **A)
    await harness.click(f"ao:confirm:{oid}", **A)            # duplicate
    assert "уже обработан" in harness.mock.alerts()[-1]
    status, pay, receipts = await state_of(sessionmaker, oid)
    assert (status, pay) == (OrderStatus.PAID, PaymentStatus.CONFIRMED)
    assert receipts == [("photo", first, ReceiptStatus.REJECTED), ("photo", second, ReceiptStatus.ACCEPTED)]
    async with sessionmaker() as s:
        assert await s.scalar(select(func.count(Transaction.id))) == 1
        r = await s.scalar(select(PaymentReceipt).where(PaymentReceipt.file_id == second))
        assert r.reviewed_by == ADMIN_ID and r.reviewed_at is not None
    before = len(harness.mock.files_to(ADMIN_ID))
    await harness.click(f"ao:receipts:{oid}", **A)           # history: list + both files
    assert any(f"Чеки по заказу #{oid}" in t and "всего 2" in t for t in harness.mock.sent_to(ADMIN_ID))
    assert [f[1] for f in harness.mock.files_to(ADMIN_ID)[before:]] == [first, second]
    await harness.click(f"ao:receipts:{oid}", **O)
    assert harness.mock.alerts()[-1].startswith("Кнопка устарела")


async def test_reject_after_receipt(harness, sessionmaker):
    oid = await new_order(harness, sessionmaker)
    await harness.pay_with_receipt(oid)
    await harness.click(f"ao:reject:{oid}", **A)
    await harness.click(f"ao:reject:{oid}", **A)
    assert "уже обработан" in harness.mock.alerts()[-1]
    status, pay, receipts = await state_of(sessionmaker, oid)
    assert (status, pay, receipts[0][2]) == (OrderStatus.CANCELLED, PaymentStatus.REJECTED, ReceiptStatus.REJECTED)
    assert any("не подтверждена" in t for t in harness.mock.sent_to(USER_ID))
    await harness.click(f"ao:receipt_again:{oid}", **A)       # too late to ask for a receipt
    assert "уже обработан" in harness.mock.alerts()[-1]


# ---------------- bans ----------------
async def test_banned_user_cannot_send_receipt(harness, sessionmaker, settings):
    oid = await new_order(harness, sessionmaker)
    await harness.click(f"o:paid:{oid}::0")                  # waiting for a receipt…
    async with sessionmaker() as s:
        await BanService(s).ban(USER_ID, "мошенничество", "forever", ADMIN_ID, [ADMIN_ID])
        await s.commit()
    await harness.photo()                                    # …but now banned
    assert "ограничен" in harness.mock.last_text()
    assert (await state_of(sessionmaker, oid))[2] == [] and harness.mock.files_to(ADMIN_ID) == []
    async with sessionmaker() as s:
        order = await s.get(Order, oid)
        with pytest.raises(manual_flow.ManualPaymentError, match="ограничен"):
            await manual_flow.submit_receipt(s, settings, order, USER_ID,
                                             manual_flow.ReceiptFile("photo", "x", "y", None, None, 10))


# ---------------- delivery fallback / expiry ----------------
async def test_text_fallback_when_file_cannot_be_forwarded(harness, sessionmaker):
    harness.mock.fail_files_to.add(ADMIN_ID)
    oid = await new_order(harness, sessionmaker)
    await harness.pay_with_receipt(oid)
    assert any("проверьте поступление" in t and f"#{oid}" in t for t in harness.mock.sent_to(ADMIN_ID))
    assert (await state_of(sessionmaker, oid))[0] == OrderStatus.AWAITING_CONFIRMATION


async def test_waiting_for_receipt_keeps_order_alive(harness, sessionmaker):
    oid = await new_order(harness, sessionmaker)
    async with sessionmaker() as s:                          # reservation almost over
        await s.execute(update(Order).where(Order.id == oid).values(expires_at=utcnow() + timedelta(minutes=1)))
        await s.commit()
    await harness.click(f"o:paid:{oid}::0")
    async with sessionmaker() as s:
        left = (await s.get(Order, oid)).expires_at - utcnow()
        assert left > timedelta(minutes=29)
    async with sessionmaker() as s:                          # expired anyway → receipt refused, no status change
        await s.execute(update(Order).where(Order.id == oid).values(status=OrderStatus.EXPIRED))
        await s.commit()
    await harness.photo()
    assert "обработан" in harness.mock.last_text()
    assert (await state_of(sessionmaker, oid))[2] == []


# ---------------- timeout logic still applies ----------------
async def test_timeout_logic_unchanged_with_receipts(harness, sessionmaker, settings):
    from services.orders.workers import manual_confirmations_once
    oid = await new_order(harness, sessionmaker)
    await harness.pay_with_receipt(oid)
    async with sessionmaker() as s:
        await s.execute(update(Order).where(Order.id == oid).values(updated_at=utcnow() - timedelta(hours=80)))
        await s.commit()
    assert await manual_confirmations_once(sessionmaker, settings, harness.dp["notifier"]) == (1, 0, 0)  # remind only
    assert (await state_of(sessionmaker, oid))[0] == OrderStatus.AWAITING_CONFIRMATION
    async with sessionmaker() as s:                          # 25 h after the first delivered reminder
        from database.models import Log
        for row in await s.scalars(select(Log).where(Log.details == f"order={oid}",
                                                     Log.action.in_(manual_flow.WARNINGS))):
            row.created_at = row.created_at - timedelta(hours=25)
        await s.commit()
    assert (await manual_confirmations_once(sessionmaker, settings, harness.dp["notifier"]))[2] == 1
    status, pay, receipts = await state_of(sessionmaker, oid)
    assert (status, pay, receipts[0][2]) == (OrderStatus.CANCELLED, PaymentStatus.REJECTED, ReceiptStatus.REJECTED)


# ---------------- migration ----------------
def test_migration_only_adds_receipts_table(tmp_path):
    import sqlite3

    from alembic import command

    from database.migrate import alembic_config, upgrade_to_head
    db = tmp_path / "m.db"
    url = f"sqlite+aiosqlite:///{db}"
    command.upgrade(alembic_config(url), "0007")
    con = sqlite3.connect(db)
    con.execute("insert into users(id,telegram_id,is_banned,last_seen_at,created_at) values(1,5,0,'2026-01-01','2026-01-01')")
    con.execute("insert into orders(id,user_id,type,status,stars_amount,recipient_username,amount,discount,total,currency,"
                "idempotency_key,updated_at,created_at) values(1,1,'stars','awaiting_confirmation',100,'d',800,0,800,"
                "'KZT','k','2026-01-01','2026-01-01')")
    con.execute("insert into payments(id,order_id,provider,external_id,amount,currency,status,created_at) "
                "values(1,1,'manual','M1',800,'KZT','pending','2026-01-01')")
    con.commit()
    gifts_before = con.execute("select count(*) from gifts").fetchone()
    con.close()
    assert upgrade_to_head(url) is not None
    con = sqlite3.connect(db)
    assert con.execute("select id,status from orders").fetchall() == [(1, "awaiting_confirmation")]
    assert con.execute("select id,status from payments").fetchall() == [(1, "pending")]
    assert con.execute("select count(*) from gifts").fetchone() == gifts_before
    assert con.execute("select count(*) from payment_receipts").fetchone() == (0,)
    con.close()
