"""Admin broadcasts to bot users.

* Recipients: distinct Telegram IDs from the existing `users` table (everyone who has ever started the bot),
  excluding banned users. The list never leaves the bot and is never shown to buyers.
* One broadcast at a time: a partial unique index allows a single RUNNING row; the in-process registry
  additionally refuses a second start.
* Sending runs in a background asyncio task with its own DB sessions, so the shop keeps working.
  ~25 messages/s; Telegram FloodWait (RetryAfter) is honoured and the same recipient is retried.
* Each recipient gets the message at most once per broadcast: the list is de-duplicated, and a broadcast
  interrupted by a restart is never resumed automatically (it is marked INTERRUPTED).
"""
from __future__ import annotations

import asyncio
import logging
import time
from dataclasses import dataclass, field
from typing import Awaitable, Callable

from aiogram import Bot
from aiogram.exceptions import TelegramAPIError, TelegramForbiddenError, TelegramRetryAfter
from sqlalchemy import func, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from database.models import Broadcast, BroadcastStatus, User, utcnow
from database.repositories import LogRepository

log = logging.getLogger(__name__)
SEND_INTERVAL = 0.04            # ≈ 25 messages per second, under Telegram's ~30/s bot limit
MAX_RETRY_AFTER = 3             # FloodWait retries for one recipient
MAX_TEXT, MAX_CAPTION = 4096, 1024
KINDS = ("text", "photo", "video")


class BroadcastError(Exception):
    """User-facing error."""


@dataclass
class Content:
    kind: str                   # text | photo | video
    text: str = ""              # HTML (message text or caption)
    file_id: str | None = None

    def validate(self) -> None:
        if self.kind not in KINDS:
            raise BroadcastError("Можно отправить текст, фотографию с подписью или видео.")
        if self.kind == "text":
            if not self.text.strip():
                raise BroadcastError("Текст рассылки пустой.")
            if len(self.text) > MAX_TEXT:
                raise BroadcastError(f"Текст слишком длинный (максимум {MAX_TEXT} символов).")
        else:
            if not self.file_id:
                raise BroadcastError("Не удалось прочитать файл.")
            if len(self.text) > MAX_CAPTION:
                raise BroadcastError(f"Подпись слишком длинная (максимум {MAX_CAPTION} символов).")


@dataclass
class Stats:
    total: int
    sent: int = 0
    failed: int = 0
    blocked: int = 0
    done: int = 0
    status: BroadcastStatus = BroadcastStatus.RUNNING
    seen: set[int] = field(default_factory=set)


async def recipients(session: AsyncSession) -> list[int]:
    """Distinct Telegram IDs of everyone who started the bot, except banned users.
    (A future marketing opt-out flag must be applied here.)"""
    rows = await session.scalars(select(User.telegram_id).where(User.is_banned.is_(False))
                                 .group_by(User.telegram_id).order_by(func.min(User.id)))
    return list(dict.fromkeys(rows))


async def history(session: AsyncSession, limit: int = 10) -> list[Broadcast]:
    return list(await session.scalars(select(Broadcast).order_by(Broadcast.id.desc()).limit(limit)))


async def mark_interrupted(sessionmaker: async_sessionmaker[AsyncSession]) -> int:
    """Called on bot start: a RUNNING broadcast from a previous process can't still be running."""
    async with sessionmaker() as s:
        res = await s.execute(update(Broadcast).where(Broadcast.status == BroadcastStatus.RUNNING)
                              .values(status=BroadcastStatus.INTERRUPTED, finished_at=utcnow()))
        await s.commit()
        return res.rowcount


async def send_content(bot: Bot, chat_id: int, c: Content, reply_markup=None) -> None:
    if c.kind == "photo":
        await bot.send_photo(chat_id, c.file_id, caption=c.text or None, reply_markup=reply_markup)
    elif c.kind == "video":
        await bot.send_video(chat_id, c.file_id, caption=c.text or None, reply_markup=reply_markup)
    else:
        await bot.send_message(chat_id, c.text, reply_markup=reply_markup, disable_web_page_preview=True)


ProgressCb = Callable[[Stats], Awaitable[None]]


