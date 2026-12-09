"""Admin section «🎁 Подарки»: manage the gift catalog and view gift orders.
Access is restricted by the IsAdmin filter on the parent admin router (ADMIN_IDS)."""
from __future__ import annotations

from aiogram import F, Router
from aiogram.filters import StateFilter
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, InlineKeyboardMarkup, Message
from aiogram.utils.keyboard import InlineKeyboardBuilder
from sqlalchemy.ext.asyncio import AsyncSession

from bot.keyboards.callbacks import AdminCB, AdminGiftCB, AdminOrderCB
from bot.states import GiftAdminFlow
from bot.ui import render
from database.models import Gift, OrderStatus, OrderType
from database.repositories import GiftRepository, LogRepository, OrderRepository
from utils.formatting import DIV, ORDER_ICONS, STATUS_LABELS, gift_line, h, money
from utils.validators import clean_text, parse_positive_int, parse_price

router = Router(name="admin_gifts")
ORDERS_PER_PAGE = 10
GIFT_ORDER_STATUSES = [OrderStatus.PENDING_PAYMENT, OrderStatus.AWAITING_CONFIRMATION, OrderStatus.PAID,
                       OrderStatus.COMPLETED, OrderStatus.CANCELLED, OrderStatus.EXPIRED]
FIELDS = {  # field -> (prompt, label)
    "title": ("Новое название (до 64 символов):", "название"),
    "emoji": ("Новый эмодзи (до 16 символов):", "эмодзи"),
    "price": ("Новая цена в тенге (₸), например 120:", "цена"),
    "stars": ("Новое количество Stars (1–1 000 000):", "Stars"),
}


def _back(section: str = "gifts") -> InlineKeyboardMarkup:
    kb = InlineKeyboardBuilder()
    kb.button(text="‹ Подарки", callback_data=AdminCB(section=section))
    return kb.as_markup()


async def _catalog(event, session: AsyncSession, note: str = "") -> None:
    gifts = await GiftRepository(session).list()
    kb = InlineKeyboardBuilder()
    kb.button(text="➕ Добавить подарок", callback_data=AdminGiftCB(action="new"))
    kb.button(text="📦 Заказы на подарки", callback_data=AdminGiftCB(action="orders"))
    for g in gifts:
        kb.button(text=("🟢 " if g.is_active else "⚪ ") + gift_line(g), callback_data=AdminGiftCB(action="view", gift_id=g.id))
    kb.button(text="‹ Админ-панель", callback_data=AdminCB(section="menu"))
    kb.adjust(1)
    active = sum(1 for g in gifts if g.is_active)
    await render(event, f"🎁 <b>Подарки</b>\n{DIV}\nВ каталоге: {len(gifts)} · доступно покупателям: {active}\n"
                        "Подарки отправляются вручную после подтверждения оплаты." + note, kb.as_markup())


@router.callback_query(AdminCB.filter(F.section == "gifts"))
@router.callback_query(AdminGiftCB.filter(F.action == "list"))
async def gifts_home(call: CallbackQuery, state: FSMContext, session: AsyncSession) -> None:
    await state.clear()
    await _catalog(call, session)


def _card(g: Gift) -> tuple[str, InlineKeyboardMarkup]:
    text = (f"{h(g.emoji)} <b>{h(g.title)}</b>\n{DIV}\n⭐ Stars: <b>{g.stars}</b>\n💰 Цена: <b>{money(g.price)}</b>\n"
            f"Статус: {'🟢 доступен покупателям' if g.is_active else '⚪ скрыт'}")
    kb = InlineKeyboardBuilder()
    kb.button(text="✏️ Название", callback_data=AdminGiftCB(action="edit", gift_id=g.id, field="title"))
    kb.button(text="😀 Эмодзи", callback_data=AdminGiftCB(action="edit", gift_id=g.id, field="emoji"))
    kb.button(text="💰 Цена", callback_data=AdminGiftCB(action="edit", gift_id=g.id, field="price"))
    kb.button(text="⭐ Stars", callback_data=AdminGiftCB(action="edit", gift_id=g.id, field="stars"))
    kb.button(text="⏸ Выключить" if g.is_active else "▶️ Включить",
              callback_data=AdminGiftCB(action="toggle", gift_id=g.id))
    kb.button(text="‹ Подарки", callback_data=AdminCB(section="gifts"))
    kb.adjust(2, 2, 1, 1)
    return text, kb.as_markup()


@router.callback_query(AdminGiftCB.filter(F.action == "view"))
async def gift_view(call: CallbackQuery, callback_data: AdminGiftCB, state: FSMContext,
                    session: AsyncSession) -> None:
    await state.clear()
    g = await GiftRepository(session).get(callback_data.gift_id)
    if g is None:
        await call.answer("Подарок не найден", show_alert=True)
        return
    await render(call, *_card(g))


@router.callback_query(AdminGiftCB.filter(F.action == "toggle"))
async def gift_toggle(call: CallbackQuery, callback_data: AdminGiftCB, session: AsyncSession) -> None:
    g = await GiftRepository(session).get(callback_data.gift_id)
    if g is None:
        await call.answer("Подарок не найден", show_alert=True)
        return
    g.is_active = not g.is_active
    await LogRepository(session).add("gift_toggled", call.from_user.id, f"gift={g.id} active={g.is_active}")
    await session.flush()
    await render(call, *_card(g))


def _parse(field: str, raw: str):
    if field == "title":
        return clean_text(raw, 64)
    if field == "emoji":
        return clean_text(raw, 16)
    if field == "price":
        return parse_price(raw)
    if field == "stars":
        return parse_positive_int(raw, 1, 1_000_000)
    return None


