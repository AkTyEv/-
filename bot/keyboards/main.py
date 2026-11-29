from __future__ import annotations

from aiogram.types import InlineKeyboardMarkup, WebAppInfo
from aiogram.utils.keyboard import InlineKeyboardBuilder

from database.models import Order, OrderStatus, Product

from .callbacks import CatalogCB, MenuCB, OrderCB, ReviewCB, StarsCB

STAR_PACKS = [50, 100, 250, 500, 1000, 2500, 5000, 10000]


def back(section: str = "home", text: str = "‹ Назад") -> InlineKeyboardMarkup:
    kb = InlineKeyboardBuilder()
    kb.button(text=text, callback_data=MenuCB(section=section))
    return kb.as_markup()


def main_menu(is_admin: bool = False, miniapp_url: str = "") -> InlineKeyboardMarkup:
    kb = InlineKeyboardBuilder()
    if miniapp_url:
        kb.button(text="✨ Открыть Vladik shop", web_app=WebAppInfo(url=miniapp_url))
    kb.button(text="🛍 Магазин", callback_data=MenuCB(section="shop"))
    kb.button(text="⭐ Telegram Stars", callback_data=MenuCB(section="stars"))
    kb.button(text="📱 Telegram Accounts", callback_data=MenuCB(section="accounts"))
    kb.button(text="📦 Мои заказы", callback_data=OrderCB(action="list"))
    kb.button(text="👤 Профиль", callback_data=MenuCB(section="profile"))
    kb.button(text="🎁 Промокоды", callback_data=MenuCB(section="promo"))
    kb.button(text="⭐ Отзывы", callback_data=ReviewCB(action="list"))
    kb.button(text="💬 Поддержка", callback_data=MenuCB(section="support"))
    if is_admin:
        kb.button(text="🛠 Админ-панель", callback_data=MenuCB(section="admin"))
    kb.adjust(*([1] if miniapp_url else []), 1, 2, 2, 2, 2, 1)
    return kb.as_markup()


def shop_menu() -> InlineKeyboardMarkup:
    kb = InlineKeyboardBuilder()
    kb.button(text="⭐ Telegram Stars", callback_data=MenuCB(section="stars"))
    kb.button(text="📱 Telegram Accounts", callback_data=MenuCB(section="accounts"))
    kb.button(text="‹ Главное меню", callback_data=MenuCB(section="home"))
    kb.adjust(2, 1)
    return kb.as_markup()


def stars_packs() -> InlineKeyboardMarkup:
    kb = InlineKeyboardBuilder()
    for n in STAR_PACKS:
        kb.button(text=f"⭐ {n:,}".replace(",", " "), callback_data=StarsCB(action="pack", value=n))
    kb.button(text="✏️ Своё количество", callback_data=StarsCB(action="custom"))
    kb.button(text="‹ Главное меню", callback_data=MenuCB(section="home"))
    kb.adjust(2, 2, 2, 2, 1, 1)
    return kb.as_markup()


def stars_recipient(own_username: str | None) -> InlineKeyboardMarkup:
    kb = InlineKeyboardBuilder()
    if own_username:
        kb.button(text=f"🙋 Себе (@{own_username})", callback_data=StarsCB(action="self"))
    kb.button(text="‹ Назад", callback_data=MenuCB(section="stars"))
    kb.adjust(1)
    return kb.as_markup()


def confirm_kb(confirm_cb, cancel_section: str = "home") -> InlineKeyboardMarkup:
    kb = InlineKeyboardBuilder()
    kb.button(text="✅ Подтвердить заказ", callback_data=confirm_cb)
    kb.button(text="✖️ Отмена", callback_data=MenuCB(section=cancel_section))
    kb.adjust(1)
    return kb.as_markup()


def accounts_menu(countries: list[tuple[str, int]]) -> InlineKeyboardMarkup:
    kb = InlineKeyboardBuilder()
    kb.button(text="📋 Все аккаунты", callback_data=CatalogCB(action="list"))
    kb.button(text="🔍 Поиск", callback_data=CatalogCB(action="search"))
    for country, n in countries[:20]:
        kb.button(text=f"🌍 {country} · {n}", callback_data=CatalogCB(action="list", country=country[:20]))
    kb.button(text="‹ Главное меню", callback_data=MenuCB(section="home"))
    kb.adjust(2, *([2] * 10), 1)
    return kb.as_markup()


