"""«₿ Криптовалюта»: manual purchase requests for USDT / GRAM.

The bot only collects a request and forwards it to admins. It never sends crypto, never connects wallets and
NEVER asks for seed phrases, private keys or passwords of xRocket / CryptoBot / Tonkeeper.
"""
from __future__ import annotations

import uuid
from decimal import Decimal

from aiogram import F, Router
from aiogram.filters import StateFilter
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, CopyTextButton, InlineKeyboardMarkup, Message
from aiogram.utils.keyboard import InlineKeyboardBuilder
from sqlalchemy.ext.asyncio import AsyncSession

from bot.keyboards.callbacks import AdminCryptoCB, CryptoCB, MenuCB
from bot.states import CryptoFlow
from bot.ui import render
from database.models import CryptoRequest, User
from services import crypto
from services.notifications import Notifier
from utils.crypto_address import is_valid_address
from utils.formatting import DIV, h

router = Router(name="crypto")
ADDRESS_PROMPT = ("📥 Укажите адрес кошелька, на который необходимо отправить криптовалюту.\n\n"
                  "Внимательно проверьте адрес и сеть.")
SAFETY = "🔒 Мы никогда не просим seed-фразы, приватные ключи и пароли от xRocket, CryptoBot или Tonkeeper."


def _kb(rows: list[tuple[str, object]], width: int = 1) -> InlineKeyboardMarkup:
    kb = InlineKeyboardBuilder()
    for text, cb in rows:
        kb.button(text=text, callback_data=cb)
    kb.adjust(width)
    return kb.as_markup()


CANCEL = ("❌ Отменить", CryptoCB(action="cancel"))


@router.callback_query(MenuCB.filter(F.section == "crypto"))
@router.callback_query(CryptoCB.filter(F.action == "home"))
async def crypto_home(call: CallbackQuery, state: FSMContext) -> None:
    await state.clear()
    await render(call, f"₿ <b>Криптовалюта</b>\n{DIV}\nОставьте заявку на покупку USDT или GRAM — администратор "
                       f"обработает её вручную и свяжется с вами.\n\n{SAFETY}\n\nВыберите валюту:",
                 _kb([("💵 USDT", CryptoCB(action="cur", value="USDT")),
                      ("💎 GRAM", CryptoCB(action="cur", value="GRAM")),
                      ("◀️ Назад в магазин", MenuCB(section="shop"))]))


async def _ask_platform(call: CallbackQuery, state: FSMContext, currency: str, network: str) -> None:
    await state.update_data(currency=currency, network=network, platform=None)
    platforms = crypto.COMPATIBILITY[currency][network]
    await render(call, f"<b>{currency}</b> · сеть <b>{crypto.NETWORK_LABELS[network]}</b>\n{DIV}\n"
                       "Выберите площадку, на которую нужно отправить криптовалюту.\n"
                       f"Показаны только площадки, которые принимают {currency} в этой сети.",
                 _kb([(crypto.PLATFORMS[p], CryptoCB(action="plat", value=p)) for p in platforms] + [CANCEL]))


@router.callback_query(CryptoCB.filter(F.action == "cur"))
async def crypto_currency(call: CallbackQuery, callback_data: CryptoCB, state: FSMContext) -> None:
    currency = callback_data.value
    if currency not in crypto.COMPATIBILITY:
        await call.answer("Неизвестная валюта", show_alert=True)
        return
    data = await state.get_data()
    await state.set_data({k: data[k] for k in ("amount", "comment", "editing") if k in data and data.get("editing")})
    networks = list(crypto.COMPATIBILITY[currency])
    if len(networks) == 1:                                 # GRAM: TON only
        await _ask_platform(call, state, currency, networks[0])
        return
    await state.update_data(currency=currency)
    await render(call, f"<b>{currency}</b>\n{DIV}\nВыберите сеть. ⚠️ Перевод в другую сеть может привести "
                       "к потере средств.",
                 _kb([(crypto.NETWORK_LABELS[n], CryptoCB(action="net", value=n)) for n in networks] + [CANCEL]))


