from __future__ import annotations

import os
from datetime import datetime
from decimal import Decimal
from typing import Any

import pytest
from aiogram import Bot
from aiogram.client.session.base import BaseSession
from aiogram.methods import (AnswerCallbackQuery, EditMessageText, SendDocument, SendMessage, SendPhoto, SendVideo,
                             TelegramMethod)
from aiogram.types import CallbackQuery, Chat, Document, Message, PhotoSize, Update, User as TgUser, Video
from cryptography.fernet import Fernet

os.environ.setdefault("BOT_TOKEN", "123456:TEST")

from bot.app import create_dispatcher  # noqa: E402
from config import Settings  # noqa: E402
from database.engine import create_engine, create_sessionmaker  # noqa: E402
from database.models import Base  # noqa: E402

ADMIN_ID = 1000
USER_ID = 2000
OTHER_ID = 3000


class MockSession(BaseSession):
    def __init__(self):
        super().__init__()
        self.requests: list[TelegramMethod] = []
        self.fail_files_to: set[int] = set()
        self.forbidden_chats: set[int] = set()   # TelegramForbiddenError (user blocked the bot)
        self.broken_chats: set[int] = set()      # other TelegramBadRequest
        self.flood: dict[int, int] = {}          # chat -> how many RetryAfter (FloodWait) errors to raise first

    async def make_request(self, bot, method, timeout=None) -> Any:
        self.requests.append(method)
        chat = getattr(method, "chat_id", None)
        if chat is not None and isinstance(method, (SendMessage, SendPhoto, SendVideo, SendDocument)):
            from aiogram.exceptions import TelegramBadRequest, TelegramForbiddenError, TelegramRetryAfter
            chat = int(chat)
            if chat in self.forbidden_chats:
                raise TelegramForbiddenError(method=method, message="Forbidden: bot was blocked by the user")
            if self.flood.get(chat, 0) > 0:
                self.flood[chat] -= 1
                raise TelegramRetryAfter(method=method, message="Too Many Requests", retry_after=0)
            if chat in self.broken_chats:
                raise TelegramBadRequest(method=method, message="Bad Request: chat not found")
        if isinstance(method, (SendMessage, EditMessageText)):
            chat_id = getattr(method, "chat_id", None) or USER_ID
            return Message(message_id=len(self.requests), date=datetime.now(),
                           chat=Chat(id=int(chat_id), type="private"), text=method.text)
        if isinstance(method, SendVideo):
            return Message(message_id=len(self.requests), date=datetime.now(),
                           chat=Chat(id=int(method.chat_id), type="private"), caption=method.caption)
        if isinstance(method, (SendPhoto, SendDocument)):
            if int(method.chat_id) in self.fail_files_to:
                from aiogram.exceptions import TelegramBadRequest
                raise TelegramBadRequest(method=method, message="Bad Request: wrong file identifier")
            return Message(message_id=len(self.requests), date=datetime.now(),
                           chat=Chat(id=int(method.chat_id), type="private"), caption=method.caption)
        return True

    async def stream_content(self, *a, **kw):  # pragma: no cover
        yield b""

    async def close(self):
        pass

    def texts(self) -> list[str]:
        return [r.text for r in self.requests if isinstance(r, (SendMessage, EditMessageText))]

    def last_text(self) -> str:
        return self.texts()[-1]

    def last_markup(self):
        for r in reversed(self.requests):
            if isinstance(r, (SendMessage, EditMessageText)):
                return r.reply_markup
        return None

    def alerts(self) -> list[str]:
        return [r.text for r in self.requests if isinstance(r, AnswerCallbackQuery) and r.text]

    def sent_to(self, chat_id: int) -> list[str]:
        """Texts of messages and captions of files sent to the chat."""
        out = []
        for r in self.requests:
            if isinstance(r, SendMessage) and int(r.chat_id) == chat_id:
                out.append(r.text)
            elif isinstance(r, (SendPhoto, SendDocument)) and int(r.chat_id) == chat_id:
                out.append(r.caption or "")
        return out

    def files_to(self, chat_id: int) -> list[tuple[str, str, str]]:
        """(kind, file_id, caption) of photos/documents sent to the chat."""
        return [("photo" if isinstance(r, SendPhoto) else "document", r.photo if isinstance(r, SendPhoto) else r.document,
                 r.caption or "") for r in self.requests
                if isinstance(r, (SendPhoto, SendDocument)) and int(r.chat_id) == chat_id]


