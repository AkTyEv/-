from __future__ import annotations

from decimal import Decimal

from aiogram import F, Router
from aiogram.filters import StateFilter
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, Message
from sqlalchemy.ext.asyncio import AsyncSession

from bot.keyboards.admin import admin_back, admin_product_actions, admin_products, skip_kb, yes_no
from bot.keyboards.callbacks import AdminCB, ConfirmCB
from bot.states import AddProduct, EditPrice
from bot.ui import render
from config import Settings
from database.models import ProductStatus
from database.repositories import LogRepository, ProductRepository
from services.admin import AdminService
from utils.formatting import DIV, h, money, product_card
from utils.security import SecretBox
from utils.validators import clean_text, parse_price

router = Router(name="admin_catalog")
PER_PAGE = 10

# step -> (state, prompt, max_len, optional)
STEPS = [
    ("title", AddProduct.title, "1/7 · Название товара (напр. «Аккаунт США, 2019 г.»):", 128, False),
    ("country", AddProduct.country, "2/7 · Страна (до 20 символов):", 20, False),
    ("region", AddProduct.region, "3/7 · Регион / город:", 64, True),
    ("category", AddProduct.category, "4/7 · Категория (напр. «Старые», «Premium»):", 64, True),
    ("characteristics", AddProduct.characteristics, "5/7 · Характеристики (возраст, Premium…). Не указывайте логины, пароли и коды:", 500, True),
    ("description", AddProduct.description, "6/7 · Описание:", 1000, True),
    ("price", AddProduct.price, "7/7 · Цена (число):", 16, False),
]
# No credential step: logins/passwords/sessions/2FA are never collected or delivered by the bot.
STATE_INDEX = {s[1].state: i for i, s in enumerate(STEPS)}


async def _ask(event, state: FSMContext, idx: int) -> None:
    key, st, prompt, _, optional = STEPS[idx]
    await state.set_state(st)
    await render(event, f"➕ <b>Новый аккаунт</b>\n{DIV}\n{prompt}", skip_kb("skip") if optional else admin_back())


@router.callback_query(AdminCB.filter(F.section == "add_product"))
async def add_start(call: CallbackQuery, state: FSMContext) -> None:
    await state.clear()
    await _ask(call, state, 0)


async def _advance(event, state: FSMContext, settings: Settings) -> None:
    current = await state.get_state()
    idx = STATE_INDEX[current] + 1
    if idx < len(STEPS):
        await _ask(event, state, idx)
        return
    d = await state.get_data()
    await state.set_state(AddProduct.confirm)
    text = (f"➕ <b>Проверьте товар</b>\n{DIV}\n📱 {h(d['title'])}\n🌍 {h(d['country'])} {h(d.get('region', ''))}\n"
            f"🗂 {h(d.get('category') or '—')}\n⚙️ {h(d.get('characteristics', ''))}\n📝 {h(d.get('description', ''))}\n"
            f"💰 {money(Decimal(d['price']), settings.currency)}\n📦 Выдача: вручную менеджером после оплаты\n"
            f"📱 В Mini App: скрыт (включается в карточке товара)\n\nСохранить?")
    await render(event, text, yes_no("add_product"))


@router.message(StateFilter(*[s[1] for s in STEPS]), F.text)
async def add_step(message: Message, state: FSMContext, settings: Settings) -> None:
    current = await state.get_state()
    key, _, _, max_len, _ = STEPS[STATE_INDEX[current]]
    if key == "price":
        price = parse_price(message.text)
        if price is None:
            await message.answer("❌ Некорректная цена. Пример: 499 или 1299.90")
            return
        value = str(price)
    else:
        value = clean_text(message.text, max_len)
        if value is None or (key == "country" and ":" in value):
            await message.answer(f"❌ Значение должно быть от 1 до {max_len} символов (без «:»).")
            return
    await state.update_data(**{key: value})
    await _advance(message, state, settings)


@router.callback_query(StateFilter(*[s[1] for s in STEPS]), ConfirmCB.filter(F.action == "skip"))
async def add_skip(call: CallbackQuery, state: FSMContext, settings: Settings) -> None:
    current = await state.get_state()
    key, *_ , optional = STEPS[STATE_INDEX[current]]
    if not optional:
        await call.answer("Это поле обязательное", show_alert=True)
        return
    await state.update_data(**{key: ""})
    await _advance(call, state, settings)