@router.callback_query(CryptoCB.filter(F.action == "net"))
async def crypto_network(call: CallbackQuery, callback_data: CryptoCB, state: FSMContext) -> None:
    currency = (await state.get_data()).get("currency")
    if currency not in crypto.COMPATIBILITY or callback_data.value not in crypto.COMPATIBILITY[currency]:
        await call.answer("Сессия устарела, начните заново", show_alert=True)
        return
    await _ask_platform(call, state, currency, callback_data.value)


@router.callback_query(CryptoCB.filter(F.action == "plat"))
async def crypto_platform(call: CallbackQuery, callback_data: CryptoCB, state: FSMContext) -> None:
    data = await state.get_data()
    currency, network = data.get("currency"), data.get("network")
    if not currency or not network or callback_data.value not in crypto.COMPATIBILITY[currency].get(network, ()):
        await call.answer("Эта площадка недоступна для выбранной валюты и сети", show_alert=True)
        return
    await state.update_data(platform=callback_data.value, address=None)
    await state.set_state(CryptoFlow.address)
    await render(call, f"{currency} · {crypto.NETWORK_LABELS[network]} · {crypto.PLATFORMS[callback_data.value]}\n"
                       f"{DIV}\n{ADDRESS_PROMPT}\n\nСеть: <b>{crypto.NETWORK_LABELS[network]}</b>. "
                       "Отправьте только адрес — без seed-фраз, ключей и паролей.", _kb([CANCEL]))


async def _ask_amount(message: Message, state: FSMContext, currency: str) -> None:
    await state.set_state(CryptoFlow.amount)
    await message.answer(f"🔢 Укажите количество {currency} (например, 25 или 10.5):", reply_markup=_kb([CANCEL]))


async def _ask_comment(message: Message, state: FSMContext, currency: str) -> None:
    await state.set_state(CryptoFlow.comment)
    await message.answer("💬 Напишите комментарий к покупке (до 500 символов).\n"
                         f"Например: «Покупка {currency}».",
                         reply_markup=_kb([(f"Покупка {currency}", CryptoCB(action="comment", value=currency)), CANCEL]))


@router.message(StateFilter(CryptoFlow.address), F.text)
async def crypto_address(message: Message, state: FSMContext, user: User, session: AsyncSession) -> None:
    data = await state.get_data()
    address = message.text.strip()
    if not is_valid_address(data.get("network", ""), address):
        await message.answer(f"❌ Это не похоже на адрес в сети {crypto.NETWORK_LABELS.get(data.get('network'), '')}. "
                             "Проверьте адрес и сеть и отправьте ещё раз.", reply_markup=_kb([CANCEL]))
        return
    await state.update_data(address=address)
    amount_ok = False
    if data.get("amount"):
        try:
            crypto.parse_amount(data["currency"], data["amount"])   # still valid for a (possibly new) currency?
            amount_ok = True
        except crypto.CryptoError:
            await state.update_data(amount=None)
    if data.get("editing") and amount_ok and data.get("comment"):
        await _show_preview(message, state)
    else:
        await _ask_amount(message, state, data["currency"])


@router.message(StateFilter(CryptoFlow.amount), F.text)
async def crypto_amount(message: Message, state: FSMContext) -> None:
    data = await state.get_data()
    try:
        amount = crypto.parse_amount(data["currency"], message.text)
    except crypto.CryptoError as e:
        await message.answer(f"❌ {h(str(e))}", reply_markup=_kb([CANCEL]))
        return
    await state.update_data(amount=str(amount))
    if data.get("editing") and data.get("comment"):
        await _show_preview(message, state)
    else:
        await _ask_comment(message, state, data["currency"])


@router.message(StateFilter(CryptoFlow.comment), F.text)
async def crypto_comment(message: Message, state: FSMContext) -> None:
    comment = message.text.strip()
    if not comment or len(comment) > crypto.MAX_COMMENT:
        await message.answer(f"❌ Комментарий должен быть от 1 до {crypto.MAX_COMMENT} символов.",
                             reply_markup=_kb([CANCEL]))
        return
    await state.update_data(comment=comment)
    await _show_preview(message, state)


