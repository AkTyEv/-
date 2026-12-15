"""ORM entities. All datetimes are naive UTC."""
from __future__ import annotations

import enum
from datetime import datetime
from decimal import Decimal

from sqlalchemy import (
    BigInteger, Boolean, CheckConstraint, DateTime, Enum, ForeignKey, Index, Integer,
    Numeric, String, Text, UniqueConstraint, text,
)
from sqlalchemy.sql.expression import false as sa_false
from sqlalchemy.orm import Mapped, mapped_column, relationship

from .base import Base, TimestampMixin, utcnow

Money = Numeric(14, 2)


class ProductStatus(str, enum.Enum):
    AVAILABLE = "available"
    RESERVED = "reserved"
    SOLD = "sold"
    DELETED = "deleted"


class DeliveryMode(str, enum.Enum):
    # The only supported mode: an operator hands the item over manually after payment.
    # Automatic delivery of logins/passwords/sessions/2FA codes was removed from the project.
    MANUAL = "manual"


class OrderType(str, enum.Enum):
    STARS = "stars"
    ACCOUNT = "account"
    GIFT = "gift"      # Telegram gift, sent manually by an admin after payment


class OrderStatus(str, enum.Enum):
    PENDING_PAYMENT = "pending_payment"        # created, waiting for user payment
    AWAITING_CONFIRMATION = "awaiting_confirmation"  # user reported manual payment
    PAID = "paid"                              # paid, waiting for fulfilment (stars)
    COMPLETED = "completed"
    CANCELLED = "cancelled"
    EXPIRED = "expired"


ACTIVE_ORDER_STATUSES = (OrderStatus.PENDING_PAYMENT, OrderStatus.AWAITING_CONFIRMATION)


class PaymentStatus(str, enum.Enum):
    PENDING = "pending"
    CONFIRMED = "confirmed"
    REJECTED = "rejected"
    EXPIRED = "expired"


class TransactionType(str, enum.Enum):
    PAYMENT = "payment"
    REFUND = "refund"


def _enum(e: type[enum.Enum]) -> Enum:
    return Enum(e, values_callable=lambda x: [i.value for i in x], native_enum=False, length=32)


class User(TimestampMixin, Base):
    __tablename__ = "users"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    telegram_id: Mapped[int] = mapped_column(BigInteger, unique=True, index=True, nullable=False)
    username: Mapped[str | None] = mapped_column(String(64))
    first_name: Mapped[str | None] = mapped_column(String(128))
    is_banned: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    active_promocode_id: Mapped[int | None] = mapped_column(ForeignKey("promocodes.id", ondelete="SET NULL"))
    last_seen_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, nullable=False)

    active_promocode: Mapped["Promocode | None"] = relationship(lazy="joined")


class Admin(TimestampMixin, Base):
    __tablename__ = "admins"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    telegram_id: Mapped[int] = mapped_column(BigInteger, unique=True, nullable=False)


class Category(TimestampMixin, Base):
    __tablename__ = "categories"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    name: Mapped[str] = mapped_column(String(64), unique=True, nullable=False)
    emoji: Mapped[str] = mapped_column(String(8), default="📱", nullable=False)


