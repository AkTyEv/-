"""Side effects after an invoice state was applied and committed."""
from __future__ import annotations

from config import Settings
from services.notifications import Notifier
from services.orders.fulfilment import deliver
from utils.formatting import DIV, money, plain_decimal
from utils.security import SecretBox

from .processing import Outcome


async def handle_outcome(outcome: Outcome, notifier: Notifier, box: SecretBox, settings: Settings) -> None:
    order, payment = outcome.order, outcome.payment
    if order is None:
        return
    crypto = f"{plain_decimal(payment.pay_amount)} {payment.pay_asset}" if payment and payment.pay_amount else "—"
    if outcome.kind == "delivered":
        await deliver(order, notifier, box, settings)
    elif outcome.kind == "closed":
        await notifier.send(order.user.telegram_id,
                            f"⌛ Счёт xRocket по заказу #{order.id} закрыт без оплаты. Заказ отменён, резерв снят.")
    elif outcome.kind in ("late_payment", "amount_mismatch", "partially_paid"):
        title = {"late_payment": "⚠️ Оплата пришла по уже закрытому заказу — нужен возврат или ручная выдача",
                 "amount_mismatch": "⚠️ Сумма/валюта оплаты не совпадает со счётом — заказ НЕ выдан",
                 "partially_paid": "⚠️ Счёт оплачен частично — заказ НЕ выдан"}[outcome.kind]
        await notifier.admins(f"{title}\n{DIV}\nЗаказ #{order.id} · {money(order.total)}\n"
                              f"Криптосумма: {crypto}\nInvoice: <code>{payment.external_id if payment else '—'}</code>\n"
                              f"Покупатель: <code>{order.user.telegram_id}</code>")
        if outcome.kind == "partially_paid":
            await notifier.send(order.user.telegram_id,
                                f"⚠️ Счёт по заказу #{order.id} оплачен не полностью. Обратитесь в поддержку.")
