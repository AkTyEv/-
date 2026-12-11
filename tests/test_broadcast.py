"""«📢 Рассылка»: admin-only broadcasts with preview, confirmation, progress, stats and history."""
from __future__ import annotations

import asyncio

import pytest
from aiogram.methods import EditMessageText, SendMessage, SendPhoto, SendVideo
from sqlalchemy import func, select

from database.models import Broadcast, BroadcastStatus, User
from services import broadcasts as bmod
from services.bans import BanService

from .conftest import ADMIN_ID, OTHER_ID, USER_ID

A = dict(uid=ADMIN_ID, username="admin")
USERS = [USER_ID, OTHER_ID, 4001, 4002, 4003]


@pytest.fixture(autouse=True)
def fast(monkeypatch):
    monkeypatch.setattr(bmod, "SEND_INTERVAL", 0)


async def register(harness, ids=USERS):
    for uid in ids:
        await harness.message("/start", uid=uid, username=f"u{uid}")
    await harness.message("/start", **A)


def delivered(harness, uid: int) -> list:
    return [r for r in harness.mock.requests if isinstance(r, (SendMessage, SendPhoto, SendVideo))
            and int(r.chat_id) == uid and (getattr(r, "text", None) or getattr(r, "caption", None) or "").startswith("📣")]


async def run_broadcast(harness, text="📣 Скидка 10% на Stars до пятницы!"):
    await harness.click("a:broadcast:0:0", **A)
    await harness.message(text, **A)
    await harness.click(harness.button("✅ Начать рассылку"), **A)
    await harness.dp["broadcasts"].wait()


async def last_broadcast(sessionmaker) -> Broadcast:
    async with sessionmaker() as s:
        return await s.scalar(select(Broadcast).order_by(Broadcast.id.desc()))


# ---------------- access ----------------
async def test_only_admins(harness, sessionmaker):
    await register(harness)
    for data in ["a:broadcast:0:0", "bc:start:0", "bc:history:0", "bc:stop:1", "bc:cancel:0"]:
        await harness.click(data)
        assert harness.mock.alerts()[-1].startswith("Кнопка устарела"), data
    await harness.message("📣 спам всем")                          # a buyer's text is never broadcast
    async with sessionmaker() as s:
        assert await s.scalar(select(func.count(Broadcast.id))) == 0
    assert all(delivered(harness, uid) == [] for uid in USERS)


# ---------------- happy path ----------------
async def test_text_broadcast_preview_confirm_stats_history(harness, sessionmaker):
    await register(harness)
    await harness.click("a:broadcast:0:0", **A)
    assert "Отправьте сообщение для рассылки" in harness.mock.last_text()
    await harness.message("📣 <b>Новинка</b>: Telegram-подарки!", **A)
    texts = harness.mock.texts()
    assert any("Предпросмотр" in t for t in texts[-3:])
    assert "Telegram-подарки" in texts[-2]                         # the preview copy itself
    assert f"Получателей: <b>{len(USERS) + 1}</b>" in texts[-1]    # users + the admin
    assert list(harness.buttons()) == ["✅ Начать рассылку", "❌ Отменить"]
    assert all(delivered(harness, uid) == [] for uid in USERS)     # nothing sent before confirmation
    await harness.click(harness.button("✅ Начать рассылку"), **A)
    await harness.dp["broadcasts"].wait()
    for uid in USERS:
        msgs = delivered(harness, uid)
        assert len(msgs) == 1 and "Telegram-подарки" in msgs[0].text, uid
    final = [t for t in harness.mock.sent_to(ADMIN_ID) if "Рассылка завершена" in t][-1]
    for part in ["Всего получателей: <b>6</b>", "Успешно отправлено: <b>6</b>", "Не удалось отправить: <b>0</b>",
                 "Заблокировали бота: <b>0</b>"]:
        assert part in final, part
    assert any(isinstance(r, EditMessageText) and "Идёт рассылка" in r.text for r in harness.mock.requests)  # progress
    b = await last_broadcast(sessionmaker)
    assert (b.status, b.kind, b.total, b.sent, b.failed, b.blocked, b.admin_id) == \
           (BroadcastStatus.COMPLETED, "text", 6, 6, 0, 0, ADMIN_ID)
    assert "Telegram-подарки" in b.text and b.finished_at is not None
    await harness.click("bc:history:0", **A)
    assert f"#{b.id}" in harness.mock.last_text() and "завершена" in harness.mock.last_text()


