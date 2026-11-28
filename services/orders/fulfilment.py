"""Messages and actions that follow a confirmed payment."""
from __future__ import annotations

from aiogram.utils.keyboard import InlineKeyboardBuilder

from bot.keyboards.reviews import review_prompt
from config import Settings
from database.models import Order, OrderType
from services.fragment import stars_purchase_url
from services.notifications import Notifier
from utils.formatting import DIV, h, money, order_title
from utils.security import SecretBox


async def deliver(order: Order, notifier: Notifier, box: SecretBox, settings: Settings) -> None:
    user_tg = order.user.telegram_id
    if order.type == OrderType.ACCOUNT and order.product:
        secret = box.decrypt(order.product.secret_data)
        await notifier.send(user_tg, (
            f"✅ <b>Оплата подтверждена · заказ #{order.id}</b>\n{DIV}\n"
            f"{order_title(order)}\n🆔 <code>{h(order.product.sku)}</code>\n\n"
            f"🔐 <b>Данные для входа:</b>\n<tg-spoiler>{h(secret)}</tg-spoiler>\n\n"
            "⚠️ Сразу смените пароль и включите двухэтапную аутентификацию. "
            "Никому не передавайте эти данные."))
        await notifier.send(user_tg, "⭐ Будем рады вашему отзыву о покупке!", review_prompt(order.id))
        return

    await notifier.send(user_tg, (
        f"✅ <b>Оплата подтверждена · заказ #{order.id}</b>\n{DIV}\n{order_title(order)}\n\n"
        "⭐ Звёзды отправляются через официальный сервис Fragment. "
        "Вы получите уведомление сразу после зачисления."))
    from bot.keyboards.callbacks import AdminOrderCB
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
