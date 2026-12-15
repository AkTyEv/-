"""«₿ Криптовалюта»: manual USDT / GRAM purchase requests and the admin section «₿ Криптозаявки»."""
from __future__ import annotations

import base64
import hashlib
from decimal import Decimal

import pytest
from sqlalchemy import func, select

from database.models import CryptoRequest, CryptoRequestStatus as St, Log
from services import crypto
from services.bans import BanService
from utils.crypto_address import crc16_xmodem, is_valid_address, is_valid_ton, is_valid_tron

from .conftest import ADMIN_ID, OTHER_ID, USER_ID

A = dict(uid=ADMIN_ID, username="admin")
O = dict(uid=OTHER_ID, username="other")
_B58 = "123456789ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz"


def ton_address(seed: int = 1, flag: int = 0x11) -> str:
    """A syntactically valid mainnet TON address generated for tests (not a real wallet)."""
    body = bytes([flag, 0x00]) + hashlib.sha256(f"ton{seed}".encode()).digest()
    return base64.urlsafe_b64encode(body + crc16_xmodem(body).to_bytes(2, "big")).decode()


def tron_address(seed: int = 1) -> str:
    payload = b"\x41" + hashlib.sha256(f"tron{seed}".encode()).digest()[:20]
    raw = payload + hashlib.sha256(hashlib.sha256(payload).digest()).digest()[:4]
    n, out = int.from_bytes(raw, "big"), ""
    while n:
        n, r = divmod(n, 58)
        out = _B58[r] + out
    return out


TON, TRON = ton_address(), tron_address()


async def fill(harness, currency="USDT", network="TON", platform="xrocket", address=None, amount="25",
               comment=None, uid=USER_ID, username="buyer_one", confirm=True):
    u = dict(uid=uid, username=username)
    await harness.message("/start", **u)
    await harness.click("m:crypto", **u)
    await harness.click(f"cr:cur:{currency}", **u)
    if currency == "USDT":
        await harness.click(f"cr:net:{network}", **u)
    await harness.click(f"cr:plat:{platform}", **u)
    await harness.message(address or (TON if network == "TON" else TRON), **u)
    await harness.message(amount, **u)
    if comment is None:
        await harness.click(f"cr:comment:{currency}", **u)
    else:
        await harness.message(comment, **u)
    if confirm:
        await harness.click("cr:confirm:", **u)


async def requests(sessionmaker) -> list[CryptoRequest]:
    async with sessionmaker() as s:
        return list(await s.scalars(select(CryptoRequest).order_by(CryptoRequest.id)))


# ---------------- address validation ----------------
def test_address_validators():
    assert is_valid_tron("TR7NHqjeKQxGTCi8q8ZY4pL8otSzgjLj6t")             # public USDT contract address
    assert not is_valid_tron("TR7NHqjeKQxGTCi8q8ZY4pL8otSzgjLj6u")         # one char changed
    assert is_valid_ton("EQCD39VS5jcptHL8vMjEXrzGaRcCVYto7HUn4bpAOg8xqB2N")  # address from TON docs
    assert not is_valid_ton("EQCD39VS5jcptHL8vMjEXrzGaRcCVYto7HUn4bpAOg8xqB2M")
    assert is_valid_ton("0:" + "ab" * 32) and is_valid_ton("-1:" + "CD" * 32)
    assert is_valid_ton(TON) and is_valid_ton(ton_address(2, 0x51)) and is_valid_tron(TRON)
    assert not is_valid_ton(ton_address(3, 0x91))                          # testnet address refused
    for bad in ["", "   ", "hello", TRON, "0x" + "ab" * 20, "seed word " * 12]:
        assert not is_valid_address("TON", bad), bad
    for bad in ["", TON, "T123", "0x" + "ab" * 20]:
        assert not is_valid_address("TRC20", bad), bad