@pytest.fixture
def settings() -> Settings:
    return Settings(bot_token="123456:TEST-TOKEN", admin_ids=[ADMIN_ID], encryption_key=Fernet.generate_key().decode(),
                    database_url="sqlite+aiosqlite:///:memory:", star_price=Decimal("1.50"), stars_min=50,
                    stars_max=100000, manual_payment_details="Карта 0000", reservation_minutes=30)


@pytest.fixture
async def sessionmaker():
    engine = create_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    yield create_sessionmaker(engine)
    await engine.dispose()


@pytest.fixture
async def session(sessionmaker):
    async with sessionmaker() as s:
        yield s


class Harness:
    def __init__(self, dp, bot: Bot, mock: MockSession):
        self.dp, self.bot, self.mock = dp, bot, mock
        self._uid = 0
        # disable throttling for tests
        for m in dp.update.outer_middleware:
            if m.__class__.__name__ == "ThrottlingMiddleware":
                m.rate = 0

    def _next(self) -> int:
        self._uid += 1
        return self._uid

    def _user(self, uid: int, username: str | None) -> TgUser:
        return TgUser(id=uid, is_bot=False, first_name=f"U{uid}", username=username)

    async def message(self, text: str, uid: int = USER_ID, username: str | None = "buyer_one"):
        msg = Message(message_id=self._next(), date=datetime.now(), chat=Chat(id=uid, type="private"),
                      from_user=self._user(uid, username), text=text)
        await self.dp.feed_update(self.bot, Update(update_id=self._next(), message=msg))

    async def click(self, data: str, uid: int = USER_ID, username: str | None = "buyer_one"):
        msg = Message(message_id=self._next(), date=datetime.now(), chat=Chat(id=uid, type="private"), text="x")
        cq = CallbackQuery(id=str(self._next()), from_user=self._user(uid, username), chat_instance="ci",
                           message=msg, data=data)
        await self.dp.feed_update(self.bot, Update(update_id=self._next(), callback_query=cq))

    async def photo(self, uid: int = USER_ID, username: str | None = "buyer_one", size: int | None = 120_000,
                    caption: str | None = None):
        n = self._next()
        msg = Message(message_id=n, date=datetime.now(), chat=Chat(id=uid, type="private"),
                      from_user=self._user(uid, username), caption=caption,
                      photo=[PhotoSize(file_id=f"small{n}", file_unique_id=f"us{n}", width=90, height=90, file_size=900),
                             PhotoSize(file_id=f"photo{n}", file_unique_id=f"up{n}", width=1280, height=960,
                                       file_size=size)])
        await self.dp.feed_update(self.bot, Update(update_id=self._next(), message=msg))
        return f"photo{n}"

    async def document(self, mime: str | None, name: str | None, size: int | None = 80_000,
                       uid: int = USER_ID, username: str | None = "buyer_one"):
        n = self._next()
        msg = Message(message_id=n, date=datetime.now(), chat=Chat(id=uid, type="private"),
                      from_user=self._user(uid, username),
                      document=Document(file_id=f"doc{n}", file_unique_id=f"ud{n}", mime_type=mime, file_name=name,
                                        file_size=size))
        await self.dp.feed_update(self.bot, Update(update_id=self._next(), message=msg))
        return f"doc{n}"

    async def video(self, caption: str | None = None, uid: int = USER_ID, username: str | None = "buyer_one"):
        n = self._next()
        msg = Message(message_id=n, date=datetime.now(), chat=Chat(id=uid, type="private"),
                      from_user=self._user(uid, username), caption=caption,
                      video=Video(file_id=f"video{n}", file_unique_id=f"uv{n}", width=640, height=360, duration=5))
        await self.dp.feed_update(self.bot, Update(update_id=self._next(), message=msg))
        return f"video{n}"

    async def pay_with_receipt(self, order_id: int, uid: int = USER_ID, username: str | None = "buyer_one"):
        """«✅ Я оплатил» + a photo receipt: the order goes to «Ожидает подтверждения оплаты»."""
        await self.click(f"o:paid:{order_id}::0", uid=uid, username=username)
        return await self.photo(uid=uid, username=username)

    def buttons(self) -> dict[str, str]:
        markup = self.mock.last_markup()
        out = {}
        for row in (markup.inline_keyboard if markup else []):
            for b in row:
                out[b.text] = b.callback_data or b.url
        return out

    def button(self, prefix: str) -> str:
        for text, data in self.buttons().items():
            if text.startswith(prefix):
                return data
        raise AssertionError(f"button {prefix!r} not found in {list(self.buttons())}")


@pytest.fixture
async def harness(settings, sessionmaker):
    mock = MockSession()
    bot = Bot("123456:TEST-TOKEN", session=mock)
    dp = create_dispatcher(settings, sessionmaker, bot)
    return Harness(dp, bot, mock)