class BroadcastManager:
    """Runs at most one broadcast at a time in the background."""

    def __init__(self, sessionmaker: async_sessionmaker[AsyncSession], bot: Bot):
        self.sessionmaker, self.bot = sessionmaker, bot
        self.task: asyncio.Task | None = None
        self.current_id: int | None = None
        self._stop = asyncio.Event()

    @property
    def busy(self) -> bool:
        return self.task is not None and not self.task.done()

    async def start(self, admin_id: int, content: Content, progress: ProgressCb | None = None,
                    finished: ProgressCb | None = None) -> tuple[int, int]:
        """Create the history row and start sending. Returns (broadcast_id, recipients)."""
        content.validate()
        if self.busy:
            raise BroadcastError("Рассылка уже идёт. Дождитесь окончания или остановите её.")
        async with self.sessionmaker() as s:
            ids = await recipients(s)
            row = Broadcast(admin_id=admin_id, kind=content.kind, text=content.text, file_id=content.file_id,
                            status=BroadcastStatus.RUNNING, total=len(ids))
            try:
                async with s.begin_nested():
                    s.add(row)
                    await s.flush()
            except IntegrityError:
                raise BroadcastError("Рассылка уже идёт. Дождитесь окончания или остановите её.") from None
            await LogRepository(s).add("broadcast_started", admin_id,
                                       f"broadcast={row.id} kind={content.kind} recipients={len(ids)}")
            await s.commit()
            bid = row.id
        self._stop = asyncio.Event()
        self.current_id = bid
        self.task = asyncio.create_task(self._run(bid, content, ids, progress, finished))
        return bid, len(ids)

    def stop(self, broadcast_id: int) -> bool:
        if self.busy and self.current_id == broadcast_id and not self._stop.is_set():
            self._stop.set()
            return True
        return False

    async def wait(self) -> None:
        if self.task is not None:
            await asyncio.gather(self.task, return_exceptions=True)

    async def _send_one(self, chat_id: int, content: Content) -> str:
        for _ in range(MAX_RETRY_AFTER + 1):
            try:
                await send_content(self.bot, chat_id, content)
                return "sent"
            except TelegramRetryAfter as e:                    # FloodWait: wait and retry the SAME user
                log.warning("broadcast flood wait %ss", e.retry_after)
                await asyncio.sleep(e.retry_after)
            except TelegramForbiddenError:                     # user blocked the bot / deactivated
                return "blocked"
            except TelegramAPIError as e:
                log.info("broadcast to %s failed: %s", chat_id, e)
                return "failed"
        return "failed"

    async def _save(self, bid: int, st: Stats, final: bool) -> None:
        values = dict(sent=st.sent, failed=st.failed, blocked=st.blocked)
        if final:
            values.update(status=st.status, finished_at=utcnow())
        async with self.sessionmaker() as s:
            await s.execute(update(Broadcast).where(Broadcast.id == bid).values(**values))
            if final:
                await LogRepository(s).add("broadcast_finished", None,
                                           f"broadcast={bid} status={st.status.value} total={st.total} "
                                           f"sent={st.sent} failed={st.failed} blocked={st.blocked}")
            await s.commit()

    async def _run(self, bid: int, content: Content, ids: list[int], progress: ProgressCb | None,
                   finished: ProgressCb | None) -> None:
        st = Stats(total=len(ids))
        last_report = time.monotonic()
        try:
            for chat_id in ids:
                if self._stop.is_set():
                    st.status = BroadcastStatus.CANCELLED
                    break
                if chat_id in st.seen:                         # never twice within one broadcast
                    continue
                st.seen.add(chat_id)
                result = await self._send_one(chat_id, content)
                setattr(st, result, getattr(st, result) + 1)
                st.done += 1
                if progress and (time.monotonic() - last_report >= 3 or st.done == st.total):
                    last_report = time.monotonic()
                    await self._save(bid, st, final=False)
                    await progress(st)
                await asyncio.sleep(SEND_INTERVAL)
            else:
                st.status = BroadcastStatus.COMPLETED
        except asyncio.CancelledError:
            st.status = BroadcastStatus.INTERRUPTED
            await self._save(bid, st, final=True)
            raise
        except Exception:                                       # noqa: BLE001
            log.exception("broadcast %s crashed", bid)
            st.status = BroadcastStatus.FAILED
        await self._save(bid, st, final=True)
        if finished:
            try:
                await finished(st)
            except Exception:                                   # noqa: BLE001
                log.exception("broadcast %s: final report failed", bid)