def test_compatibility_matrix():
    assert set(crypto.COMPATIBILITY["USDT"]) == {"TON", "TRC20"}
    assert "tonkeeper" not in crypto.COMPATIBILITY["USDT"]["TRC20"]          # Tonkeeper has no TRON
    assert crypto.COMPATIBILITY["GRAM"] == {"TON": ("xrocket", "tonkeeper")}


# ---------------- create ----------------
async def test_create_usdt_request_full_flow(harness, sessionmaker):
    await harness.message("/start")
    await harness.click(harness.button("🛍 Магазин"))
    await harness.click(harness.button("₿ Криптовалюта"))
    assert "seed-фразы" in harness.mock.last_text()
    await harness.click(harness.button("💵 USDT"))
    assert set(harness.buttons()) >= {"TON", "TRON (TRC20)"}
    await harness.click(harness.button("TRON (TRC20)"))
    assert set(harness.buttons()) == {"xRocket", "CryptoBot", "❌ Отменить"}   # no Tonkeeper on TRC20
    await harness.click(harness.button("CryptoBot"))
    assert "📥 Укажите адрес кошелька, на который необходимо отправить криптовалюту." in harness.mock.last_text()
    assert "Внимательно проверьте адрес и сеть." in harness.mock.last_text()
    for bad in ["   ", TON, "TR7NHqjeKQxGTCi8q8ZY4pL8otSzgjLj6u"]:              # empty / wrong network / bad checksum
        await harness.message(bad)
        assert harness.mock.last_text().startswith("❌"), bad
    await harness.message(TRON)
    for bad in ["0", "-5", "abc", "1.1234567", "2000000"]:
        await harness.message(bad)
        assert harness.mock.last_text().startswith("❌"), bad
    await harness.message("25,5")
    await harness.message("Покупка USDT")
    preview = harness.mock.last_text()
    for part in ["Валюта: <b>USDT</b>", "Количество: <b>25.5 USDT</b>", "Сеть: <b>TRON (TRC20)</b>",
                 "Площадка: <b>CryptoBot</b>", f"Адрес получения: <code>{TRON}</code>", "Комментарий: Покупка USDT"]:
        assert part in preview, part
    assert list(harness.buttons()) == ["✅ Подтвердить заявку", "✏️ Изменить данные", "❌ Отменить"]
    assert await requests(sessionmaker) == []                                  # nothing before confirmation
    btn = harness.button("✅ Подтвердить заявку")
    await harness.click(btn)
    await harness.click(btn)                                                   # double tap
    assert "уже отправлена" in harness.mock.alerts()[-1]
    reqs = await requests(sessionmaker)
    assert len(reqs) == 1
    r = reqs[0]
    assert (r.currency, r.network, r.platform, r.amount, r.address, r.comment, r.status, r.telegram_id, r.username) == \
           ("USDT", "TRC20", "cryptobot", Decimal("25.5"), TRON, "Покупка USDT", St.PENDING, USER_ID, "buyer_one")
    assert r.created_at is not None
    created = [t for t in harness.mock.texts() if f"Заявка #{r.id} создана" in t]
    assert len(created) == 1 and "Ожидает обработки" in created[0]
    note = [t for t in harness.mock.sent_to(ADMIN_ID) if "Новая криптозаявка" in t]
    assert len(note) == 1
    for part in [f"#{r.id}", f"Telegram ID: <code>{USER_ID}</code>", "Username: @buyer_one", "Валюта: <b>USDT</b>",
                 "25.5 USDT", "Площадка: <b>CryptoBot</b>", "TRON (TRC20)", f"<code>{TRON}</code>",
                 "Комментарий: Покупка USDT", "Дата создания:"]:
        assert part in note[0], part
    send = [x for x in harness.mock.requests if type(x).__name__ == "SendMessage" and int(x.chat_id) == ADMIN_ID
            and "Новая криптозаявка" in x.text][0]
    buttons = [b for row in send.reply_markup.inline_keyboard for b in row]
    assert [b.text for b in buttons] == ["✅ Принять заявку", "❌ Отклонить заявку", "💬 Связаться с покупателем",
                                         "📋 Скопировать адрес"]
    assert buttons[-1].copy_text.text == TRON