@router.callback_query(AdminGiftCB.filter(F.action == "edit"))
async def gift_edit_start(call: CallbackQuery, callback_data: AdminGiftCB, state: FSMContext,
                          session: AsyncSession) -> None:
    g = await GiftRepository(session).get(callback_data.gift_id)
    if g is None or callback_data.field not in FIELDS:
        await call.answer("Подарок не найден", show_alert=True)
        return
    await state.set_state(GiftAdminFlow.edit_value)
    await state.update_data(gift_id=g.id, field=callback_data.field)
    kb = InlineKeyboardBuilder()
    kb.button(text="✖️ Отмена", callback_data=AdminGiftCB(action="view", gift_id=g.id))
    await render(call, f"{h(g.label)}\n\n{FIELDS[callback_data.field][0]}", kb.as_markup())


@router.message(StateFilter(GiftAdminFlow.edit_value), F.text)
async def gift_edit_apply(message: Message, state: FSMContext, session: AsyncSession) -> None:
    data = await state.get_data()
    field = data.get("field")
    value = _parse(field, message.text)
    if value is None:
        await message.answer(f"❌ Некорректное значение. {FIELDS.get(field, ('', ''))[0]}")
        return
    g = await GiftRepository(session).get(data.get("gift_id"))
    await state.clear()
    if g is None:
        await message.answer("Подарок не найден.", reply_markup=_back())
        return
    old = getattr(g, field)
    setattr(g, field, value)
    await LogRepository(session).add("gift_changed", message.from_user.id, f"gift={g.id} {field}: {old} -> {value}")
    await session.flush()
    text, kb = _card(g)
    await message.answer(text + f"\n\n✅ Изменено: {FIELDS[field][1]}", reply_markup=kb)


# ---------- add a gift ----------
STEPS = [("emoji", GiftAdminFlow.emoji, "1/4 · Эмодзи подарка (например 💝):"),
         ("title", GiftAdminFlow.title, "2/4 · Название (до 64 символов):"),
         ("stars", GiftAdminFlow.stars, "3/4 · Количество Stars (1–1 000 000):"),
         ("price", GiftAdminFlow.price, "4/4 · Цена в тенге (₸), например 120:")]
STATE_INDEX = {s[1].state: i for i, s in enumerate(STEPS)}


@router.callback_query(AdminGiftCB.filter(F.action == "new"))
async def gift_new(call: CallbackQuery, state: FSMContext) -> None:
    await state.clear()
    await state.set_state(STEPS[0][1])
    await render(call, f"➕ <b>Новый подарок</b>\n{DIV}\n{STEPS[0][2]}", _back())


@router.message(StateFilter(*[s[1] for s in STEPS]), F.text)
async def gift_new_step(message: Message, state: FSMContext, session: AsyncSession) -> None:
    idx = STATE_INDEX[await state.get_state()]
    key = STEPS[idx][0]
    value = _parse(key, message.text)
    if value is None:
        await message.answer(f"❌ Некорректное значение. {STEPS[idx][2]}", reply_markup=_back())
        return
    await state.update_data(**{key: str(value)})
    if idx + 1 < len(STEPS):
        await state.set_state(STEPS[idx + 1][1])
        await message.answer(f"➕ <b>Новый подарок</b>\n{DIV}\n{STEPS[idx + 1][2]}", reply_markup=_back())
        return
    from decimal import Decimal
    d = await state.get_data()
    await state.clear()
    g = await GiftRepository(session).create(d["emoji"], d["title"], int(d["stars"]), Decimal(d["price"]))
    await LogRepository(session).add("gift_added", message.from_user.id, f"gift={g.id} {g.label} {g.stars} {g.price}")
    text, kb = _card(g)
    await message.answer(text + "\n\n✅ Подарок добавлен и доступен покупателям.", reply_markup=kb)


# ---------- gift orders ----------
@router.callback_query(AdminGiftCB.filter(F.action == "orders"))
async def gift_orders(call: CallbackQuery, callback_data: AdminGiftCB, session: AsyncSession) -> None:
    page = max(0, callback_data.page)
    orders, total = await OrderRepository(session).list_by_type(
        OrderType.GIFT, GIFT_ORDER_STATUSES, page * ORDERS_PER_PAGE, ORDERS_PER_PAGE)
    kb = InlineKeyboardBuilder()
    for o in orders:
        kb.button(text=f"{ORDER_ICONS[OrderType.GIFT]} #{o.id} · {o.gift_title or ''} → @{o.recipient_username} · "
                       f"{STATUS_LABELS[o.status]}"[:64], callback_data=AdminOrderCB(action="view", order_id=o.id))
    nav = 0
    if page > 0:
        kb.button(text="‹", callback_data=AdminGiftCB(action="orders", page=page - 1)); nav += 1
    if (page + 1) * ORDERS_PER_PAGE < total:
        kb.button(text="›", callback_data=AdminGiftCB(action="orders", page=page + 1)); nav += 1
    kb.button(text="‹ Подарки", callback_data=AdminCB(section="gifts"))
    kb.adjust(*([1] * len(orders)), *([nav] if nav else []), 1)
    paid = sum(1 for o in orders if o.status == OrderStatus.PAID)
    await render(call, f"📦 <b>Заказы на подарки</b>\n{DIV}\nВсего: {total}"
                       + (f" · ждут отправки на этой странице: {paid}" if paid else ""), kb.as_markup())
