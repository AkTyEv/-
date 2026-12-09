from __future__ import annotations

from decimal import Decimal
from html import escape

from database.models import Order, OrderStatus, OrderType, Product

STATUS_LABELS = {
    OrderStatus.PENDING_PAYMENT: "🕓 Ожидает оплаты",
    OrderStatus.AWAITING_CONFIRMATION: "🔎 Ожидает подтверждения оплаты",
    OrderStatus.PAID: "💎 Оплачен · выполняется",
    OrderStatus.COMPLETED: "✅ Выполнен",
    OrderStatus.CANCELLED: "✖️ Отменён",
    OrderStatus.EXPIRED: "⌛ Истёк",
}

DIV = "━━━━━━━━━━━━━━━━"


CURRENCY_SYMBOL = "₸"


def money(value: Decimal | int | float, currency: str | None = None) -> str:
    """Format an amount in Kazakhstani tenge. `currency` is kept for call compatibility and ignored."""
    v = Decimal(str(value)).quantize(Decimal("0.01"))
    s = f"{v:,.2f}".replace(",", " ")
    if s.endswith(".00"):
        s = s[:-3]
    return f"{s} {CURRENCY_SYMBOL}"


def plain_decimal(value) -> str:
    """Crypto amounts without exponent or trailing zeros: Decimal('32.6894000000') -> '32.6894'."""
    if value is None:
        return ""
    d = Decimal(str(value)).normalize()
    return format(d, "f")


def h(text: str | None) -> str:
    return escape(text or "", quote=False)


def product_card(p: Product, currency: str) -> str:
    lines = [
        f"📱 <b>{h(p.title)}</b>",
        DIV,
        f"🌍 Страна: <b>{h(p.country)}</b>",
    ]
    if p.region:
        lines.append(f"📍 Регион: {h(p.region)}")
    if p.category:
        lines.append(f"🗂 Категория: {h(p.category.emoji)} {h(p.category.name)}")
    if p.characteristics:
        lines.append(f"⚙️ Характеристики: {h(p.characteristics)}")
    if p.description:
        lines += ["", f"<i>{h(p.description)}</i>"]
    lines += [
        DIV,
        f"💰 Цена: <b>{money(p.price, currency)}</b>",
        f"🆔 ID: <code>{h(p.sku)}</code>",
        "🟢 В наличии" if p.status.value == "available" else "🔴 Нет в наличии",
    ]
    return "\n".join(lines)


ORDER_ICONS = {OrderType.STARS: "⭐", OrderType.ACCOUNT: "📱", OrderType.GIFT: "🎁"}


def gift_line(g) -> str:
    """'💝 Сердце — 15 Stars — 120 ₸' (catalog row)."""
    return f"{g.emoji} {g.title} — {g.stars} Stars — {money(g.price)}"


def order_title(o: Order) -> str:
    if o.type == OrderType.STARS:
        return f"⭐ {o.stars_amount:,} Stars → @{h(o.recipient_username)}".replace(",", " ")
    if o.type == OrderType.GIFT:
        return f"{h(o.gift_title or '🎁 Подарок')} · {o.stars_amount} Stars → @{h(o.recipient_username)}"
    title = o.product.title if o.product else "аккаунт"
    return f"📱 {h(title)}"


def order_card(o: Order) -> str:
    lines = [
        f"📦 <b>Заказ #{o.id}</b>",
        DIV,
        order_title(o),
    ]
    if o.type == OrderType.ACCOUNT and o.product:
        lines.append(f"🆔 Товар: <code>{h(o.product.sku)}</code>")
    lines.append(f"💵 Сумма: {money(o.amount, o.currency)}")
    if o.discount and o.discount > 0:
        lines.append(f"🎁 Скидка: −{money(o.discount, o.currency)}")
    lines += [
        f"💳 К оплате: <b>{money(o.total, o.currency)}</b>",
        f"📊 Статус: {STATUS_LABELS[o.status]}",
        f"🗓 Создан: {o.created_at:%d.%m.%Y %H:%M} UTC",
    ]
    if o.status == OrderStatus.PENDING_PAYMENT and o.expires_at:
        lines.append(f"⏳ Оплатить до: {o.expires_at:%d.%m.%Y %H:%M} UTC")
    return "\n".join(lines)


def stars_line(rating: int) -> str:
    rating = max(0, min(5, int(rating)))
    return "★" * rating + "☆" * (5 - rating)


def reviewer_name(user) -> str:
    if user is None:
        return "Покупатель"
    return h(user.first_name or (("@" + user.username) if user.username else "Покупатель"))


def review_block(r) -> str:
    lines = [f"{stars_line(r.rating)}  <b>{reviewer_name(r.user)}</b> · {r.created_at:%d.%m.%Y}"]
    if r.text:
        lines.append(f"<i>{h(r.text)}</i>")
    return "\n".join(lines)