async def test_photo_and_video_broadcasts(harness, sessionmaker):
    await register(harness, [USER_ID])
    await harness.click("a:broadcast:0:0", **A)
    pid = await harness.photo(caption="📣 Фото-акция", **A)
    await harness.click(harness.button("✅ Начать рассылку"), **A)
    await harness.dp["broadcasts"].wait()
    sent = [r for r in harness.mock.requests if isinstance(r, SendPhoto) and int(r.chat_id) == USER_ID]
    assert len(sent) == 1 and sent[0].photo == pid and sent[0].caption == "📣 Фото-акция"
    await harness.click("a:broadcast:0:0", **A)
    vid = await harness.video(caption="📣 Видео-обзор", **A)
    await harness.click(harness.button("✅ Начать рассылку"), **A)
    await harness.dp["broadcasts"].wait()
    sent = [r for r in harness.mock.requests if isinstance(r, SendVideo) and int(r.chat_id) == USER_ID]
    assert len(sent) == 1 and sent[0].video == vid
    async with sessionmaker() as s:
        kinds = [b.kind for b in await s.scalars(select(Broadcast).order_by(Broadcast.id))]
    assert kinds == ["photo", "video"]


# ---------------- cancel / repeated clicks ----------------
async def test_cancel_sends_nothing(harness, sessionmaker):
    await register(harness)
    await harness.click("a:broadcast:0:0", **A)
    await harness.message("📣 не отправлять", **A)
    await harness.click(harness.button("❌ Отменить"), **A)
    assert "отменена" in harness.mock.last_text()
    await harness.click("bc:start:0", **A)                           # stale confirm after cancel
    assert "уже запущена или отменена" in harness.mock.alerts()[-1]
    async with sessionmaker() as s:
        assert await s.scalar(select(func.count(Broadcast.id))) == 0
    assert all(delivered(harness, uid) == [] for uid in USERS)


async def test_double_confirm_starts_once(harness, sessionmaker):
    await register(harness)
    await harness.click("a:broadcast:0:0", **A)
    await harness.message("📣 один раз", **A)
    btn = harness.button("✅ Начать рассылку")
    await harness.click(btn, **A)
    await harness.click(btn, **A)
    await harness.dp["broadcasts"].wait()
    async with sessionmaker() as s:
        assert await s.scalar(select(func.count(Broadcast.id))) == 1
    assert all(len(delivered(harness, uid)) == 1 for uid in USERS)


# ---------------- validation ----------------
async def test_unsupported_and_invalid_content(harness, sessionmaker):
    await register(harness, [USER_ID])
    await harness.click("a:broadcast:0:0", **A)
    await harness.document("application/pdf", "price.pdf", **A)
    assert "Поддерживаются только текст" in harness.mock.last_text()
    await harness.message("📣 " + "x" * 4100, **A)
    assert "слишком длинный" in harness.mock.last_text()
    await harness.photo(caption="📣 " + "y" * 1100, **A)
    assert "слишком длинная" in harness.mock.last_text()
    async with sessionmaker() as s:
        assert await s.scalar(select(func.count(Broadcast.id))) == 0


# ---------------- errors: blocked, failed, flood wait ----------------
async def test_blocked_failed_and_flood_wait(harness, sessionmaker):
    await register(harness)
    harness.mock.forbidden_chats.add(4001)          # blocked the bot
    harness.mock.broken_chats.add(4002)             # some other API error
    harness.mock.flood[4003] = 2                    # two FloodWaits, then success
    await run_broadcast(harness)
    assert delivered(harness, USER_ID) and delivered(harness, OTHER_ID)
    assert len([r for r in harness.mock.requests if isinstance(r, SendMessage) and int(r.chat_id) == 4003
                and r.text.startswith("📣")]) == 3   # 2 retried attempts + 1 success, still one delivery
    b = await last_broadcast(sessionmaker)
    assert (b.status, b.total, b.sent, b.failed, b.blocked) == (BroadcastStatus.COMPLETED, 6, 4, 1, 1)
    final = [t for t in harness.mock.sent_to(ADMIN_ID) if "Рассылка завершена" in t][-1]
    assert "Успешно отправлено: <b>4</b>" in final and "Не удалось отправить: <b>1</b>" in final
    assert "Заблокировали бота: <b>1</b>" in final


async def test_flood_wait_retries_limited(harness, sessionmaker):
    await register(harness, [USER_ID])
    harness.mock.flood[USER_ID] = 99                # never succeeds
    await run_broadcast(harness)
    b = await last_broadcast(sessionmaker)
    assert (b.sent, b.failed) == (1, 1)              # the admin got it, the flooded user counted as failed
    attempts = [r for r in harness.mock.requests if isinstance(r, SendMessage) and int(r.chat_id) == USER_ID
                and r.text.startswith("📣")]
    assert len(attempts) == bmod.MAX_RETRY_AFTER + 1