class Product(TimestampMixin, Base):
    __tablename__ = "products"
    __table_args__ = (
        CheckConstraint("price > 0", name="price_positive"),
        Index("ix_products_status_country", "status", "country"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    sku: Mapped[str] = mapped_column(String(16), unique=True, nullable=False)
    category_id: Mapped[int | None] = mapped_column(ForeignKey("categories.id", ondelete="SET NULL"), index=True)
    title: Mapped[str] = mapped_column(String(128), nullable=False)
    country: Mapped[str] = mapped_column(String(64), nullable=False)
    region: Mapped[str] = mapped_column(String(64), default="", nullable=False)
    characteristics: Mapped[str] = mapped_column(Text, default="", nullable=False)
    description: Mapped[str] = mapped_column(Text, default="", nullable=False)
    price: Mapped[Decimal] = mapped_column(Money, nullable=False)
    status: Mapped[ProductStatus] = mapped_column(_enum(ProductStatus), default=ProductStatus.AVAILABLE, nullable=False)
    # LEGACY: Fernet-encrypted credentials of products created before automatic delivery was removed.
    # Never read or sent anywhere; kept only until its purge is explicitly approved. New products: NULL.
    secret_data: Mapped[str | None] = mapped_column(Text, nullable=True)
    delivery_mode: Mapped[DeliveryMode] = mapped_column(_enum(DeliveryMode), default=DeliveryMode.MANUAL,
                                                        server_default=DeliveryMode.MANUAL.value, nullable=False)
    # UNUSED: left over from the removed Mini App; kept in the schema to avoid a destructive migration.
    miniapp_visible: Mapped[bool] = mapped_column(Boolean, default=False, server_default=sa_false(), nullable=False)
    reserved_until: Mapped[datetime | None] = mapped_column(DateTime)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, onupdate=utcnow, nullable=False)

    category: Mapped[Category | None] = relationship(lazy="joined")


class Promocode(TimestampMixin, Base):
    __tablename__ = "promocodes"
    __table_args__ = (
        CheckConstraint("discount_percent > 0 AND discount_percent <= 90", name="discount_range"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    code: Mapped[str] = mapped_column(String(32), unique=True, nullable=False)
    discount_percent: Mapped[int] = mapped_column(Integer, nullable=False)
    max_uses: Mapped[int] = mapped_column(Integer, default=0, nullable=False)  # 0 = unlimited
    used_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    expires_at: Mapped[datetime | None] = mapped_column(DateTime)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)


class PromocodeUsage(TimestampMixin, Base):
    __tablename__ = "promocode_usages"
    __table_args__ = (UniqueConstraint("promocode_id", "user_id", name="uq_promo_user"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    promocode_id: Mapped[int] = mapped_column(ForeignKey("promocodes.id", ondelete="CASCADE"), nullable=False)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    order_id: Mapped[int] = mapped_column(ForeignKey("orders.id", ondelete="CASCADE"), nullable=False)


class Gift(TimestampMixin, Base):
    """Telegram gift in the catalog. Delivered manually by an admin; the bot never sends gifts itself."""
    __tablename__ = "gifts"
    __table_args__ = (
        CheckConstraint("price > 0", name="price_positive"),
        CheckConstraint("stars > 0", name="stars_positive"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    emoji: Mapped[str] = mapped_column(String(16), nullable=False)
    title: Mapped[str] = mapped_column(String(64), nullable=False)
    stars: Mapped[int] = mapped_column(Integer, nullable=False)
    price: Mapped[Decimal] = mapped_column(Money, nullable=False)   # in the shop currency (KZT)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    sort_order: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, onupdate=utcnow, nullable=False)

    @property
    def label(self) -> str:
        return f"{self.emoji} {self.title}"


class Order(TimestampMixin, Base):
    __tablename__ = "orders"
    __table_args__ = (
        CheckConstraint("total > 0", name="total_positive"),
        Index("ix_orders_user_status", "user_id", "status"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    type: Mapped[OrderType] = mapped_column(_enum(OrderType), nullable=False)
    status: Mapped[OrderStatus] = mapped_column(_enum(OrderStatus), default=OrderStatus.PENDING_PAYMENT, nullable=False, index=True)
    product_id: Mapped[int | None] = mapped_column(ForeignKey("products.id", ondelete="SET NULL"), index=True)
    gift_id: Mapped[int | None] = mapped_column(ForeignKey("gifts.id", ondelete="SET NULL"), index=True)
    # Snapshot of the gift at purchase time ("💝 Сердце"): later renames in the catalog don't rewrite history
    gift_title: Mapped[str | None] = mapped_column(String(80))
    stars_amount: Mapped[int | None] = mapped_column(Integer)
    recipient_username: Mapped[str | None] = mapped_column(String(64))
    amount: Mapped[Decimal] = mapped_column(Money, nullable=False)
    discount: Mapped[Decimal] = mapped_column(Money, default=Decimal("0"), nullable=False)
    total: Mapped[Decimal] = mapped_column(Money, nullable=False)
    currency: Mapped[str] = mapped_column(String(8), nullable=False)
    promocode_id: Mapped[int | None] = mapped_column(ForeignKey("promocodes.id", ondelete="SET NULL"))
    # Prevents duplicate orders from double taps: same user+payload within short window
    idempotency_key: Mapped[str] = mapped_column(String(64), unique=True, nullable=False)
    expires_at: Mapped[datetime | None] = mapped_column(DateTime)
    completed_at: Mapped[datetime | None] = mapped_column(DateTime)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, onupdate=utcnow, nullable=False)

    user: Mapped[User] = relationship(lazy="joined")
    product: Mapped[Product | None] = relationship(lazy="joined")
    payments: Mapped[list["Payment"]] = relationship(back_populates="order", lazy="selectin")


class Payment(TimestampMixin, Base):
    __tablename__ = "payments"
    __table_args__ = (UniqueConstraint("provider", "external_id", name="uq_payment_provider_external"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    order_id: Mapped[int] = mapped_column(ForeignKey("orders.id", ondelete="CASCADE"), index=True, nullable=False)
    provider: Mapped[str] = mapped_column(String(32), nullable=False)
    external_id: Mapped[str] = mapped_column(String(128), nullable=False)
    pay_url: Mapped[str | None] = mapped_column(String(512))
    amount: Mapped[Decimal] = mapped_column(Money, nullable=False)
    currency: Mapped[str] = mapped_column(String(8), nullable=False)
    status: Mapped[PaymentStatus] = mapped_column(_enum(PaymentStatus), default=PaymentStatus.PENDING, nullable=False)
    confirmed_by: Mapped[int | None] = mapped_column(BigInteger)
    confirmed_at: Mapped[datetime | None] = mapped_column(DateTime)
    # Crypto settlement details (xRocket): amount/asset the buyer pays and the rate used
    pay_asset: Mapped[str | None] = mapped_column(String(16))
    pay_amount: Mapped[Decimal | None] = mapped_column(Numeric(30, 10))
    exchange_rate: Mapped[Decimal | None] = mapped_column(Numeric(30, 10))
    provider_status: Mapped[str | None] = mapped_column(String(32))

    order: Mapped[Order] = relationship(back_populates="payments")


class Transaction(TimestampMixin, Base):
    __tablename__ = "transactions"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True, nullable=False)
    order_id: Mapped[int | None] = mapped_column(ForeignKey("orders.id", ondelete="SET NULL"))
    payment_id: Mapped[int | None] = mapped_column(ForeignKey("payments.id", ondelete="SET NULL"), unique=True)
    type: Mapped[TransactionType] = mapped_column(_enum(TransactionType), nullable=False)
    amount: Mapped[Decimal] = mapped_column(Money, nullable=False)
    currency: Mapped[str] = mapped_column(String(8), nullable=False)
    description: Mapped[str] = mapped_column(String(255), default="", nullable=False)


class Log(TimestampMixin, Base):
    __tablename__ = "logs"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    actor_telegram_id: Mapped[int | None] = mapped_column(BigInteger, index=True)
    action: Mapped[str] = mapped_column(String(64), index=True, nullable=False)
    details: Mapped[str] = mapped_column(Text, default="", nullable=False)


class ReviewStatus(str, enum.Enum):
    PENDING = "pending"    # waiting for moderation
    APPROVED = "approved"  # published
    HIDDEN = "hidden"      # rejected / hidden by admin


class Review(TimestampMixin, Base):
    __tablename__ = "reviews"
    __table_args__ = (
        CheckConstraint("rating >= 1 AND rating <= 5", name="rating_range"),
        Index("ix_reviews_status_created", "status", "created_at"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    # One review per order is enforced by the unique constraint
    order_id: Mapped[int] = mapped_column(ForeignKey("orders.id", ondelete="CASCADE"), unique=True, nullable=False)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True, nullable=False)
    rating: Mapped[int] = mapped_column(Integer, nullable=False)
    text: Mapped[str] = mapped_column(Text, default="", nullable=False)
    status: Mapped[ReviewStatus] = mapped_column(_enum(ReviewStatus), default=ReviewStatus.PENDING, nullable=False)
    moderated_by: Mapped[int | None] = mapped_column(BigInteger)
    moderated_at: Mapped[datetime | None] = mapped_column(DateTime)

    user: Mapped[User] = relationship(lazy="joined")
    order: Mapped[Order] = relationship(lazy="joined")


class WebhookEvent(TimestampMixin, Base):
    """Processed webhook deliveries; the unique key makes redelivered events no-ops."""
    __tablename__ = "webhook_events"
    __table_args__ = (UniqueConstraint("provider", "event_id", name="uq_webhook_provider_event"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    provider: Mapped[str] = mapped_column(String(32), nullable=False)
    event_id: Mapped[str] = mapped_column(String(128), nullable=False)
    event_type: Mapped[str] = mapped_column(String(64), default="", nullable=False)


class BanStatus(str, enum.Enum):
    ACTIVE = "active"
    EXPIRED = "expired"   # temporary ban ran out
    LIFTED = "lifted"     # removed by an administrator


class Ban(TimestampMixin, Base):
    """Ban history. Rows are never deleted; at most one ACTIVE row per Telegram ID."""
    __tablename__ = "bans"
    __table_args__ = (
        Index("uq_bans_active_telegram_id", "telegram_id", unique=True,
              sqlite_where=text("status = 'active'"), postgresql_where=text("status = 'active'")),
        Index("ix_bans_status_expires", "status", "expires_at"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    telegram_id: Mapped[int] = mapped_column(BigInteger, index=True, nullable=False)
    reason: Mapped[str] = mapped_column(String(500), default="", nullable=False)
    expires_at: Mapped[datetime | None] = mapped_column(DateTime)  # NULL = permanent
    admin_id: Mapped[int | None] = mapped_column(BigInteger)       # who issued / last updated the ban
    status: Mapped[BanStatus] = mapped_column(_enum(BanStatus), default=BanStatus.ACTIVE, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, onupdate=utcnow, nullable=False)
    ended_at: Mapped[datetime | None] = mapped_column(DateTime)
    ended_by: Mapped[int | None] = mapped_column(BigInteger)       # admin who lifted it (NULL = expired)

    @property
    def permanent(self) -> bool:
        return self.expires_at is None


class AppSetting(Base):
    """Admin-editable runtime settings (e.g. bank requisites). Values from .env are defaults only."""
    __tablename__ = "app_settings"

    key: Mapped[str] = mapped_column(String(64), primary_key=True)
    value: Mapped[str] = mapped_column(Text, default="", nullable=False)
    updated_by: Mapped[int | None] = mapped_column(BigInteger)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, onupdate=utcnow, nullable=False)


class ReceiptStatus(str, enum.Enum):
    SUBMITTED = "submitted"                    # waiting for an admin to check the money arrived
    RESUBMIT_REQUESTED = "resubmit_requested"  # admin asked the buyer for another receipt
    ACCEPTED = "accepted"                      # payment confirmed by an admin
    REJECTED = "rejected"                      # payment rejected / order cancelled


class PaymentReceipt(TimestampMixin, Base):
    """A payment receipt (photo / image / PDF) sent by the buyer for a bank-transfer order.

    Only Telegram file identifiers and file metadata are stored — never the file contents or card data.
    Rows are never deleted: they form the receipt history of the order.
    """
    __tablename__ = "payment_receipts"
    __table_args__ = (Index("ix_payment_receipts_order_status", "order_id", "status"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    order_id: Mapped[int] = mapped_column(ForeignKey("orders.id", ondelete="CASCADE"), nullable=False)
    payment_id: Mapped[int | None] = mapped_column(ForeignKey("payments.id", ondelete="SET NULL"), index=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True, nullable=False)
    kind: Mapped[str] = mapped_column(String(16), nullable=False)          # photo | document
    file_id: Mapped[str] = mapped_column(String(255), nullable=False)
    file_unique_id: Mapped[str] = mapped_column(String(64), nullable=False)
    mime_type: Mapped[str | None] = mapped_column(String(64))
    file_name: Mapped[str | None] = mapped_column(String(255))
    file_size: Mapped[int | None] = mapped_column(Integer)
    status: Mapped[ReceiptStatus] = mapped_column(_enum(ReceiptStatus), default=ReceiptStatus.SUBMITTED,
                                                  nullable=False)
    reviewed_by: Mapped[int | None] = mapped_column(BigInteger)
    reviewed_at: Mapped[datetime | None] = mapped_column(DateTime)
    note: Mapped[str] = mapped_column(String(300), default="", nullable=False)


class BroadcastStatus(str, enum.Enum):
    RUNNING = "running"
    COMPLETED = "completed"
    CANCELLED = "cancelled"       # stopped by an admin
    INTERRUPTED = "interrupted"   # bot stopped while sending; never resumed automatically (no duplicates)
    FAILED = "failed"


class Broadcast(TimestampMixin, Base):
    """Admin broadcast to bot users. At most one RUNNING row (enforced by a partial unique index)."""
    __tablename__ = "broadcasts"
    __table_args__ = (
        Index("uq_broadcasts_one_running", "status", unique=True,
              sqlite_where=text("status = 'running'"), postgresql_where=text("status = 'running'")),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    admin_id: Mapped[int] = mapped_column(BigInteger, nullable=False)
    kind: Mapped[str] = mapped_column(String(16), nullable=False)        # text | photo | video
    text: Mapped[str] = mapped_column(Text, default="", nullable=False)  # message text / caption (HTML)
    file_id: Mapped[str | None] = mapped_column(String(255))
    status: Mapped[BroadcastStatus] = mapped_column(_enum(BroadcastStatus), default=BroadcastStatus.RUNNING,
                                                    nullable=False)
    total: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    sent: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    failed: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    blocked: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime)


class CryptoRequestStatus(str, enum.Enum):
    PENDING = "pending"       # Ожидает обработки
    ACCEPTED = "accepted"     # Принята
    REJECTED = "rejected"     # Отклонена
    COMPLETED = "completed"   # Выполнена


class CryptoRequest(TimestampMixin, Base):
    """A buyer's request to purchase crypto (USDT / GRAM). Processed MANUALLY by an admin:
    the bot never sends crypto, never connects wallets and never asks for keys, seed phrases or passwords.
    The receiving address is only stored and shown to admins; it is not a proof of any payment."""
    __tablename__ = "crypto_requests"
    __table_args__ = (
        CheckConstraint("amount > 0", name="amount_positive"),
        Index("ix_crypto_requests_status_created", "status", "created_at"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True, nullable=False)
    telegram_id: Mapped[int] = mapped_column(BigInteger, nullable=False)
    username: Mapped[str | None] = mapped_column(String(64))
    currency: Mapped[str] = mapped_column(String(16), nullable=False)      # USDT | GRAM
    network: Mapped[str] = mapped_column(String(16), nullable=False)       # TON | TRC20
    platform: Mapped[str] = mapped_column(String(32), nullable=False)      # xrocket | cryptobot | tonkeeper
    amount: Mapped[Decimal] = mapped_column(Numeric(30, 9), nullable=False)
    address: Mapped[str] = mapped_column(String(128), nullable=False)
    comment: Mapped[str] = mapped_column(String(500), default="", nullable=False)
    status: Mapped[CryptoRequestStatus] = mapped_column(_enum(CryptoRequestStatus),
                                                        default=CryptoRequestStatus.PENDING, nullable=False)
    idempotency_key: Mapped[str] = mapped_column(String(64), unique=True, nullable=False)
    admin_id: Mapped[int | None] = mapped_column(BigInteger)               # who changed the status last
    status_note: Mapped[str] = mapped_column(String(300), default="", nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, onupdate=utcnow, nullable=False)