async def test_gram_is_ton_only_and_platform_compatibility(harness, sessionmaker):
    await harness.message("/start")
    await harness.click("m:crypto")
    await harness.click("cr:cur:GRAM")                                         # no network choice: TON
    assert "сеть <b>TON</b>" in harness.mock.last_text()
    assert set(harness.buttons()) == {"xRocket", "Tonkeeper", "❌ Отменить"}
    await harness.click("cr:plat:cryptobot")                                   # forged, not supported for GRAM
    assert "недоступна" in harness.mock.alerts()[-1]
    await harness.click("cr:plat:tonkeeper")
    await harness.message(TRON)                                                # TRON address for GRAM → refused
    assert harness.mock.last_text().startswith("❌")
    await harness.message(TON)
    await harness.message("1000.123456789")
    await harness.click("cr:comment:GRAM")
    await harness.click("cr:confirm:")
    (r,) = await requests(sessionmaker)
    assert (r.currency, r.network, r.platform, r.amount, r.comment) == \
           ("GRAM", "TON", "tonkeeper", Decimal("1000.123456789"), "Покупка GRAM")


async def test_service_rejects_bad_drafts(session, settings):
    from database.repositories import UserRepository
    user, _ = await UserRepository(session).upsert(USER_ID, "b", "B")
    cases = [crypto.Draft("BTC", "TON", "xrocket", TON, Decimal("1"), "x"),
             crypto.Draft("USDT", "TRC20", "tonkeeper", TRON, Decimal("1"), "x"),
             crypto.Draft("GRAM", "TON", "cryptobot", TON, Decimal("1"), "x"),
             crypto.Draft("USDT", "TON", "xrocket", "", Decimal("1"), "x"),
             crypto.Draft("USDT", "TON", "xrocket", TRON, Decimal("1"), "x"),
             crypto.Draft("USDT", "TON", "xrocket", TON, Decimal("0"), "x"),
             crypto.Draft("USDT", "TON", "xrocket", TON, Decimal("1"), "  ")]
    for i, d in enumerate(cases):
        with pytest.raises(crypto.CryptoError):
            await crypto.create(session, user, d, f"k{i}")
    assert await session.scalar(select(func.count(CryptoRequest.id))) == 0


# ---------------- edit / cancel ----------------
async def test_edit_and_cancel(harness, sessionmaker):
    await fill(harness, amount="10", confirm=False)
    await harness.click("cr:edit:")
    await harness.click("cr:editf:amount")
    await harness.message("12")
    assert "Количество: <b>12 USDT</b>" in harness.mock.last_text()
    await harness.click("cr:edit:")
    await harness.click("cr:editf:comment")
    await harness.message("Для подарка другу")
    assert "Комментарий: Для подарка другу" in harness.mock.last_text()
    await harness.click("cr:edit:")
    await harness.click("cr:editf:route")                                     # change currency → new address
    await harness.click("cr:cur:USDT")
    await harness.click("cr:net:TRC20")
    await harness.click("cr:plat:xrocket")
    await harness.message(TRON)
    text = harness.mock.last_text()
    assert "TRON (TRC20)" in text and TRON in text and "12 USDT" in text and "Для подарка другу" in text
    await harness.click(harness.button("❌ Отменить"))
    assert "Заявка отменена" in harness.mock.last_text()
    await harness.click("cr:confirm:")
    assert "уже отправлена или устарела" in harness.mock.alerts()[-1]
    assert await requests(sessionmaker) == []


