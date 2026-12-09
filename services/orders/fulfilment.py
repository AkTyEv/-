"""Messages and actions that follow a confirmed payment.

Automatic delivery of account credentials (logins, passwords, sessions, 2FA codes) has been
removed from the project: every paid order is handed over manually by an operator, who then
marks it completed. The buyer only receives a confirmation with the order number.
"""
from __future__ import annotations

from aiogram.utils.keyboard import InlineKeyboardBuilder

from config import Settings
from database.models import Order, OrderType
from services.fragment import stars_purchase_url
from services.notifications import Notifier
from utils.formatting import DIV, h, money, order_title
from utils.security import SecretBox


async def deliver(order: Order, notifier: Notifier, box: SecretBox | None, settings: Settings) -> None:
    """`box` is accepted for call compatibility and intentionally unused: no secrets are ever sent."""
    from bot.keyboards.callbacks import AdminOrderCB

    user = order.user
    if order.type == OrderType.GIFT:
        # Telegram gifts are NEVER sent automatically: an admin sends it by hand and marks the order done.
        await notifier.send(user.telegram_id, (
            f"✅ <b>Оплата подтверждена · заказ #{order.id}</b>\n{DIV}\n{order_title(order)}\n\n"
            "🎁 Подарок будет отправлен получателю вручную в ближайшее время. "
            "Мы пришлём уведомление, когда заказ будет выполнен."))
        kb = InlineKeyboardBuilder()
        kb.button(text="🎁 Отметить как выполненный", callback_data=AdminOrderCB(action="deliver", order_id=order.id))
        kb.adjust(1)
        await notifier.admins((
            f"🎁 <b>Оплачен подарок — отправьте вручную · заказ #{order.id}</b>\n{DIV}\n"
            f"Подарок: <b>{h(order.gift_title or '—')}</b>\n"
            f"Stars: <b>{order.stars_amount}</b>\n"
            f"Сумма: <b>{money(order.total, order.currency)}</b>\n"
            f"Получатель: <b>@{h(order.recipient_username)}</b>\n"
            f"Покупатель: <code>{user.telegram_id}</code> {('@' + h(user.username)) if user.username else ''}\n\n"
            "Отправьте подарок получателю в Telegram и нажмите «🎁 Отметить как выполненный»."), kb.as_markup())
        return
    if order.type == OrderType.ACCOUNT:
        await notifier.send(user.telegram_id, (
            f"✅ <b>Оплата подтверждена · заказ #{order.id}</b>\n{DIV}\n{order_title(order)}\n\n"
            "Менеджер свяжется с вами для передачи заказа. Сохраните номер заказа — "
            "он понадобится при обращении в поддержку."))
        kb = InlineKeyboardBuilder()
        kb.button(text="✅ Передано покупателю", callback_data=AdminOrderCB(action="deliver", order_id=order.id))
        kb.adjust(1)
        product = order.product
        await notifier.admins((
            f"📱 <b>Оплачен заказ #{order.id} — нужна ручная передача</b>\n{DIV}\n"
            f"Товар: {h(product.title) if product else '—'} · <code>{h(product.sku) if product else '—'}</code>\n"
            f"Покупатель: <code>{user.telegram_id}</code> {('@' + h(user.username)) if user.username else ''}\n"
            f"Оплачено: {money(order.total, order.currency)}\n\n"
            "Свяжитесь с покупателем, передайте заказ и нажмите «Передано покупателю»."), kb.as_markup())
        return

    await notifier.send(user.telegram_id, (
        f"✅ <b>Оплата подтверждена · заказ #{order.id}</b>\n{DIV}\n{order_title(order)}\n\n"
        "⭐ Звёзды отправляются через официальный сервис Fragment. "
        "Вы получите уведомление сразу после зачисления."))
    kb = InlineKeyboardBuilder()
    kb.button(text="🌐 Открыть Fragment", url=stars_purchase_url(
        settings.fragment_stars_url, order.recipient_username or "", order.stars_amount or 0))
    kb.button(text="✅ Звёзды отправлены", callback_data=AdminOrderCB(action="deliver", order_id=order.id))
    kb.adjust(1)
    await notifier.admins((
        f"⭐ <b>Нужно отправить звёзды · заказ #{order.id}</b>\n{DIV}\n"
        f"Получатель: @{h(order.recipient_username)}\nКоличество: <b>{order.stars_amount}</b>\n"
        f"Оплачено: {money(order.total, order.currency)}\n\n"
        "Купите звёзды на Fragment для получателя и нажмите «Звёзды отправлены»."), kb.as_markup())