def product_list(products: list[Product], total: int, page: int, per_page: int, country: str,
                 currency_fmt) -> InlineKeyboardMarkup:
    kb = InlineKeyboardBuilder()
    for p in products:
        kb.button(text=f"{p.country} · {p.title[:28]} · {currency_fmt(p.price)}",
                  callback_data=CatalogCB(action="view", product_id=p.id, country=country, page=page))
    nav = []
    if page > 0:
        nav.append(("‹", CatalogCB(action="list", country=country, page=page - 1)))
    if (page + 1) * per_page < total:
        nav.append(("›", CatalogCB(action="list", country=country, page=page + 1)))
    for text, cb in nav:
        kb.button(text=text, callback_data=cb)
    kb.button(text="‹ К каталогу", callback_data=MenuCB(section="accounts"))
    kb.adjust(*([1] * len(products)), *([len(nav)] if nav else []), 1)
    return kb.as_markup()


def product_view(p: Product, country: str, page: int) -> InlineKeyboardMarkup:
    kb = InlineKeyboardBuilder()
    kb.button(text="🛒 Купить", callback_data=CatalogCB(action="buy", product_id=p.id))
    kb.button(text="‹ К списку", callback_data=CatalogCB(action="list", country=country, page=page))
    kb.adjust(1)
    return kb.as_markup()


def payment_methods(order: Order, providers) -> InlineKeyboardMarkup:
    kb = InlineKeyboardBuilder()
    for p in providers:
        kb.button(text=p.title, callback_data=OrderCB(action="pay", order_id=order.id, provider=p.name))
    kb.button(text="✖️ Отменить заказ", callback_data=OrderCB(action="cancel", order_id=order.id))
    kb.button(text="📦 Мои заказы", callback_data=OrderCB(action="list"))
    kb.adjust(1)
    return kb.as_markup()


def order_actions(order: Order, pay_url: str | None = None, provider: str | None = None,
                  can_review: bool = False) -> InlineKeyboardMarkup:
    kb = InlineKeyboardBuilder()
    if can_review:
        kb.button(text="⭐ Оставить отзыв", callback_data=ReviewCB(action="start", order_id=order.id))
    if order.status == OrderStatus.PENDING_PAYMENT:
        if pay_url:
            kb.button(text="💳 Перейти к оплате", url=pay_url)
        if provider == "manual":
            kb.button(text="✅ Я оплатил", callback_data=OrderCB(action="paid", order_id=order.id))
        elif provider:
            kb.button(text="🔄 Проверить оплату", callback_data=OrderCB(action="check", order_id=order.id))
        else:
            kb.button(text="💳 Выбрать способ оплаты", callback_data=OrderCB(action="methods", order_id=order.id))
        kb.button(text="✖️ Отменить заказ", callback_data=OrderCB(action="cancel", order_id=order.id))
    elif order.status in (OrderStatus.AWAITING_CONFIRMATION, OrderStatus.PAID):
        kb.button(text="🔄 Обновить статус", callback_data=OrderCB(action="view", order_id=order.id))
    kb.button(text="‹ Мои заказы", callback_data=OrderCB(action="list"))
    kb.adjust(1)
    return kb.as_markup()


def orders_list(orders: list[Order], total: int, page: int, per_page: int) -> InlineKeyboardMarkup:
    from utils.formatting import STATUS_LABELS
    kb = InlineKeyboardBuilder()
    for o in orders:
        icon = "⭐" if o.type.value == "stars" else "📱"
        kb.button(text=f"{icon} #{o.id} · {STATUS_LABELS[o.status]}", callback_data=OrderCB(action="view", order_id=o.id))
    nav = 0
    if page > 0:
        kb.button(text="‹", callback_data=OrderCB(action="list", page=page - 1)); nav += 1
    if (page + 1) * per_page < total:
        kb.button(text="›", callback_data=OrderCB(action="list", page=page + 1)); nav += 1
    kb.button(text="‹ Главное меню", callback_data=MenuCB(section="home"))
    kb.adjust(*([1] * len(orders)), *([nav] if nav else []), 1)
    return kb.as_markup()


def promo_menu(has_active: bool) -> InlineKeyboardMarkup:
    kb = InlineKeyboardBuilder()
    kb.button(text="✏️ Ввести промокод", callback_data=MenuCB(section="promo_enter"))
    if has_active:
        kb.button(text="🗑 Убрать промокод", callback_data=MenuCB(section="promo_clear"))
    kb.button(text="‹ Главное меню", callback_data=MenuCB(section="home"))
    kb.adjust(1)
    return kb.as_markup()


def support_kb(username: str) -> InlineKeyboardMarkup:
    kb = InlineKeyboardBuilder()
    kb.button(text="✉️ Написать в поддержку", url=f"https://t.me/{username.lstrip('@')}")
    kb.button(text="‹ Главное меню", callback_data=MenuCB(section="home"))
    kb.adjust(1)
    return kb.as_markup()