@router.callback_query(StateFilter(AddProduct.confirm), ConfirmCB.filter(F.action == "add_product"))
async def add_confirm(call: CallbackQuery, callback_data: ConfirmCB, state: FSMContext, session: AsyncSession,
                      settings: Settings, box: SecretBox) -> None:
    d = await state.get_data()
    await state.clear()
    if not callback_data.ok:
        await render(call, "✖️ Добавление отменено.", admin_back())
        return
    product = await AdminService(session, box).add_product(
        call.from_user.id, title=d["title"], country=d["country"], region=d.get("region", ""),
        characteristics=d.get("characteristics", ""), description=d.get("description", ""),
        price=Decimal(d["price"]), category_name=d.get("category") or None)
    await render(call, f"✅ Товар добавлен: <code>{product.sku}</code>", admin_back("products"))


@router.callback_query(AdminCB.filter(F.section == "products"))
async def products(call: CallbackQuery, callback_data: AdminCB, state: FSMContext, session: AsyncSession) -> None:
    await state.clear()
    page = max(0, callback_data.page)
    items, total = await ProductRepository(session).list_admin(page * PER_PAGE, PER_PAGE)
    await render(call, f"🗂 <b>Каталог</b>\n{DIV}\nТоваров: {total}", admin_products(items, total, page, PER_PAGE))


@router.callback_query(AdminCB.filter(F.section == "product"))
async def product(call: CallbackQuery, callback_data: AdminCB, session: AsyncSession, settings: Settings) -> None:
    p = await ProductRepository(session).get(callback_data.item_id)
    if p is None:
        await call.answer("Не найден", show_alert=True)
        return
    await render(call, product_card(p, settings.currency) + f"\nСтатус: {p.status.value}"
                 + f"\nMini App: {'показан' if p.miniapp_visible else 'скрыт'}",
                 admin_product_actions(p, callback_data.page))


@router.callback_query(AdminCB.filter(F.section == "delete"))
async def delete(call: CallbackQuery, callback_data: AdminCB, session: AsyncSession) -> None:
    repo = ProductRepository(session)
    p = await repo.get(callback_data.item_id)
    if p is None or not await repo.soft_delete(p.id):
        await call.answer("Удалить можно только товар в наличии (не в резерве и не проданный)", show_alert=True)
        return
    await LogRepository(session).add("product_deleted", call.from_user.id, p.sku)
    await render(call, f"🗑 Товар <code>{p.sku}</code> удалён.", admin_back("products"))


@router.callback_query(AdminCB.filter(F.section == "price"))
async def price_start(call: CallbackQuery, callback_data: AdminCB, state: FSMContext) -> None:
    await state.set_state(EditPrice.price)
    await state.update_data(product_id=callback_data.item_id)
    await render(call, "💰 Введите новую цену:", admin_back("products"))


@router.message(StateFilter(EditPrice.price), F.text)
async def price_set(message: Message, state: FSMContext, session: AsyncSession, settings: Settings) -> None:
    price = parse_price(message.text)
    if price is None:
        await message.answer("❌ Некорректная цена.")
        return
    pid = (await state.get_data())["product_id"]
    await state.clear()
    if not await ProductRepository(session).set_price(pid, price):
        await message.answer("❌ Товар не найден.", reply_markup=admin_back("products"))
        return
    await LogRepository(session).add("price_changed", message.from_user.id, f"product={pid} price={price}")
    await message.answer(f"✅ Новая цена: {money(price, settings.currency)}", reply_markup=admin_back("products"))


@router.callback_query(AdminCB.filter(F.section == "miniapp_toggle"))
async def miniapp_toggle(call: CallbackQuery, callback_data: AdminCB, session: AsyncSession,
                         settings: Settings) -> None:
    p = await ProductRepository(session).get(callback_data.item_id)
    if p is None or p.status == ProductStatus.DELETED:
        await call.answer("Товар не найден", show_alert=True)
        return
    p.miniapp_visible = not p.miniapp_visible
    await LogRepository(session).add("product_miniapp_visible", call.from_user.id, f"{p.sku} -> {p.miniapp_visible}")
    await session.flush()
    await render(call, product_card(p, settings.currency) + f"\nСтатус: {p.status.value}"
                 + f"\nMini App: {'показан' if p.miniapp_visible else 'скрыт'}",
                 admin_product_actions(p, callback_data.page))