@router.callback_query(StateFilter(CryptoFlow.comment), CryptoCB.filter(F.action == "comment"))
async def crypto_comment_default(call: CallbackQuery, state: FSMContext) -> None:
    currency = (await state.get_data()).get("currency", "")
    await state.update_data(comment=f"Покупка {currency}")
    await _show_preview(call, state)


@router.message(StateFilter(CryptoFlow.address, CryptoFlow.amount, CryptoFlow.comment))
async def crypto_not_text(message: Message) -> None:
    await message.answer("Отправьте ответ текстом.", reply_markup=_kb([CANCEL]))


def _draft(data: dict) -> crypto.Draft:
    return crypto.Draft(data["currency"], data["network"], data["platform"], data["address"],
                        Decimal(data["amount"]), data["comment"])


def request_lines(currency, network, platform, amount, address, comment) -> list[str]:
    return [f"Валюта: <b>{currency}</b>",
            f"Количество: <b>{crypto.fmt_amount(Decimal(amount))} {currency}</b>",
            f"Сеть: <b>{crypto.NETWORK_LABELS[network]}</b>",
            f"Площадка: <b>{crypto.PLATFORMS[platform]}</b>",
            f"Адрес получения: <code>{h(address)}</code>",
            f"Комментарий: {h(comment)}"]


async def _show_preview(event, state: FSMContext) -> None:
    data = await state.get_data()
    await state.update_data(nonce=uuid.uuid4().hex, editing=False)
    await state.set_state(CryptoFlow.preview)
    text = (f"🧾 <b>Проверьте заявку</b>\n{DIV}\n"
            + "\n".join(request_lines(data["currency"], data["network"], data["platform"], data["amount"],
                                      data["address"], data["comment"]))
            + f"\n{DIV}\nЗаявка обрабатывается вручную. Адрес — только место получения, он не подтверждает оплату.")
    kb = _kb([("✅ Подтвердить заявку", CryptoCB(action="confirm")), ("✏️ Изменить данные", CryptoCB(action="edit")),
              CANCEL])
    if isinstance(event, CallbackQuery):
        await render(event, text, kb)
    else:
        await event.answer(text, reply_markup=kb)


@router.callback_query(StateFilter(CryptoFlow.preview), CryptoCB.filter(F.action == "edit"))
async def crypto_edit(call: CallbackQuery) -> None:
    await render(call, "✏️ Что изменить?",
                 _kb([("🔢 Количество", CryptoCB(action="editf", value="amount")),
                      ("📥 Адрес получения", CryptoCB(action="editf", value="address")),
                      ("💬 Комментарий", CryptoCB(action="editf", value="comment")),
                      ("🌐 Валюта, сеть и площадка", CryptoCB(action="editf", value="route")),
                      ("‹ К заявке", CryptoCB(action="preview"))]))


@router.callback_query(StateFilter(CryptoFlow.preview), CryptoCB.filter(F.action == "preview"))
async def crypto_back_to_preview(call: CallbackQuery, state: FSMContext) -> None:
    await _show_preview(call, state)


@router.callback_query(StateFilter(CryptoFlow.preview), CryptoCB.filter(F.action == "editf"))
async def crypto_edit_field(call: CallbackQuery, callback_data: CryptoCB, state: FSMContext) -> None:
    data = await state.get_data()
    await state.update_data(editing=True)
    field = callback_data.value
    if field == "amount":
        await state.set_state(CryptoFlow.amount)
        await render(call, f"🔢 Новое количество {data['currency']}:", _kb([CANCEL]))
    elif field == "address":
        await state.set_state(CryptoFlow.address)
        await render(call, f"{ADDRESS_PROMPT}\n\nСеть: <b>{crypto.NETWORK_LABELS[data['network']]}</b>.", _kb([CANCEL]))
    elif field == "comment":
        await state.set_state(CryptoFlow.comment)
        await render(call, "💬 Новый комментарий:", _kb([CANCEL]))
    else:                                                    # currency/network/platform: address must be re-entered
        await state.set_state(None)
        await render(call, "Выберите валюту (адрес нужно будет указать заново — он зависит от сети):",
                     _kb([("💵 USDT", CryptoCB(action="cur", value="USDT")),
                          ("💎 GRAM", CryptoCB(action="cur", value="GRAM")), CANCEL]))


