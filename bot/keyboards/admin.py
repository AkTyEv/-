from __future__ import annotations

from aiogram.types import InlineKeyboardMarkup
from aiogram.utils.keyboard import InlineKeyboardBuilder

from database.models import Order, OrderStatus, OrderType, Product, Promocode
from utils.formatting import ORDER_ICONS

from utils.formatting import money

from .callbacks import AdminCB, AdminOrderCB, ConfirmCB, MenuCB


def admin_menu() -> InlineKeyboardMarkup:
    kb = InlineKeyboardBuilder()
    for text, section in [
        ("📊 Статистика", "stats"), ("🧾 Заказы на проверке", "orders_pending"),
        ("📦 К выдаче", "orders_paid"), ("📚 Все заказы", "orders_all"),
        ("➕ Добавить аккаунт", "add_product"), ("🗂 Каталог", "products"),
        ("👥 Пользователи", "users"), ("🎁 Промокоды", "promos"),
        ("📢 Рассылка", "broadcast"), ("📜 Журнал", "logs"), ("⭐ Отзывы", "reviews"), ("🚫 Блокировки", "bans"),
        ("💳 Реквизиты (KZT)", "manual_pay"), ("🎁 Подарки", "gifts"),
        ("₿ Криптозаявки", "crypto"),
    ]:
        kb.button(text=text, callback_data=AdminCB(section=section))
    kb.button(text="‹ Главное меню", callback_data=MenuCB(section="home"))
    kb.adjust(2, 2, 2, 2, 2, 2, 2, 1, 1)
    return kb.as_markup()


def admin_back(section: str = "menu") -> InlineKeyboardMarkup:
    kb = InlineKeyboardBuilder()
    kb.button(text="‹ Админ-панель", callback_data=AdminCB(section=section))
    return kb.as_markup()


def admin_orders(orders: list[Order], total: int, page: int, per_page: int, section: str) -> InlineKeyboardMarkup:
    kb = InlineKeyboardBuilder()
    for o in orders:
        icon = ORDER_ICONS.get(o.type, "📦")
        kb.button(text=f"{icon} #{o.id} · {money(o.total)} · {o.status.value}",
                  callback_data=AdminOrderCB(action="view", order_id=o.id))
    nav = 0
    if page > 0:
        kb.button(text="‹", callback_data=AdminCB(section=section, page=page - 1)); nav += 1
    if (page + 1) * per_page < total:
        kb.button(text="›", callback_data=AdminCB(section=section, page=page + 1)); nav += 1
    kb.button(text="‹ Админ-панель", callback_data=AdminCB(section="menu"))
    kb.adjust(*([1] * len(orders)), *([nav] if nav else []), 1)
    return kb.as_markup()


def admin_order_actions(o: Order) -> InlineKeyboardMarkup:
    kb = InlineKeyboardBuilder()
    if o.status in (OrderStatus.PENDING_PAYMENT, OrderStatus.AWAITING_CONFIRMATION):
        kb.button(text="✅ Подтвердить оплату", callback_data=AdminOrderCB(action="confirm", order_id=o.id))
        kb.button(text="⛔ Отклонить", callback_data=AdminOrderCB(action="reject", order_id=o.id))
        kb.button(text="📝 Отклонить с причиной", callback_data=AdminOrderCB(action="reject_reason", order_id=o.id))
    if o.status == OrderStatus.AWAITING_CONFIRMATION:
        kb.button(text="🔄 Запросить другой чек", callback_data=AdminOrderCB(action="receipt_again", order_id=o.id))
    kb.button(text="🧾 Чеки", callback_data=AdminOrderCB(action="receipts", order_id=o.id))
    if o.status == OrderStatus.PAID:
        label = {OrderType.STARS: "✅ Звёзды отправлены",
                 OrderType.GIFT: "🎁 Отметить как выполненный"}.get(o.type, "✅ Передано покупателю")
        kb.button(text=label, callback_data=AdminOrderCB(action="deliver", order_id=o.id))
    kb.button(text="‹ Админ-панель", callback_data=AdminCB(section="menu"))
    kb.adjust(1)
    return kb.as_markup()


