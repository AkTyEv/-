"""Order lifecycle: creation, reservation, payment confirmation and fulfilment.

All methods only flush; the caller owns the transaction (commit/rollback).
Every state change uses compare-and-set UPDATEs, so repeated callbacks,
double taps or concurrent admins can never apply an operation twice.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import timedelta
from decimal import ROUND_HALF_UP, Decimal

from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from config import Settings
from database.models import (
    ACTIVE_ORDER_STATUSES, Order, OrderStatus, OrderType, Payment, PaymentStatus, Promocode, ReceiptStatus,
    Transaction, TransactionType, User, utcnow,
)
from database.repositories import (
    GiftRepository, LogRepository, OrderRepository, ProductRepository, PromocodeRepository, ReceiptRepository,
)
from services.bans import BanService

MAX_ACTIVE_ORDERS = 5
CENT = Decimal("0.01")


class OrderError(Exception):
    """Business rule violation with a user-friendly message."""


@dataclass
class Quote:
    amount: Decimal
    discount: Decimal
    total: Decimal
    promocode: Promocode | None


@dataclass
class ConfirmResult:
    order: Order
    applied: bool  # False if payment had already been processed


def promo_is_valid(promo: Promocode | None) -> bool:
    if promo is None or not promo.is_active:
        return False
    if promo.expires_at and promo.expires_at < utcnow():
        return False
    if promo.max_uses and promo.used_count >= promo.max_uses:
        return False
    return True


class OrderService:
    def __init__(self, session: AsyncSession, settings: Settings):
        self.s = session
        self.settings = settings
        self.orders = OrderRepository(session)
        self.products = ProductRepository(session)
        self.promos = PromocodeRepository(session)
        self.logs = LogRepository(session)

    # ---------- pricing ----------
    def stars_price(self, stars: int) -> Decimal:
        return (self.settings.star_price * stars).quantize(CENT, ROUND_HALF_UP)

    async def quote(self, user: User, amount: Decimal) -> Quote:
        promo = user.active_promocode
        if promo_is_valid(promo) and not await self.promos.used_by(promo.id, user.id):
            discount = (amount * promo.discount_percent / 100).quantize(CENT, ROUND_HALF_UP)
            total = max(amount - discount, CENT)
            return Quote(amount, amount - total, total, promo)
        return Quote(amount, Decimal("0"), amount, None)

    # ---------- creation ----------
    async def _guard(self, user: User) -> None:
        if await BanService(self.s).active_ban(user.telegram_id) is not None:
            raise OrderError("Доступ к покупкам ограничен.")
        if await self.orders.count_active_for_user(user.id) >= MAX_ACTIVE_ORDERS:
            raise OrderError("У вас слишком много неоплаченных заказов. Оплатите или отмените их.")

    async def _insert(self, order: Order) -> Order:
        try:
            async with self.s.begin_nested():
                self.s.add(order)
                await self.s.flush()
        except IntegrityError:
            existing = await self.orders.by_idempotency(order.idempotency_key)
            if existing is None:
                raise
            return existing
        await self.s.refresh(order)
        return order

    async def create_stars_order(self, user: User, stars: int, recipient: str, idem_key: str) -> Order:
        if existing := await self.orders.by_idempotency(idem_key):
            return existing
        if not (self.settings.stars_min <= stars <= self.settings.stars_max):
            raise OrderError(f"Количество звёзд: от {self.settings.stars_min} до {self.settings.stars_max}.")
        await self._guard(user)
        q = await self.quote(user, self.stars_price(stars))
        order = await self._insert(Order(
            user_id=user.id, type=OrderType.STARS, stars_amount=stars, recipient_username=recipient,
            amount=q.amount, discount=q.discount, total=q.total, currency=self.settings.currency,
            promocode_id=q.promocode.id if q.promocode else None, idempotency_key=idem_key,
            expires_at=utcnow() + timedelta(minutes=self.settings.reservation_minutes),
        ))
        await self.logs.add("order_created", user.telegram_id, f"order={order.id} stars={stars} to=@{recipient}")
        return order

    async def create_account_order(self, user: User, product_id: int, idem_key: str) -> Order:
        if existing := await self.orders.by_idempotency(idem_key):
            return existing
        await self._guard(user)
        product = await self.products.get(product_id)
        if product is None:
            raise OrderError("Товар не найден.")
        until = utcnow() + timedelta(minutes=self.settings.reservation_minutes)
        if not await self.products.try_reserve(product_id, until):
            raise OrderError("Этот аккаунт уже зарезервирован или продан другим покупателем.")
        await self.s.refresh(product)
        q = await self.quote(user, product.price)
        order = await self._insert(Order(
            user_id=user.id, type=OrderType.ACCOUNT, product_id=product.id,
            amount=q.amount, discount=q.discount, total=q.total, currency=self.settings.currency,
            promocode_id=q.promocode.id if q.promocode else None, idempotency_key=idem_key, expires_at=until,
        ))
        await self.logs.add("order_created", user.telegram_id, f"order={order.id} product={product.sku}")
        return order

    async def create_gift_order(self, user: User, gift_id: int, recipient: str, idem_key: str,
                                expected_price: Decimal | None = None) -> Order:
        """Order a Telegram gift for `recipient`. The gift is sent manually by an admin after payment.

        `expected_price` is the price the buyer saw on the confirmation screen; if the admin changed the
        price in the meantime the order is refused, so the buyer never pays an amount they did not see.
        """
        if existing := await self.orders.by_idempotency(idem_key):
            return existing
        await self._guard(user)
        gift = await GiftRepository(self.s).get(gift_id)
        if gift is None or not gift.is_active:
            raise OrderError("Этот подарок сейчас недоступен.")
        if expected_price is not None and gift.price != expected_price:
            raise OrderError("Цена подарка изменилась. Проверьте заказ ещё раз.")
        q = await self.quote(user, gift.price)
        order = await self._insert(Order(
            user_id=user.id, type=OrderType.GIFT, gift_id=gift.id, gift_title=gift.label[:80],
            stars_amount=gift.stars, recipient_username=recipient,
            amount=q.amount, discount=q.discount, total=q.total, currency=self.settings.currency,
            promocode_id=q.promocode.id if q.promocode else None, idempotency_key=idem_key,
            expires_at=utcnow() + timedelta(minutes=self.settings.reservation_minutes),
        ))
        await self.logs.add("order_created", user.telegram_id,
                            f"order={order.id} gift={gift.id} {gift.label} stars={gift.stars} to=@{recipient}")
        return order

    # ---------- payment ----------
    async def attach_payment(self, order: Order, provider: str, external_id: str, pay_url: str | None,
                             pay_asset: str | None = None, pay_amount: Decimal | None = None,
                             exchange_rate: Decimal | None = None) -> Payment:
        return await self.orders.add_payment(Payment(
            order_id=order.id, provider=provider, external_id=external_id, pay_url=pay_url,
            amount=order.total, currency=order.currency, pay_asset=pay_asset, pay_amount=pay_amount,
            exchange_rate=exchange_rate))

    async def report_manual_payment(self, order: Order) -> bool:
        """Buyer says they made a bank transfer. Moves PENDING_PAYMENT -> AWAITING_CONFIRMATION only.

        Never confirms anything. Self-contained checks (callers may add their own):
          * the buyer is not banned;
          * the latest payment is a pending manual (bank transfer) payment;
          * its amount/currency equal the order total.
        Returns False if the order is not awaiting payment anymore (repeated tap, cancelled, expired).
        Raises OrderError when a rule is violated.
        """
        if await BanService(self.s).active_ban(order.user.telegram_id) is not None:
            raise OrderError("Доступ к покупкам ограничен.")
        payment = await self.orders.latest_payment(order.id)
        if payment is None or payment.provider != "manual" or payment.status != PaymentStatus.PENDING:
            raise OrderError("Сначала выберите оплату переводом по реквизитам.")
        if payment.amount != order.total or payment.currency != order.currency:
            raise OrderError("Сумма счёта не совпадает с заказом. Обратитесь в поддержку.")
        ok = await self.orders.transition(order.id, [OrderStatus.PENDING_PAYMENT], OrderStatus.AWAITING_CONFIRMATION)
        if ok:
            await self.logs.add("payment_reported", order.user.telegram_id, f"order={order.id}")
            await self.s.refresh(order)
        return ok

    async def cancel_unconfirmed(self, order_id: int, reason: str) -> Order | None:
        """Close a bank-transfer order that no admin confirmed in time: releases the reserved product.

        Used by the background worker after MANUAL_CONFIRMATION_TIMEOUT_HOURS. Compare-and-set, so it
        cannot race with an admin decision: whichever happens first wins, the other becomes a no-op.
        """
        order = await self.orders.get(order_id)
        if order is None:
            return None
        if not await self.orders.transition(order.id, [OrderStatus.AWAITING_CONFIRMATION], OrderStatus.CANCELLED):
            return None
        await self._release(order)
        payment = await self.orders.latest_payment(order.id)
        if payment:
            await self.orders.set_payment_status(payment.id, PaymentStatus.PENDING, PaymentStatus.REJECTED)
        await ReceiptRepository(self.s).close_open(order.id, ReceiptStatus.REJECTED, None, "confirmation timeout")
        await self.logs.add("manual_payment_timeout", None, f"order={order.id} reason={reason}")
        await self.s.refresh(order)
        return order

    async def confirm_payment(self, order_id: int, payment: Payment | None, actor: int | None) -> ConfirmResult:
        order = await self.orders.get(order_id)
        if order is None:
            raise OrderError("Заказ не найден.")
        if payment is not None and not await self.orders.set_payment_status(
                payment.id, PaymentStatus.PENDING, PaymentStatus.CONFIRMED, actor):
            await self.s.refresh(order)
            return ConfirmResult(order, False)

        # Every paid order waits for manual hand-over by an operator (no automatic credential delivery)
        if not await self.orders.transition(order.id, ACTIVE_ORDER_STATUSES, OrderStatus.PAID):
            # Order was already processed, cancelled or expired. Do not apply twice.
            await self.s.refresh(order)
            return ConfirmResult(order, False)

        if order.type == OrderType.ACCOUNT and order.product_id:
            if not await self.products.mark_sold(order.product_id):
                raise OrderError("Товар не находится в резерве — подтверждение невозможно.")

        self.s.add(Transaction(user_id=order.user_id, order_id=order.id,
                               payment_id=payment.id if payment else None, type=TransactionType.PAYMENT,
                               amount=order.total, currency=order.currency, description=f"Order #{order.id}"))
        if order.promocode_id:
            await self.promos.consume(order.promocode_id, order.user_id, order.id)
            user = order.user
            if user.active_promocode_id == order.promocode_id:
                user.active_promocode_id = None
        await ReceiptRepository(self.s).close_open(order.id, ReceiptStatus.ACCEPTED, actor, "payment confirmed")
        await self.logs.add("payment_confirmed", actor, f"order={order.id} total={order.total} {order.currency}")
        await self.s.flush()
        await self.s.refresh(order)
        return ConfirmResult(order, True)

    async def reject_payment(self, order_id: int, actor: int, reason: str = "") -> Order | None:
        order = await self.orders.get(order_id)
        if order is None:
            return None
        if not await self.orders.transition(order.id, ACTIVE_ORDER_STATUSES, OrderStatus.CANCELLED):
            return None
        await self._release(order)
        payment = await self.orders.latest_payment(order.id)
        if payment:
            await self.orders.set_payment_status(payment.id, PaymentStatus.PENDING, PaymentStatus.REJECTED, actor)
        await ReceiptRepository(self.s).close_open(order.id, ReceiptStatus.REJECTED, actor, reason or "payment rejected")
        await self.logs.add("payment_rejected", actor, f"order={order.id}" + (f" reason={reason}" if reason else ""))
        await self.s.refresh(order)
        return order

    async def complete_manual(self, order_id: int, actor: int) -> Order | None:
        """Operator confirms the paid order was handed over (stars sent / account transferred)."""
        order = await self.orders.get(order_id)
        if order is None:
            return None
        if not await self.orders.transition(order.id, [OrderStatus.PAID], OrderStatus.COMPLETED):
            return None
        if order.type == OrderType.STARS:
            await self.logs.add("stars_delivered", actor, f"order={order.id} stars={order.stars_amount}")
        elif order.type == OrderType.GIFT:
            await self.logs.add("gift_delivered", actor, f"order={order.id} gift={order.gift_id} "
                                                         f"to=@{order.recipient_username}")
        else:
            await self.logs.add("account_handed_over", actor, f"order={order.id} product={order.product_id}")
        await self.s.refresh(order)
        return order

    complete_stars = complete_manual  # backwards-compatible name

    # ---------- cancellation / expiry ----------
    async def _release(self, order: Order) -> None:
        if order.type == OrderType.ACCOUNT and order.product_id:
            await self.products.release(order.product_id)

    async def cancel_by_user(self, order_id: int, user: User) -> bool:
        order = await self.orders.get_for_user(order_id, user.id)
        if order is None:
            return False
        if not await self.orders.transition(order.id, [OrderStatus.PENDING_PAYMENT], OrderStatus.CANCELLED):
            return False
        await self._release(order)
        payment = await self.orders.latest_payment(order.id)
        if payment:
            await self.orders.set_payment_status(payment.id, PaymentStatus.PENDING, PaymentStatus.EXPIRED)
        await self.logs.add("order_cancelled", user.telegram_id, f"order={order.id}")
        return True

    async def close_unpaid(self, order_id: int, to: OrderStatus, actor: int | None, reason: str) -> bool:
        """Provider reported the invoice expired/cancelled: close a still-unpaid order and free the product."""
        order = await self.orders.get(order_id)
        if order is None:
            return False
        if not await self.orders.transition(order.id, ACTIVE_ORDER_STATUSES, to):
            return False
        await self._release(order)
        await self.logs.add(f"order_{to.value}", actor, f"order={order.id} reason={reason}")
        await self.s.refresh(order)
        return True

    async def expire_stale(self) -> list[Order]:
        expired = []
        for order in await self.orders.expired_candidates():
            if await self.orders.transition(order.id, [OrderStatus.PENDING_PAYMENT], OrderStatus.EXPIRED):
                await self._release(order)
                payment = await self.orders.latest_payment(order.id)
                if payment:
                    await self.orders.set_payment_status(payment.id, PaymentStatus.PENDING, PaymentStatus.EXPIRED)
                await self.logs.add("order_expired", None, f"order={order.id}")
                expired.append(order)
        return expired