def admin_request_kb(req: CryptoRequest) -> InlineKeyboardMarkup:
    kb = InlineKeyboardBuilder()
    kb.button(text="✅ Принять заявку", callback_data=AdminCryptoCB(action="accept", request_id=req.id))
    kb.button(text="❌ Отклонить заявку", callback_data=AdminCryptoCB(action="reject", request_id=req.id))
    kb.button(text="💬 Связаться с покупателем", callback_data=AdminCryptoCB(action="contact", request_id=req.id))
    kb.button(text="📋 Скопировать адрес", copy_text=CopyTextButton(text=req.address[:256]))
    kb.adjust(1)
    return kb.as_markup()


def admin_request_text(req: CryptoRequest, title: str = "₿ Новая криптозаявка") -> str:
    return (f"{title} <b>#{req.id}</b>\n{DIV}\n"
            f"Статус: {crypto.STATUS_LABELS[req.status]}\n"
            f"Telegram ID: <code>{req.telegram_id}</code>\n"
            f"Username: {('@' + h(req.username)) if req.username else '—'}\n"
            + "\n".join(request_lines(req.currency, req.network, req.platform, req.amount, req.address, req.comment))
            + f"\nДата создания: {req.created_at:%d.%m.%Y %H:%M} UTC"
            + (f"\nПримечание: {h(req.status_note)}" if req.status_note else "")
            + "\n\n⚠️ Только ручная обработка. Адрес не подтверждает оплату.")


@router.callback_query(StateFilter(CryptoFlow.preview), CryptoCB.filter(F.action == "confirm"))
async def crypto_confirm(call: CallbackQuery, state: FSMContext, user: User, session: AsyncSession,
                         notifier: Notifier) -> None:
    data = await state.get_data()
    try:
        req, created = await crypto.create(session, user, _draft(data), f"crypto:{user.id}:{data['nonce']}")
    except (crypto.CryptoError, KeyError) as e:
        await state.clear()
        await render(call, f"❌ {h(str(e)) if isinstance(e, crypto.CryptoError) else 'Сессия устарела.'}",
                     _kb([("₿ К криптовалюте", CryptoCB(action="home"))]))
        return
    await state.clear()
    await session.commit()
    await render(call, f"✅ <b>Заявка #{req.id} создана</b>\nСтатус: {crypto.STATUS_LABELS[req.status]}\n\n"
                       "Администратор обработает её вручную и свяжется с вами. Мы сообщим об изменении статуса.",
                 _kb([("◀️ В магазин", MenuCB(section="shop"))]))
    if created:
        await notifier.admins(admin_request_text(req), admin_request_kb(req))


@router.callback_query(CryptoCB.filter(F.action == "confirm"))
async def crypto_confirm_stale(call: CallbackQuery) -> None:
    await call.answer("Эта заявка уже отправлена или устарела", show_alert=True)


@router.callback_query(CryptoCB.filter(F.action == "cancel"))
async def crypto_cancel(call: CallbackQuery, state: FSMContext) -> None:
    await state.clear()
    await render(call, "✖️ Заявка отменена. Ничего не отправлено.", _kb([("◀️ В магазин", MenuCB(section="shop"))]))


@router.callback_query(CryptoCB.filter(F.action.in_({"edit", "editf", "preview", "comment"})))
async def crypto_stale(call: CallbackQuery) -> None:
    await call.answer("Сессия устарела, начните заново", show_alert=True)