async def test_route_change_revalidates_amount(harness, sessionmaker):
    await fill(harness, currency="GRAM", platform="xrocket", amount="1.123456789", confirm=False)
    await harness.click("cr:edit:")
    await harness.click("cr:editf:route")
    await harness.click("cr:cur:USDT")                                         # USDT allows only 6 decimals
    await harness.click("cr:net:TON")
    await harness.click("cr:plat:tonkeeper")
    await harness.message(TON)
    assert "Укажите количество USDT" in harness.mock.last_text()


# ---------------- statuses / admin ----------------
async def test_status_flow_and_buyer_notifications(harness, sessionmaker):
    await fill(harness)
    (r,) = await requests(sessionmaker)
    await harness.click(f"acr:complete:{r.id}:new:0", **A)                    # can't complete before accepting
    assert "нельзя изменить" in harness.mock.alerts()[-1]
    await harness.click(f"acr:accept:{r.id}:new:0", **A)
    await harness.click(f"acr:accept:{r.id}:new:0", **A)                      # duplicate
    assert "уже обработана" in harness.mock.alerts()[-1]
    await harness.click(f"acr:complete:{r.id}:work:0", **A)
    await harness.click(f"acr:reject:{r.id}:work:0", **A)                     # final status can't change
    assert "уже обработана" in harness.mock.alerts()[-1]
    (r,) = await requests(sessionmaker)
    assert r.status == St.COMPLETED and r.admin_id == ADMIN_ID
    to_buyer = harness.mock.sent_to(USER_ID)
    assert sum(f"Заявка #{r.id} принята" in t for t in to_buyer) == 1
    assert sum(f"Заявка #{r.id} выполнена" in t for t in to_buyer) == 1
    async with sessionmaker() as s:
        actions = [l.action for l in await s.scalars(select(Log).where(Log.action.like("crypto_request_%"))
                                                       .order_by(Log.id))]
    assert actions == ["crypto_request_created", "crypto_request_accepted", "crypto_request_completed"]


async def test_reject_notifies_buyer(harness, sessionmaker):
    await fill(harness)
    (r,) = await requests(sessionmaker)
    await harness.click(f"acr:reject:{r.id}:new:0", **A)
    assert any(f"Заявка #{r.id} отклонена" in t for t in harness.mock.sent_to(USER_ID))
    assert (await requests(sessionmaker))[0].status == St.REJECTED


async def test_accept_refused_for_corrupted_address(harness, sessionmaker):
    await fill(harness)
    async with sessionmaker() as s:                                            # e.g. damaged row
        (await s.scalar(select(CryptoRequest))).address = "  "
        await s.commit()
    (r,) = await requests(sessionmaker)
    await harness.click(f"acr:accept:{r.id}:new:0", **A)
    assert "нельзя принять" in harness.mock.alerts()[-1]
    assert (await requests(sessionmaker))[0].status == St.PENDING


async def test_admin_section_tabs_and_card(harness, sessionmaker):
    await fill(harness)
    await fill(harness, currency="GRAM", platform="tonkeeper", uid=OTHER_ID, username="other")
    r1, r2 = await requests(sessionmaker)
    await harness.click(f"acr:accept:{r2.id}:new:0", **A)
    await harness.message("/admin", **A)
    await harness.click(harness.button("₿ Криптозаявки"), **A)
    rows = list(harness.buttons())
    assert "• 🕓 Новые (1)" in rows and "✅ В работе (1)" in rows and "📁 Обработанные (0)" in rows
    assert any(r.startswith(f"#{r1.id} ·") for r in rows) and not any(r.startswith(f"#{r2.id} ·") for r in rows)
    await harness.click(f"acr:list:0:work:0", **A)
    assert any(r.startswith(f"#{r2.id} ·") for r in harness.buttons())
    await harness.click(f"acr:view:{r1.id}:new:0", **A)
    card = harness.mock.last_text()
    assert "Комментарий: Покупка USDT" in card and TON in card and "Ожидает обработки" in card


