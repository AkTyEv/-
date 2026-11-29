from __future__ import annotations

import uuid

from aiogram import F, Router
from aiogram.filters import StateFilter
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, Message
from sqlalchemy.ext.asyncio import AsyncSession

from bot.handlers.orders import show_payment_methods
from bot.keyboards.callbacks import CatalogCB, MenuCB
from bot.keyboards.main import accounts_menu, back, confirm_kb, product_list, product_view
from bot.states import AccountBuy, CatalogFlow
from bot.ui import render
from config import Settings
from database.models import ProductStatus, User
from database.repositories import ProductRepository
from services.orders.service import OrderError, OrderService
from utils.formatting import DIV, h, money, product_card
from utils.validators import clean_text

router = Router(name="accounts")
PER_PAGE = 6


@router.callback_query(MenuCB.filter(F.section == "accounts"))
async def accounts_home(call: CallbackQuery, state: FSMContext, session: AsyncSession) -> None:
    await state.clear()
    countries = await ProductRepository(session).countries()
    total = sum(n for _, n in countries)
    text = (f"📱 <b>Telegram Accounts</b>\n{DIV}\n"
            f"В наличии: <b>{total}</b> аккаунтов из <b>{len(countries)}</b> стран.\n\n"
            "Фильтруйте по стране или воспользуйтесь поиском 👇")
    await render(call, text, accounts_menu(countries))


async def _render_list(event, session: AsyncSession, settings: Settings, country: str, page: int,
                       text_query: str | None = None) -> None:
    items, total = await ProductRepository(session).search(
        country=country or None, text=text_query, offset=page * PER_PAGE, limit=PER_PAGE)
    pages = max(1, (total + PER_PAGE - 1) // PER_PAGE)
    title = f"🌍 {h(country)}" if country else (f"🔍 «{h(text_query)}»" if text_query else "📋 Все аккаунты")
    text = f"<b>{title}</b>\n{DIV}\n"
    text += f"Найдено: <b>{total}</b> · стр. {page + 1}/{pages}" if total else "Ничего не найдено 😔"
    fmt = lambda v: money(v, settings.currency)  # noqa: E731
    await render(event, text, product_list(items, total, page, PER_PAGE, country, fmt))


@router.callback_query(CatalogCB.filter(F.action == "list"))
async def catalog_list(call: CallbackQuery, callback_data: CatalogCB, session: AsyncSession,
                       settings: Settings) -> None:
    await _render_list(call, session, settings, callback_data.country, max(0, callback_data.page))


@router.callback_query(CatalogCB.filter(F.action == "search"))
async def catalog_search(call: CallbackQuery, state: FSMContext) -> None:
    await state.set_state(CatalogFlow.search)
    await render(call, "🔍 Введите запрос: страна, регион, характеристика или ID товара (ACC-…)", back("accounts"))


@router.message(StateFilter(CatalogFlow.search), F.text)
async def catalog_search_query(message: Message, state: FSMContext, session: AsyncSession,
                               settings: Settings) -> None:
    query = clean_text(message.text, 64)
    if not query:
        await message.answer("Запрос должен быть от 1 до 64 символов.")
        return
    await state.clear()
    await _render_list(message, session, settings, "", 0, query)


@router.callback_query(CatalogCB.filter(F.action == "view"))
async def catalog_view(call: CallbackQuery, callback_data: CatalogCB, session: AsyncSession,
                       settings: Settings) -> None:
    product = await ProductRepository(session).get(callback_data.product_id)
    if product is None or product.status != ProductStatus.AVAILABLE:
        await call.answer("Товар уже недоступен", show_alert=True)
        return
    await render(call, product_card(product, settings.currency),
                 product_view(product, callback_data.country, callback_data.page))


@router.callback_query(CatalogCB.filter(F.action == "buy"))
async def catalog_buy(call: CallbackQuery, callback_data: CatalogCB, state: FSMContext, user: User,
                      session: AsyncSession, settings: Settings) -> None:
    product = await ProductRepository(session).get(callback_data.product_id)
    if product is None or product.status != ProductStatus.AVAILABLE:
        await call.answer("Товар уже недоступен", show_alert=True)
        return
    q = await OrderService(session, settings).quote(user, product.price)
    await state.set_state(AccountBuy.confirm)
    await state.update_data(product_id=product.id, nonce=uuid.uuid4().hex)
    lines = [f"🧾 <b>Подтверждение заказа</b>\n{DIV}", f"📱 {h(product.title)}",
             f"🌍 {h(product.country)}{(' · ' + h(product.region)) if product.region else ''}",
             f"🆔 <code>{h(product.sku)}</code>", f"💵 Цена: {money(q.amount, settings.currency)}"]
    if q.promocode:
        lines.append(f"🎁 Промокод {h(q.promocode.code)}: −{money(q.discount, settings.currency)}")
    lines += [f"{DIV}\n💳 <b>Итого: {money(q.total, settings.currency)}</b>",
              f"\n🔒 После подтверждения аккаунт будет зарезервирован за вами на {settings.reservation_minutes} мин."]
    await render(call, "\n".join(lines), confirm_kb(CatalogCB(action="confirm", product_id=product.id), "accounts"))


@router.callback_query(StateFilter(AccountBuy.confirm), CatalogCB.filter(F.action == "confirm"))
async def catalog_confirm(call: CallbackQuery, callback_data: CatalogCB, state: FSMContext, user: User,
                          session: AsyncSession, settings: Settings, payments) -> None:
    data = await state.get_data()
    if data.get("product_id") != callback_data.product_id:
        await call.answer("Сессия устарела", show_alert=True)
        return
    try:
        order = await OrderService(session, settings).create_account_order(
            user, callback_data.product_id, f"acc:{user.id}:{data['nonce']}")
    except OrderError as e:
        await state.clear()
        await render(call, f"❌ {h(str(e))}", back("accounts"))
        return
    await state.clear()
    await show_payment_methods(call, order, payments, session, settings)


@router.callback_query(CatalogCB.filter(F.action == "confirm"))
async def catalog_confirm_stale(call: CallbackQuery) -> None:
    await call.answer("Этот заказ уже оформлен или устарел. Откройте «Мои заказы».", show_alert=True)