def admin_products(products: list[Product], total: int, page: int, per_page: int) -> InlineKeyboardMarkup:
    kb = InlineKeyboardBuilder()
    for p in products:
        kb.button(text=f"{p.sku} · {p.country} · {money(p.price)} · {p.status.value}",
                  callback_data=AdminCB(section="product", item_id=p.id, page=page))
    nav = 0
    if page > 0:
        kb.button(text="‹", callback_data=AdminCB(section="products", page=page - 1)); nav += 1
    if (page + 1) * per_page < total:
        kb.button(text="›", callback_data=AdminCB(section="products", page=page + 1)); nav += 1
    kb.button(text="➕ Добавить", callback_data=AdminCB(section="add_product"))
    kb.button(text="‹ Админ-панель", callback_data=AdminCB(section="menu"))
    kb.adjust(*([1] * len(products)), *([nav] if nav else []), 2)
    return kb.as_markup()


def admin_product_actions(p: Product, page: int) -> InlineKeyboardMarkup:
    kb = InlineKeyboardBuilder()
    kb.button(text="💰 Изменить цену", callback_data=AdminCB(section="price", item_id=p.id))
    kb.button(text="🗑 Удалить", callback_data=AdminCB(section="delete", item_id=p.id))
    kb.button(text="‹ К каталогу", callback_data=AdminCB(section="products", page=page))
    kb.adjust(2, 1)
    return kb.as_markup()


def admin_promos(promos: list[Promocode]) -> InlineKeyboardMarkup:
    kb = InlineKeyboardBuilder()
    kb.button(text="➕ Создать промокод", callback_data=AdminCB(section="promo_new"))
    for p in promos:
        if p.is_active:
            kb.button(text=f"⛔ Отключить {p.code}", callback_data=AdminCB(section="promo_off", item_id=p.id))
    kb.button(text="‹ Админ-панель", callback_data=AdminCB(section="menu"))
    kb.adjust(1)
    return kb.as_markup()


def admin_users() -> InlineKeyboardMarkup:
    kb = InlineKeyboardBuilder()
    kb.button(text="🔍 Найти по ID", callback_data=AdminCB(section="user_find"))
    kb.button(text="‹ Админ-панель", callback_data=AdminCB(section="menu"))
    kb.adjust(1)
    return kb.as_markup()


def admin_user_actions(tg_id: int, banned: bool) -> InlineKeyboardMarkup:
    from .callbacks import BanCB
    kb = InlineKeyboardBuilder()
    kb.button(text="✅ Разблокировать" if banned else "🚫 Заблокировать",
              callback_data=BanCB(action="unban" if banned else "new", tg_id=tg_id))
    kb.button(text="🔎 Подробнее / история блокировок", callback_data=BanCB(action="view", tg_id=tg_id))
    kb.button(text="‹ Пользователи", callback_data=AdminCB(section="users"))
    kb.adjust(1)
    return kb.as_markup()


def yes_no(action: str) -> InlineKeyboardMarkup:
    kb = InlineKeyboardBuilder()
    kb.button(text="✅ Да", callback_data=ConfirmCB(action=action, ok=True))
    kb.button(text="✖️ Нет", callback_data=ConfirmCB(action=action, ok=False))
    kb.adjust(2)
    return kb.as_markup()


def skip_kb(action: str) -> InlineKeyboardMarkup:
    kb = InlineKeyboardBuilder()
    kb.button(text="⏭ Пропустить", callback_data=ConfirmCB(action=action, ok=False))
    kb.button(text="✖️ Отмена", callback_data=AdminCB(section="menu"))
    kb.adjust(2)
    return kb.as_markup()