async def test_contact_buyer(harness, sessionmaker):
    await fill(harness)
    (r,) = await requests(sessionmaker)
    await harness.click(f"acr:accept:{r.id}:new:0", **A)
    await harness.click(f"acr:contact:{r.id}:new:0", **A)
    await harness.message("Здравствуйте! Отправим USDT в течение часа.", **A)
    msgs = [t for t in harness.mock.sent_to(USER_ID) if "Сообщение администратора" in t]
    assert len(msgs) == 1 and "Отправим USDT" in msgs[0] and f"#{r.id}" in msgs[0]
    assert "отправлено покупателю" in harness.mock.last_text()
    await harness.click(f"acr:complete:{r.id}:work:0", **A)
    await harness.click(f"acr:contact:{r.id}:new:0", **A)                     # closed request
    assert "уже закрыта" in harness.mock.alerts()[-1]


async def test_admin_only(harness, sessionmaker):
    await fill(harness)
    (r,) = await requests(sessionmaker)
    for data in ["a:crypto:0:0", f"acr:list:0:new:0", f"acr:view:{r.id}:new:0", f"acr:accept:{r.id}:new:0",
                 f"acr:reject:{r.id}:new:0", f"acr:complete:{r.id}:new:0", f"acr:contact:{r.id}:new:0"]:
        await harness.click(data)                                              # the buyer himself
        assert harness.mock.alerts()[-1].startswith("Кнопка устарела"), data
        await harness.click(data, **O)
        assert harness.mock.alerts()[-1].startswith("Кнопка устарела"), data
    assert (await requests(sessionmaker))[0].status == St.PENDING


# ---------------- limits / bans ----------------
async def test_active_requests_limit_and_ban(harness, sessionmaker, settings):
    for _ in range(crypto.MAX_ACTIVE_PER_USER):
        await fill(harness)
    await fill(harness)
    assert any("несколько заявок в работе" in t for t in harness.mock.texts()[-2:])
    assert len(await requests(sessionmaker)) == crypto.MAX_ACTIVE_PER_USER
    async with sessionmaker() as s:
        await BanService(s).ban(OTHER_ID, "спам", "forever", ADMIN_ID, [ADMIN_ID])
        await s.commit()
    await harness.message("/start", **O)
    await harness.click("m:crypto", **O)
    assert "ограничен" in harness.mock.alerts()[-1]
    async with sessionmaker() as s:
        from database.repositories import UserRepository
        other = await UserRepository(s).get_by_tg(OTHER_ID)
        with pytest.raises(crypto.CryptoError, match="ограничен"):
            await crypto.create(s, other, crypto.Draft("USDT", "TON", "xrocket", TON, Decimal("1"), "x"), "kb")


# ---------------- migration ----------------
def test_migration_only_adds_crypto_table(tmp_path):
    import sqlite3

    from alembic import command

    from database.migrate import alembic_config, upgrade_to_head
    db = tmp_path / "m.db"
    url = f"sqlite+aiosqlite:///{db}"
    command.upgrade(alembic_config(url), "0009")
    con = sqlite3.connect(db)
    con.execute("insert into users(id,telegram_id,is_banned,last_seen_at,created_at) values(1,5,0,'2026-01-01','2026-01-01')")
    con.commit()
    con.close()
    assert upgrade_to_head(url) is not None
    con = sqlite3.connect(db)
    assert con.execute("select id,telegram_id from users").fetchall() == [(1, 5)]
    assert con.execute("select count(*) from crypto_requests").fetchone() == (0,)
    con.close()


async def test_service_idempotency(session):
    from database.repositories import UserRepository
    user, _ = await UserRepository(session).upsert(USER_ID, "b", "B")
    d = crypto.Draft("USDT", "TON", "xrocket", TON, Decimal("5"), "Покупка USDT")
    r1, created1 = await crypto.create(session, user, d, "same-key")
    r2, created2 = await crypto.create(session, user, d, "same-key")
    assert created1 and not created2 and r1.id == r2.id
    assert await session.scalar(select(func.count(CryptoRequest.id))) == 1
