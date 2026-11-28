from __future__ import annotations

import os
from datetime import datetime
from decimal import Decimal
from typing import Any

import pytest
from aiogram import Bot
from aiogram.client.session.base import BaseSession
from aiogram.methods import AnswerCallbackQuery, EditMessageText, SendMessage, TelegramMethod
from aiogram.types import CallbackQuery, Chat, Message, Update, User as TgUser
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

    async def make_request(self, bot, method, timeout=None) -> Any:
        self.requests.append(method)
        if isinstance(method, (SendMessage, EditMessageText)):
            chat_id = getattr(method, "chat_id", None) or USER_ID
            return Message(message_id=len(self.requests), date=datetime.now(),
                           chat=Chat(id=int(chat_id), type="private"), text=method.text)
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
        return [r.text for r in self.requests if isinstance(r, SendMessage) and int(r.chat_id) == chat_id]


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