# ---------------- concurrency / stop / restart ----------------
async def test_only_one_broadcast_at_a_time(harness, sessionmaker, monkeypatch):
    monkeypatch.setattr(bmod, "SEND_INTERVAL", 0.05)
    await register(harness)
    await harness.click("a:broadcast:0:0", **A)
    await harness.message("📣 первая", **A)
    await harness.click(harness.button("✅ Начать рассылку"), **A)
    assert harness.dp["broadcasts"].busy
    await harness.click("a:broadcast:0:0", **A)                     # section shows the running one
    assert "Сейчас идёт рассылка" in harness.mock.last_text()
    with pytest.raises(bmod.BroadcastError, match="уже идёт"):       # direct second start refused
        await harness.dp["broadcasts"].start(ADMIN_ID, bmod.Content("text", "📣 вторая"))
    await harness.message("/start", uid=4001, username="u4001")     # the shop keeps working meanwhile
    assert harness.dp["broadcasts"].busy and "Добро пожаловать" in harness.mock.last_text()
    await harness.dp["broadcasts"].wait()
    async with sessionmaker() as s:
        assert await s.scalar(select(func.count(Broadcast.id))) == 1


async def test_db_guard_against_parallel_running(harness, sessionmaker):
    await register(harness, [USER_ID])
    async with sessionmaker() as s:                 # e.g. another process already broadcasting
        s.add(Broadcast(admin_id=ADMIN_ID, kind="text", text="x", status=BroadcastStatus.RUNNING, total=1))
        await s.commit()
    with pytest.raises(bmod.BroadcastError, match="уже идёт"):
        await harness.dp["broadcasts"].start(ADMIN_ID, bmod.Content("text", "📣 вторая"))
    assert await bmod.mark_interrupted(sessionmaker) == 1               # what main.py does on start
    assert (await last_broadcast(sessionmaker)).status == BroadcastStatus.INTERRUPTED
    bid, total = await harness.dp["broadcasts"].start(ADMIN_ID, bmod.Content("text", "📣 после рестарта"))
    await harness.dp["broadcasts"].wait()
    assert (await last_broadcast(sessionmaker)).status == BroadcastStatus.COMPLETED


async def test_stop_running_broadcast(harness, sessionmaker, monkeypatch):
    monkeypatch.setattr(bmod, "SEND_INTERVAL", 0.05)
    await register(harness)
    await harness.click("a:broadcast:0:0", **A)
    await harness.message("📣 стоп-тест", **A)
    await harness.click(harness.button("✅ Начать рассылку"), **A)
    bid = harness.dp["broadcasts"].current_id
    await asyncio.sleep(0.07)
    await harness.click(f"bc:stop:{bid}", **A)
    await harness.click(f"bc:stop:{bid}", uid=USER_ID)               # non-admin can't stop
    await harness.dp["broadcasts"].wait()
    b = await last_broadcast(sessionmaker)
    assert b.status == BroadcastStatus.CANCELLED and b.sent < b.total
    assert any("Рассылка остановлена" in t for t in harness.mock.sent_to(ADMIN_ID))
    await harness.click(f"bc:stop:{bid}", **A)
    assert "уже завершена" in harness.mock.alerts()[-1]


# ---------------- recipients ----------------
async def test_recipients_from_users_table(harness, sessionmaker):
    await register(harness)
    async with sessionmaker() as s:
        before = [(u.id, u.telegram_id) for u in await s.scalars(select(User).order_by(User.id))]
        await BanService(s).ban(4002, "спам", "forever", ADMIN_ID, [ADMIN_ID])
        await s.commit()
    await run_broadcast(harness)
    assert delivered(harness, 4002) == []                             # banned users are skipped
    b = await last_broadcast(sessionmaker)
    assert b.total == 5
    async with sessionmaker() as s:                                   # users untouched, no duplicates
        after = [(u.id, u.telegram_id) for u in await s.scalars(select(User).order_by(User.id))]
        assert after == before
        assert await s.scalar(select(func.count(func.distinct(User.telegram_id)))) == len(after)
    assert all(len(delivered(harness, uid)) <= 1 for uid in USERS)


def test_migration_only_adds_broadcasts_table(tmp_path):
    import sqlite3

    from alembic import command

    from database.migrate import alembic_config, upgrade_to_head
    db = tmp_path / "m.db"
    url = f"sqlite+aiosqlite:///{db}"
    command.upgrade(alembic_config(url), "0008")
    con = sqlite3.connect(db)
    con.execute("insert into users(id,telegram_id,username,is_banned,last_seen_at,created_at) "
                "values(7,555,'buyer',0,'2026-01-01','2026-01-01')")
    con.commit()
    con.close()
    assert upgrade_to_head(url) is not None
    con = sqlite3.connect(db)
    assert con.execute("select id,telegram_id,username from users").fetchall() == [(7, 555, "buyer")]
    assert con.execute("select count(*) from broadcasts").fetchone() == (0,)
    con.close()
