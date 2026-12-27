from __future__ import annotations

from datetime import datetime, time
from decimal import Decimal
from enum import Enum
from typing import Optional
from uuid import UUID, uuid4

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    Column,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    Integer,
    JSON,
    Numeric,
    String,
    Table,
    Text,
    Time,
    event,
    text,
    Uuid,
    UniqueConstraint,
    func,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db.base import Base, TimestampMixin


# This reference lets SQLAlchemy and Alembic resolve the Supabase-owned FK.
_supabase_auth_users = Table(
    "users",
    Base.metadata,
    Column("id", Uuid(as_uuid=True), primary_key=True),
    schema="auth",
    info={"external": True},
)


class ProfileRole(str, Enum):
    CUSTOMER = "customer"
    ADMIN = "admin"


class RestaurantStatus(str, Enum):
    PENDING = "pending"
    APPROVED = "approved"
    REJECTED = "rejected"
    SUSPENDED = "suspended"


class VendorType(str, Enum):
    SHOP = "shop"
    RESTAURANT = "restaurant"
    STREET_FOOD = "street_food"


class RestaurantMemberRole(str, Enum):
    OWNER = "owner"
    MANAGER = "manager"
    STAFF = "staff"


class OrderStatus(str, Enum):
    PENDING_ACCEPTANCE = "pending_acceptance"
    ACCEPTED = "accepted"
    PREPARING = "preparing"
    READY_FOR_PICKUP = "ready_for_pickup"
    COMPLETED = "completed"
    REJECTED = "rejected"
    CANCELLED = "cancelled"
    EXPIRED = "expired"


class OrderLocationType(str, Enum):
    CAMPUS = "campus"
    OUTSIDE = "outside"


class PaymentStatus(str, Enum):
    PENDING = "pending"
    SUCCESS = "success"
    FAILED = "failed"
    REFUNDED = "refunded"
    RECONCILIATION_REQUIRED = "reconciliation_required"
    EXPIRED = "expired"
    LATE_CAPTURED = "late_captured"


class RefundStatus(str, Enum):
    PENDING = "pending"
    PROCESSED = "processed"
    FAILED = "failed"
    RECONCILIATION_REQUIRED = "reconciliation_required"


class RefundSource(str, Enum):
    RESTAURANT_REJECTION = "restaurant_rejection"
    AUTO_CANCEL_TIMEOUT = "auto_cancel_timeout"
    ADMIN_MANUAL = "admin_manual"


class PaymentProvider(str, Enum):
    RAZORPAY = "razorpay"


class RazorpayWebhookOutcome(str, Enum):
    PROCESSED = "processed"
    IGNORED = "ignored"
    RECONCILIATION_REQUIRED = "reconciliation_required"


class NotificationEventType(str, Enum):
    ORDER_PAID = "order.paid"
    ORDER_ACCEPTED = "order.accepted"
    ORDER_PREPARING = "order.preparing"
    ORDER_READY_FOR_PICKUP = "order.ready_for_pickup"
    ORDER_COMPLETED = "order.completed"
    ORDER_REJECTED = "order.rejected"
    ORDER_CANCELLED = "order.cancelled"


class NotificationChannel(str, Enum):
    REALTIME = "realtime"
    PUSH = "push"


class NotificationDeliveryStatus(str, Enum):
    PENDING = "pending"
    SENT = "sent"
    DEAD_LETTER = "dead_letter"
    OBSOLETE = "obsolete"


class Profile(TimestampMixin, Base):
    __tablename__ = "profiles"
    __table_args__ = (
        CheckConstraint("role IN ('customer', 'admin')", name="ck_profiles_role"),
        CheckConstraint(
            "default_location_type IS NULL OR default_location_type IN ('campus', 'outside')",
            name="ck_profiles_default_location_type",
        ),
        CheckConstraint(
            "default_location IS NULL OR "
            "(length(trim(default_location)) > 0 AND length(default_location) <= 500)",
            name="ck_profiles_default_location_nonblank",
        ),
        CheckConstraint(
            "(default_location_type IS NULL AND default_location IS NULL) OR "
            "(default_location_type IS NOT NULL AND default_location IS NOT NULL)",
            name="ck_profiles_location_fields_paired",
        ),
    )

    id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("auth.users.id", ondelete="CASCADE"),
        primary_key=True,
    )
    full_name: Mapped[Optional[str]] = mapped_column(String(200))
    email: Mapped[Optional[str]] = mapped_column(String(320))
    phone: Mapped[Optional[str]] = mapped_column(String(32))
    verified_phone: Mapped[Optional[str]] = mapped_column(String(32))
    phone_verified_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True))
    default_location_type: Mapped[Optional[str]] = mapped_column(String(16))
    default_location: Mapped[Optional[str]] = mapped_column(String(500))
    profile_completed_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True))
    disabled_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True))
    role: Mapped[str] = mapped_column(
        String(16),
        nullable=False,
        default=ProfileRole.CUSTOMER.value,
        server_default=ProfileRole.CUSTOMER.value,
    )

    restaurant_memberships: Mapped[list[RestaurantMember]] = relationship(
        back_populates="user",
    )
    customer_orders: Mapped[list[Order]] = relationship(
        back_populates="customer",
        foreign_keys="Order.customer_id",
    )
    changed_order_statuses: Mapped[list[OrderStatusHistory]] = relationship(
        back_populates="changed_by_profile",
        foreign_keys="OrderStatusHistory.changed_by",
    )


class Restaurant(TimestampMixin, Base):
    __tablename__ = "restaurants"
    __table_args__ = (
        UniqueConstraint("slug", name="uq_restaurants_slug"),
        CheckConstraint(
            "status IN ('pending', 'approved', 'rejected', 'suspended')",
            name="ck_restaurants_status",
        ),
        CheckConstraint(
            "vendor_type IN ('shop', 'restaurant', 'street_food')",
            name="ck_restaurants_vendor_type",
        ),
        CheckConstraint(
            "(opening_time IS NULL AND closing_time IS NULL) OR "
            "(opening_time IS NOT NULL AND closing_time IS NOT NULL)",
            name="ck_restaurants_schedule_times_paired",
        ),
        CheckConstraint(
            "opening_time IS NULL OR opening_time <> closing_time",
            name="ck_restaurants_schedule_times_distinct",
        ),
        CheckConstraint(
            "length(trim(timezone)) > 0",
            name="ck_restaurants_timezone_nonblank",
        ),
        CheckConstraint(
            "preferred_language IN ('en', 'hi')",
            name="ck_restaurants_preferred_language",
        ),
        CheckConstraint(
            "fssai_mode IS NULL OR fssai_mode IN ('fssai_number', 'street_vending_cert', 'help_apply')",
            name="ck_restaurants_fssai_mode",
        ),
        CheckConstraint(
            "fssai_status IN ('not_started', 'pending_verification', 'help_requested', 'help_in_progress', 'verified', 'rejected')",
            name="ck_restaurants_fssai_status",
        ),
        Index("ix_restaurants_status", "status"),
        Index("ix_restaurants_vendor_type", "vendor_type"),
        Index("ix_restaurants_fssai_status", "fssai_status"),
        Index("ix_restaurants_pan_hmac", "pan_hmac"),
    )

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid4)
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    slug: Mapped[str] = mapped_column(String(200), nullable=False)
    description: Mapped[Optional[str]] = mapped_column(String)
    address: Mapped[Optional[str]] = mapped_column(String)
    phone: Mapped[Optional[str]] = mapped_column(String(32))
    logo_url: Mapped[Optional[str]] = mapped_column(String(2048))
    status: Mapped[str] = mapped_column(
        String(16),
        nullable=False,
        default=RestaurantStatus.PENDING.value,
        server_default=RestaurantStatus.PENDING.value,
    )
    vendor_type: Mapped[str] = mapped_column(
        String(24),
        nullable=False,
        default=VendorType.RESTAURANT.value,
        server_default=VendorType.RESTAURANT.value,
    )
    opening_time: Mapped[Optional[time]] = mapped_column(Time, nullable=True)
    closing_time: Mapped[Optional[time]] = mapped_column(Time, nullable=True)
    is_closed: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        default=False,
        server_default="false",
    )
    closed_days: Mapped[list[str]] = mapped_column(
        JSON().with_variant(JSONB(), "postgresql"),
        nullable=False,
        default=list,
        server_default=text("'[]'"),
    )
    timezone: Mapped[str] = mapped_column(
        String(64),
        nullable=False,
        default="Asia/Kolkata",
        server_default="Asia/Kolkata",
    )
    owner_full_name: Mapped[Optional[str]] = mapped_column(String(120))
    fssai_number: Mapped[Optional[str]] = mapped_column(String(32))
    pan_number: Mapped[Optional[str]] = mapped_column(String(20))
    gst_number: Mapped[Optional[str]] = mapped_column(String(32))
    vendor_type_verified_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True))
    vendor_type_verified_by: Mapped[Optional[UUID]] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("profiles.id", ondelete="SET NULL"),
    )
    invite_id: Mapped[Optional[UUID]] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("vendor_invites.id", ondelete="SET NULL"),
    )
    onboarding_step: Mapped[Optional[str]] = mapped_column(String(32))
    onboarding_submitted_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True))
    preferred_language: Mapped[str] = mapped_column(
        String(8),
        nullable=False,
        default="en",
        server_default="en",
    )
    fssai_mode: Mapped[Optional[str]] = mapped_column(String(24))
    fssai_status: Mapped[str] = mapped_column(
        String(24),
        nullable=False,
        default="not_started",
        server_default="not_started",
    )
    fssai_holder_name: Mapped[Optional[str]] = mapped_column(String(200))
    fssai_doc_path: Mapped[Optional[str]] = mapped_column(String(512))
    fssai_verified_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True))
    fssai_verified_by: Mapped[Optional[UUID]] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("profiles.id", ondelete="SET NULL"),
    )
    pan_ciphertext: Mapped[Optional[str]] = mapped_column(Text)
    pan_masked: Mapped[Optional[str]] = mapped_column(String(16))
    pan_hmac: Mapped[Optional[str]] = mapped_column(String(64))
    agreement_version: Mapped[Optional[str]] = mapped_column(String(32))
    agreement_accepted_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True))
    agreement_commission_bps: Mapped[Optional[int]] = mapped_column(Integer)

    memberships: Mapped[list[RestaurantMember]] = relationship(
        back_populates="restaurant",
    )
    categories: Mapped[list[MenuCategory]] = relationship(back_populates="restaurant")
    menu_items: Mapped[list[MenuItem]] = relationship(back_populates="restaurant")
    orders: Mapped[list[Order]] = relationship(back_populates="restaurant")
    commission_entries: Mapped[list[CommissionLedger]] = relationship(
        back_populates="restaurant",
    )


class VendorInvite(Base):
    __tablename__ = "vendor_invites"
    __table_args__ = (
        UniqueConstraint("token_hash", name="uq_vendor_invites_token_hash"),
        CheckConstraint("length(token_hash) = 64", name="ck_vendor_invites_token_hash_length"),
        CheckConstraint(
            "vendor_type_hint IS NULL OR vendor_type_hint IN ('shop', 'restaurant', 'street_food')",
            name="ck_vendor_invites_vendor_type_hint",
        ),
        Index("ix_vendor_invites_expires_at", "expires_at"),
    )

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid4)
    token_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    vendor_type_hint: Mapped[Optional[str]] = mapped_column(String(24))
    created_by: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("profiles.id", ondelete="RESTRICT"),
        nullable=False,
    )
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    used_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True))
    used_by: Mapped[Optional[UUID]] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("profiles.id", ondelete="SET NULL"),
    )
    restaurant_id: Mapped[Optional[UUID]] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("restaurants.id", ondelete="SET NULL"),
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )


class RestaurantMember(Base):
    __tablename__ = "restaurant_members"
    __table_args__ = (
        UniqueConstraint(
            "restaurant_id",
            "user_id",
            name="uq_restaurant_members_restaurant_user",
        ),
        CheckConstraint(
            "role IN ('owner', 'manager', 'staff')",
            name="ck_restaurant_members_role",
        ),
        Index("ix_restaurant_members_user_id", "user_id"),
        Index(
            "uq_restaurant_members_active_owner_user",
            "user_id",
            unique=True,
            postgresql_where=text("is_active_owner = true"),
            sqlite_where=text("is_active_owner = 1"),
        ),
    )

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid4)
    restaurant_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("restaurants.id", ondelete="CASCADE"),
        nullable=False,
    )
    user_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("profiles.id", ondelete="CASCADE"),
        nullable=False,
    )
    role: Mapped[str] = mapped_column(
        String(16),
        nullable=False,
        default=RestaurantMemberRole.STAFF.value,
        server_default=RestaurantMemberRole.STAFF.value,
    )
    is_active_owner: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        default=False,
        server_default="false",
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )

    restaurant: Mapped[Restaurant] = relationship(back_populates="memberships")
    user: Mapped[Profile] = relationship(back_populates="restaurant_memberships")


class MenuCategory(TimestampMixin, Base):
    __tablename__ = "menu_categories"
    __table_args__ = (
        UniqueConstraint(
            "restaurant_id",
            "id",
            name="uq_menu_categories_restaurant_id_id",
        ),
        CheckConstraint(
            "display_order >= 0",
            name="ck_menu_categories_display_order_nonnegative",
        ),
        Index("ix_menu_categories_restaurant_order", "restaurant_id", "display_order"),
        Index(
            "uq_menu_categories_restaurant_seed_key",
            "restaurant_id",
            "seed_key",
            unique=True,
            postgresql_where=text("seed_key IS NOT NULL"),
            sqlite_where=text("seed_key IS NOT NULL"),
        ),
    )

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid4)
    restaurant_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("restaurants.id", ondelete="CASCADE"),
        nullable=False,
    )
    seed_key: Mapped[Optional[str]] = mapped_column(String(120), nullable=True)
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    display_order: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        default=0,
        server_default="0",
    )
    is_active: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True, server_default="true"
    )

    restaurant: Mapped[Restaurant] = relationship(back_populates="categories")
    menu_items: Mapped[list[MenuItem]] = relationship(
        back_populates="category",
        foreign_keys="MenuItem.category_id",
    )


class MenuItem(TimestampMixin, Base):
    __tablename__ = "menu_items"
    __table_args__ = (
        ForeignKeyConstraint(
            ["restaurant_id", "category_id"],
            ["menu_categories.restaurant_id", "menu_categories.id"],
            name="fk_menu_items_category_same_restaurant",
        ),
        CheckConstraint("price >= 0", name="ck_menu_items_price_nonnegative"),
        Index("ix_menu_items_restaurant_available", "restaurant_id", "is_available"),
        Index("ix_menu_items_category_id", "category_id"),
        Index(
            "uq_menu_items_restaurant_seed_key",
            "restaurant_id",
            "seed_key",
            unique=True,
            postgresql_where=text("seed_key IS NOT NULL"),
            sqlite_where=text("seed_key IS NOT NULL"),
        ),
    )

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid4)
    restaurant_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("restaurants.id", ondelete="CASCADE"),
        nullable=False,
    )
    category_id: Mapped[Optional[UUID]] = mapped_column(
        Uuid(as_uuid=True),
        nullable=True,
    )
    seed_key: Mapped[Optional[str]] = mapped_column(String(160), nullable=True)
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    description: Mapped[Optional[str]] = mapped_column(String)
    price: Mapped[Decimal] = mapped_column(Numeric(12, 2), nullable=False)
    image_url: Mapped[Optional[str]] = mapped_column(String(2048))
    is_available: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        default=True,
        server_default="true",
    )

    restaurant: Mapped[Restaurant] = relationship(back_populates="menu_items")
    category: Mapped[Optional[MenuCategory]] = relationship(
        back_populates="menu_items",
        foreign_keys=[category_id],
    )
    order_items: Mapped[list[OrderItem]] = relationship(back_populates="menu_item")


class MenuSeedTombstone(Base):
    __tablename__ = "menu_seed_tombstones"
    __table_args__ = (
        UniqueConstraint(
            "restaurant_id",
            "entity_type",
            "seed_key",
            name="uq_menu_seed_tombstones_rest_entity_key",
        ),
        CheckConstraint(
            "entity_type IN ('category', 'item')",
            name="ck_menu_seed_tombstones_entity_type",
        ),
        Index("ix_menu_seed_tombstones_restaurant", "restaurant_id"),
    )

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid4)
    restaurant_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("restaurants.id", ondelete="CASCADE"),
        nullable=False,
    )
    entity_type: Mapped[str] = mapped_column(String(16), nullable=False)
    seed_key: Mapped[str] = mapped_column(String(160), nullable=False)
    deleted_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )


class Order(TimestampMixin, Base):
    __tablename__ = "orders"
    __table_args__ = (
        UniqueConstraint("order_number", name="uq_orders_order_number"),
        UniqueConstraint(
            "customer_id",
            "idempotency_key",
            name="uq_orders_customer_idempotency_key",
        ),
        CheckConstraint(
            "subtotal >= 0 AND commission_amount >= 0 "
            "AND restaurant_amount >= 0 AND total_amount >= 0",
            name="ck_orders_amounts_nonnegative",
        ),
        CheckConstraint(
            "(idempotency_key IS NULL AND idempotency_payload_hash IS NULL) OR "
            "(idempotency_key IS NOT NULL AND idempotency_payload_hash IS NOT NULL)",
            name="ck_orders_idempotency_fields_paired",
        ),
        CheckConstraint(
            "idempotency_payload_hash IS NULL OR length(idempotency_payload_hash) = 64",
            name="ck_orders_idempotency_hash_length",
        ),
        CheckConstraint(
            "order_status IN ('pending_acceptance', 'accepted', 'preparing', "
            "'ready_for_pickup', 'completed', 'rejected', 'cancelled', 'expired')",
            name="ck_orders_order_status",
        ),
        CheckConstraint(
            "payment_status IN ('pending', 'success', 'failed', 'refunded', "
            "'reconciliation_required')",
            name="ck_orders_payment_status",
        ),
        CheckConstraint(
            "order_location_type IS NULL "
            "OR order_location_type IN ('campus', 'outside')",
            name="ck_orders_order_location_type",
        ),
        CheckConstraint(
            "customer_location IS NULL "
            "OR (length(trim(customer_location)) > 0 "
            "AND length(customer_location) <= 500)",
            name="ck_orders_customer_location_nonblank",
        ),
        CheckConstraint(
            "(order_location_type IS NULL AND customer_location IS NULL) "
            "OR (order_location_type IS NOT NULL AND customer_location IS NOT NULL)",
            name="ck_orders_location_fields_paired",
        ),
        CheckConstraint(
            "commission_bps > 0 AND commission_bps <= 10000",
            name="ck_orders_commission_bps_range",
        ),
        CheckConstraint("subtotal_paise >= 0", name="ck_orders_subtotal_paise_nonnegative"),
        CheckConstraint("commission_paise >= 0", name="ck_orders_commission_paise_nonnegative"),
        CheckConstraint(
            "restaurant_amount_paise >= 0",
            name="ck_orders_restaurant_amount_paise_nonnegative",
        ),
        CheckConstraint("total_paise >= 0", name="ck_orders_total_paise_nonnegative"),
        Index("ix_orders_customer_created_at", "customer_id", "created_at"),
        Index(
            "ix_orders_restaurant_status_created_at",
            "restaurant_id",
            "order_status",
            "created_at",
        ),
        Index(
            "ix_orders_restaurant_payment_created_at",
            "restaurant_id",
            "payment_status",
            "created_at",
        ),
        Index(
            "ix_orders_auto_cancel_due",
            "paid_at",
            postgresql_where=text(
                "order_status = 'pending_acceptance' "
                "AND payment_status = 'success' "
                "AND paid_at IS NOT NULL"
            ),
            sqlite_where=text(
                "order_status = 'pending_acceptance' "
                "AND payment_status = 'success' "
                "AND paid_at IS NOT NULL"
            ),
        ),
    )

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid4)
    customer_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("profiles.id", ondelete="RESTRICT"),
        nullable=False,
    )
    restaurant_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("restaurants.id", ondelete="RESTRICT"),
        nullable=False,
    )
    idempotency_key: Mapped[Optional[str]] = mapped_column(String(128))
    idempotency_payload_hash: Mapped[Optional[str]] = mapped_column(String(64))
    order_number: Mapped[str] = mapped_column(String(64), nullable=False)
    subtotal: Mapped[Decimal] = mapped_column(Numeric(14, 2), nullable=False)
    commission_bps: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        default=500,
        server_default="500",
    )
    commission_amount: Mapped[Decimal] = mapped_column(Numeric(14, 2), nullable=False)
    restaurant_amount: Mapped[Decimal] = mapped_column(Numeric(14, 2), nullable=False)
    total_amount: Mapped[Decimal] = mapped_column(Numeric(14, 2), nullable=False)
    subtotal_paise: Mapped[int] = mapped_column(
        BigInteger,
        nullable=False,
        default=0,
        server_default="0",
    )
    commission_paise: Mapped[int] = mapped_column(
        BigInteger,
        nullable=False,
        default=0,
        server_default="0",
    )
    restaurant_amount_paise: Mapped[int] = mapped_column(
        BigInteger,
        nullable=False,
        default=0,
        server_default="0",
    )
    total_paise: Mapped[int] = mapped_column(
        BigInteger,
        nullable=False,
        default=0,
        server_default="0",
    )
    order_status: Mapped[str] = mapped_column(
        String(32),
        nullable=False,
        default=OrderStatus.PENDING_ACCEPTANCE.value,
        server_default=OrderStatus.PENDING_ACCEPTANCE.value,
    )
    payment_status: Mapped[str] = mapped_column(
        String(32),
        nullable=False,
        default=PaymentStatus.PENDING.value,
        server_default=PaymentStatus.PENDING.value,
    )
    order_location_type: Mapped[Optional[str]] = mapped_column(String(16))
    customer_location: Mapped[Optional[str]] = mapped_column(String(500))
    special_instructions: Mapped[Optional[str]] = mapped_column(String)
    paid_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True))
    cancellation_reason: Mapped[Optional[str]] = mapped_column(String(500))
    reconciliation_reason: Mapped[Optional[str]] = mapped_column(String(128))

    customer: Mapped[Profile] = relationship(
        back_populates="customer_orders",
        foreign_keys=[customer_id],
    )
    restaurant: Mapped[Restaurant] = relationship(back_populates="orders")
    items: Mapped[list[OrderItem]] = relationship(back_populates="order")
    payments: Mapped[list[Payment]] = relationship(back_populates="order")
    commission_entries: Mapped[list[CommissionLedger]] = relationship(
        back_populates="order",
    )
    refunds: Mapped[list[Refund]] = relationship(back_populates="order")
    pickup_verification: Mapped[Optional[PickupVerification]] = relationship(
        back_populates="order",
        uselist=False,
    )
    pickup_bypass_audit_log: Mapped[Optional["PickupBypassAuditLog"]] = relationship(
        back_populates="order",
        uselist=False,
    )
    status_history: Mapped[list[OrderStatusHistory]] = relationship(
        back_populates="order",
    )


class OrderItem(Base):
    __tablename__ = "order_items"
    __table_args__ = (
        CheckConstraint("unit_price >= 0", name="ck_order_items_unit_price_nonnegative"),
        CheckConstraint("line_total >= 0", name="ck_order_items_line_total_nonnegative"),
        CheckConstraint("quantity > 0", name="ck_order_items_quantity_positive"),
        CheckConstraint(
            "line_total = unit_price * quantity",
            name="ck_order_items_line_total_matches_quantity",
        ),
        Index("ix_order_items_menu_item_id", "menu_item_id"),
    )

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid4)
    order_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("orders.id", ondelete="CASCADE"),
        nullable=False,
    )
    menu_item_id: Mapped[Optional[UUID]] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("menu_items.id", ondelete="SET NULL"),
    )
    item_name: Mapped[str] = mapped_column(String(200), nullable=False)
    unit_price: Mapped[Decimal] = mapped_column(Numeric(12, 2), nullable=False)
    quantity: Mapped[int] = mapped_column(Integer, nullable=False)
    line_total: Mapped[Decimal] = mapped_column(Numeric(14, 2), nullable=False)

    order: Mapped[Order] = relationship(back_populates="items")
    menu_item: Mapped[Optional[MenuItem]] = relationship(back_populates="order_items")


class Payment(TimestampMixin, Base):
    __tablename__ = "payments"
    __table_args__ = (
        CheckConstraint("provider = 'razorpay'", name="ck_payments_provider"),
        CheckConstraint(
            "status IN ('pending', 'success', 'failed', 'refunded', 'expired', "
            "'late_captured')",
            name="ck_payments_status",
        ),
        CheckConstraint("amount >= 0", name="ck_payments_amount_nonnegative"),
        CheckConstraint(
            "provider_amount IS NULL OR provider_amount >= 0",
            name="ck_payments_provider_amount_nonnegative",
        ),
        CheckConstraint(
            "provider_receipt IS NULL OR "
            "(length(provider_receipt) > 0 AND length(provider_receipt) <= 40)",
            name="ck_payments_provider_receipt_length",
        ),
        CheckConstraint("currency = 'INR'", name="ck_payments_currency_inr"),
        CheckConstraint(
            "idempotency_payload_hash IS NULL OR "
            "length(idempotency_payload_hash) = 64",
            name="ck_payments_idempotency_hash_length",
        ),
        UniqueConstraint("provider_order_id", name="uq_payments_provider_order_id"),
        UniqueConstraint("provider_payment_id", name="uq_payments_provider_payment_id"),
        UniqueConstraint("provider_receipt", name="uq_payments_provider_receipt"),
        UniqueConstraint("idempotency_key", name="uq_payments_idempotency_key"),
        Index("ix_payments_order_id", "order_id"),
        Index("ix_payments_order_id_status", "order_id", "status"),
        Index(
            "uq_payments_one_pending_or_success_per_order",
            "order_id",
            unique=True,
            postgresql_where=text("status IN ('pending', 'success')"),
            sqlite_where=text("status IN ('pending', 'success')"),
        ),
    )

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid4)
    order_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("orders.id", ondelete="RESTRICT"),
        nullable=False,
    )
    provider: Mapped[str] = mapped_column(
        String(16),
        nullable=False,
        default=PaymentProvider.RAZORPAY.value,
        server_default=PaymentProvider.RAZORPAY.value,
    )
    provider_order_id: Mapped[Optional[str]] = mapped_column(String(128))
    provider_payment_id: Mapped[Optional[str]] = mapped_column(String(128))
    provider_receipt: Mapped[Optional[str]] = mapped_column(String(40))
    provider_amount: Mapped[Optional[Decimal]] = mapped_column(Numeric(14, 2))
    provider_currency: Mapped[Optional[str]] = mapped_column(String(3))
    amount: Mapped[Decimal] = mapped_column(Numeric(14, 2), nullable=False)
    currency: Mapped[str] = mapped_column(
        String(3),
        nullable=False,
        default="INR",
        server_default="INR",
    )
    status: Mapped[str] = mapped_column(
        String(16),
        nullable=False,
        default=PaymentStatus.PENDING.value,
        server_default=PaymentStatus.PENDING.value,
    )
    idempotency_key: Mapped[str] = mapped_column(String(128), nullable=False)
    idempotency_payload_hash: Mapped[Optional[str]] = mapped_column(String(64))

    order: Mapped[Order] = relationship(back_populates="payments")
    commission_entry: Mapped[Optional[CommissionLedger]] = relationship(
        back_populates="payment",
        uselist=False,
    )
    refund: Mapped[Optional[Refund]] = relationship(
        back_populates="payment",
        uselist=False,
    )


class Refund(TimestampMixin, Base):
    __tablename__ = "refunds"
    __table_args__ = (
        CheckConstraint(
            "status IN ('pending', 'processed', 'failed', "
            "'reconciliation_required')",
            name="ck_refunds_status",
        ),
        CheckConstraint("amount > 0", name="ck_refunds_amount_positive"),
        CheckConstraint("currency = 'INR'", name="ck_refunds_currency_inr"),
        CheckConstraint(
            "provider_status IS NULL OR provider_status IN "
            "('created', 'pending', 'processed', 'failed')",
            name="ck_refunds_provider_status",
        ),
        CheckConstraint(
            "length(reason) > 0 AND length(reason) <= 500",
            name="ck_refunds_reason_length",
        ),
        CheckConstraint(
            "length(provider_idempotency_key) > 0 "
            "AND length(provider_idempotency_key) <= 128",
            name="ck_refunds_idempotency_key_length",
        ),
        CheckConstraint(
            "provider_refund_id IS NULL OR "
            "(length(provider_refund_id) > 0 AND length(provider_refund_id) <= 128)",
            name="ck_refunds_provider_refund_id_length",
        ),
        CheckConstraint(
            "provider_error_code IS NULL OR length(provider_error_code) <= 64",
            name="ck_refunds_provider_error_code_length",
        ),
        CheckConstraint(
            "source IN ('restaurant_rejection', 'auto_cancel_timeout', 'admin_manual')",
            name="ck_refunds_source",
        ),
        CheckConstraint(
            "(initiated_by IS NOT NULL) OR (source = 'auto_cancel_timeout')",
            name="ck_refunds_actor_or_system_source",
        ),
        CheckConstraint(
            "attempt_count >= 0",
            name="ck_refunds_attempt_count_nonnegative",
        ),
        CheckConstraint(
            "(lease_token IS NULL AND lease_expires_at IS NULL) "
            "OR (lease_token IS NOT NULL AND lease_expires_at IS NOT NULL)",
            name="ck_refunds_lease_fields_paired",
        ),
        UniqueConstraint("payment_id", name="uq_refunds_payment_id"),
        UniqueConstraint("provider_refund_id", name="uq_refunds_provider_refund_id"),
        UniqueConstraint(
            "provider_idempotency_key",
            name="uq_refunds_provider_idempotency_key",
        ),
        Index("ix_refunds_order_id", "order_id"),
        Index("ix_refunds_status", "status"),
        Index(
            "ix_refunds_pending_due",
            "next_attempt_at",
            "lease_expires_at",
            postgresql_where=text("status = 'pending'"),
            sqlite_where=text("status = 'pending'"),
        ),
    )

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid4)
    payment_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey(
            "payments.id",
            name="fk_refunds_payment_id_payments",
            ondelete="RESTRICT",
        ),
        nullable=False,
    )
    order_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey(
            "orders.id",
            name="fk_refunds_order_id_orders",
            ondelete="RESTRICT",
        ),
        nullable=False,
    )
    provider_refund_id: Mapped[Optional[str]] = mapped_column(String(128))
    amount: Mapped[Decimal] = mapped_column(Numeric(14, 2), nullable=False)
    currency: Mapped[str] = mapped_column(
        String(3),
        nullable=False,
        default="INR",
        server_default="INR",
    )
    status: Mapped[str] = mapped_column(
        String(32),
        nullable=False,
        default=RefundStatus.PENDING.value,
        server_default=RefundStatus.PENDING.value,
    )
    source: Mapped[str] = mapped_column(
        String(32),
        nullable=False,
        default=RefundSource.RESTAURANT_REJECTION.value,
        server_default=RefundSource.RESTAURANT_REJECTION.value,
    )
    reason: Mapped[str] = mapped_column(String(500), nullable=False)
    initiated_by: Mapped[Optional[UUID]] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey(
            "profiles.id",
            name="fk_refunds_initiated_by_profiles",
            ondelete="RESTRICT",
        ),
        nullable=True,
    )
    provider_idempotency_key: Mapped[str] = mapped_column(String(128), nullable=False)
    provider_status: Mapped[Optional[str]] = mapped_column(String(32))
    provider_error_code: Mapped[Optional[str]] = mapped_column(String(64))
    attempt_count: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        default=0,
        server_default="0",
    )
    last_attempt_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True))
    next_attempt_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True))
    lease_token: Mapped[Optional[UUID]] = mapped_column(Uuid(as_uuid=True))
    lease_expires_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True))
    processed_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True))

    order: Mapped[Order] = relationship(back_populates="refunds")
    payment: Mapped[Payment] = relationship(back_populates="refund")
    admin: Mapped[Optional[Profile]] = relationship()


class RazorpayWebhookEvent(Base):
    __tablename__ = "razorpay_webhook_events"
    __table_args__ = (
        UniqueConstraint("event_id", name="uq_razorpay_webhook_events_event_id"),
        CheckConstraint(
            "length(event_id) > 0 AND length(event_id) <= 128",
            name="ck_razorpay_webhook_events_event_id_length",
        ),
        CheckConstraint(
            "length(event_type) > 0 AND length(event_type) <= 100",
            name="ck_razorpay_webhook_events_event_type_length",
        ),
        CheckConstraint(
            "length(payload_sha256) = 64",
            name="ck_razorpay_webhook_events_payload_sha256_length",
        ),
        CheckConstraint(
            "provider_amount_paise IS NULL OR provider_amount_paise >= 0",
            name="ck_razorpay_webhook_events_amount_nonnegative",
        ),
        CheckConstraint(
            "provider_currency IS NULL OR length(provider_currency) = 3",
            name="ck_razorpay_webhook_events_currency_length",
        ),
        CheckConstraint(
            "provider_refund_amount_paise IS NULL "
            "OR provider_refund_amount_paise >= 0",
            name="ck_razorpay_webhook_events_refund_amount_nonnegative",
        ),
        CheckConstraint(
            "provider_refund_currency IS NULL "
            "OR length(provider_refund_currency) = 3",
            name="ck_razorpay_webhook_events_refund_currency_length",
        ),
        CheckConstraint(
            "provider_refund_id IS NULL OR "
            "(length(provider_refund_id) > 0 AND length(provider_refund_id) <= 128)",
            name="ck_razorpay_webhook_events_refund_id_length",
        ),
        CheckConstraint(
            "provider_refund_status IS NULL OR "
            "(length(provider_refund_status) > 0 "
            "AND length(provider_refund_status) <= 32)",
            name="ck_razorpay_webhook_events_refund_status_length",
        ),
        CheckConstraint(
            "outcome IN ('processed', 'ignored', 'reconciliation_required')",
            name="ck_razorpay_webhook_events_outcome",
        ),
        Index(
            "ix_razorpay_webhook_events_provider_payment_id",
            "provider_payment_id",
        ),
        Index(
            "ix_razorpay_webhook_events_provider_order_id",
            "provider_order_id",
        ),
        Index(
            "ix_razorpay_webhook_events_provider_refund_id",
            "provider_refund_id",
        ),
        Index("ix_razorpay_webhook_events_received_at", "received_at"),
    )

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid4)
    event_id: Mapped[str] = mapped_column(String(128), nullable=False)
    event_type: Mapped[str] = mapped_column(String(100), nullable=False)
    payload_sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    provider_payment_id: Mapped[Optional[str]] = mapped_column(String(128))
    provider_order_id: Mapped[Optional[str]] = mapped_column(String(128))
    provider_amount_paise: Mapped[Optional[int]] = mapped_column(BigInteger)
    provider_currency: Mapped[Optional[str]] = mapped_column(String(3))
    provider_refund_id: Mapped[Optional[str]] = mapped_column(String(128))
    provider_refund_amount_paise: Mapped[Optional[int]] = mapped_column(BigInteger)
    provider_refund_currency: Mapped[Optional[str]] = mapped_column(String(3))
    provider_refund_status: Mapped[Optional[str]] = mapped_column(String(32))
    outcome: Mapped[str] = mapped_column(String(32), nullable=False)
    received_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
    )
    processed_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True))
    error_reason: Mapped[Optional[str]] = mapped_column(String(128))


class CommissionLedger(Base):
    __tablename__ = "commission_ledger"
    __table_args__ = (
        CheckConstraint("amount >= 0", name="ck_commission_ledger_amount_nonnegative"),
        CheckConstraint(
            "entry_type IN ('commission', 'commission_reversal')",
            name="ck_commission_ledger_entry_type",
        ),
        CheckConstraint(
            "(entry_type = 'commission' AND refund_id IS NULL) OR "
            "(entry_type = 'commission_reversal' AND refund_id IS NOT NULL "
            "AND payment_id IS NULL)",
            name="ck_commission_ledger_refund_linkage",
        ),
        UniqueConstraint("payment_id", name="uq_commission_ledger_payment_id"),
        UniqueConstraint("refund_id", name="uq_commission_ledger_refund_id"),
        Index("ix_commission_ledger_order_id", "order_id"),
        Index("ix_commission_ledger_restaurant_created_at", "restaurant_id", "created_at"),
    )

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid4)
    order_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("orders.id", ondelete="RESTRICT"),
        nullable=False,
    )
    restaurant_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("restaurants.id", ondelete="RESTRICT"),
        nullable=False,
    )
    payment_id: Mapped[Optional[UUID]] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("payments.id", ondelete="RESTRICT"),
    )
    refund_id: Mapped[Optional[UUID]] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey(
            "refunds.id",
            name="fk_commission_ledger_refund_id_refunds",
            ondelete="RESTRICT",
        ),
    )
    entry_type: Mapped[str] = mapped_column(String(32), nullable=False)
    amount: Mapped[Decimal] = mapped_column(Numeric(14, 2), nullable=False)
    description: Mapped[Optional[str]] = mapped_column(String)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )

    order: Mapped[Order] = relationship(back_populates="commission_entries")
    restaurant: Mapped[Restaurant] = relationship(back_populates="commission_entries")
    payment: Mapped[Optional[Payment]] = relationship(
        back_populates="commission_entry",
    )
    refund: Mapped[Optional[Refund]] = relationship()


class PickupVerification(Base):
    __tablename__ = "pickup_verifications"
    __table_args__ = (
        UniqueConstraint("order_id", name="uq_pickup_verifications_order_id"),
        CheckConstraint(
            "length(code_hash) > 0",
            name="ck_pickup_verifications_code_hash_nonblank",
        ),
        CheckConstraint(
            "length(code_ciphertext) > 0",
            name="ck_pickup_verifications_ciphertext_nonblank",
        ),
        CheckConstraint(
            "failed_attempts >= 0",
            name="ck_pickup_verifications_failed_attempts_nonnegative",
        ),
        CheckConstraint(
            "reissue_count >= 0",
            name="ck_pickup_verifications_reissue_count_nonnegative",
        ),
    )

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid4)
    order_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("orders.id", ondelete="RESTRICT"),
        nullable=False,
    )
    code_hash: Mapped[str] = mapped_column(String(256), nullable=False)
    code_ciphertext: Mapped[str] = mapped_column(String(512), nullable=False)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    redeemed_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True))
    failed_attempts: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        default=0,
        server_default="0",
    )
    last_failed_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True))
    locked_until: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True))
    disabled_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True))
    reissue_count: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        default=0,
        server_default="0",
    )
    reissued_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True))
    reissued_by: Mapped[Optional[UUID]] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey(
            "profiles.id",
            name="fk_pickup_verifications_reissued_by_profiles",
            ondelete="SET NULL",
        ),
    )
    verified_by: Mapped[Optional[UUID]] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey(
            "profiles.id",
            name="fk_pickup_verifications_verified_by_profiles",
            ondelete="SET NULL",
        ),
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )

    order: Mapped[Order] = relationship(back_populates="pickup_verification")
    events: Mapped[list["PickupVerificationEvent"]] = relationship(
        back_populates="pickup_verification",
    )


class PickupVerificationEvent(Base):
    __tablename__ = "pickup_verification_events"
    __table_args__ = (
        CheckConstraint(
            "event_type IN ('issued', 'reissued', 'disabled', 'redeemed')",
            name="ck_pickup_verification_events_event_type",
        ),
        Index(
            "ix_pickup_verification_events_order_created_at",
            "order_id",
            "created_at",
        ),
    )

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid4)
    pickup_verification_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("pickup_verifications.id", ondelete="RESTRICT"),
        nullable=False,
    )
    order_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("orders.id", ondelete="RESTRICT"),
        nullable=False,
    )
    event_type: Mapped[str] = mapped_column(String(24), nullable=False)
    actor_id: Mapped[Optional[UUID]] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("profiles.id", ondelete="SET NULL"),
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )

    pickup_verification: Mapped[PickupVerification] = relationship(
        back_populates="events",
    )


class OrderStatusHistory(Base):
    __tablename__ = "order_status_history"
    __table_args__ = (
        CheckConstraint(
            "old_status IS NULL OR old_status IN ('pending_acceptance', 'accepted', "
            "'preparing', 'ready_for_pickup', 'completed', 'rejected', 'cancelled', "
            "'expired')",
            name="ck_order_status_history_old_status",
        ),
        CheckConstraint(
            "new_status IN ('pending_acceptance', 'accepted', 'preparing', "
            "'ready_for_pickup', 'completed', 'rejected', 'cancelled', 'expired')",
            name="ck_order_status_history_new_status",
        ),
        Index("ix_order_status_history_order_created_at", "order_id", "created_at"),
    )

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid4)
    order_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("orders.id", ondelete="CASCADE"),
        nullable=False,
    )
    old_status: Mapped[Optional[str]] = mapped_column(String(32))
    new_status: Mapped[str] = mapped_column(String(32), nullable=False)
    changed_by: Mapped[Optional[UUID]] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("profiles.id", ondelete="SET NULL"),
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )

    order: Mapped[Order] = relationship(back_populates="status_history")
    changed_by_profile: Mapped[Optional[Profile]] = relationship(
        back_populates="changed_order_statuses",
        foreign_keys=[changed_by],
    )


class PushSubscription(TimestampMixin, Base):
    __tablename__ = "push_subscriptions"
    __table_args__ = (
        UniqueConstraint(
            "user_id",
            "endpoint_hash",
            name="uq_push_subscriptions_user_endpoint_hash",
        ),
        Index(
            "uq_push_subscriptions_active_endpoint_hash",
            "endpoint_hash",
            unique=True,
            postgresql_where=text("is_active = true"),
            sqlite_where=text("is_active = 1"),
        ),
        Index("ix_push_subscriptions_user_active", "user_id", "is_active"),
        CheckConstraint(
            "length(endpoint_hash) = 64",
            name="ck_push_subscriptions_endpoint_hash_length",
        ),
        CheckConstraint(
            "content_encoding IN ('aes128gcm', 'aesgcm')",
            name="ck_push_subscriptions_content_encoding",
        ),
        CheckConstraint(
            "(NOT is_active OR revoked_at IS NULL) "
            "AND (is_active OR revoked_at IS NOT NULL)",
            name="ck_push_subscriptions_active_revoked_consistent",
        ),
    )

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid4)
    user_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("profiles.id", ondelete="CASCADE"),
        nullable=False,
    )
    endpoint_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    endpoint_ciphertext: Mapped[str] = mapped_column(String(4096), nullable=False)
    p256dh_ciphertext: Mapped[str] = mapped_column(String(1024), nullable=False)
    auth_ciphertext: Mapped[str] = mapped_column(String(1024), nullable=False)
    content_encoding: Mapped[str] = mapped_column(
        String(16),
        nullable=False,
        default="aes128gcm",
        server_default="aes128gcm",
    )
    user_agent: Mapped[Optional[str]] = mapped_column(String(256))
    is_active: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        default=True,
        server_default=text("true"),
    )
    revoked_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True))
    revoke_reason: Mapped[Optional[str]] = mapped_column(String(64))
    last_seen_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
    )
    last_success_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True))
    last_failure_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True))
    last_error_code: Mapped[Optional[str]] = mapped_column(String(64))


class NotificationOutbox(TimestampMixin, Base):
    __tablename__ = "notification_outbox"
    __table_args__ = (
        UniqueConstraint("dedup_key", name="uq_notification_outbox_dedup_key"),
        CheckConstraint(
            "event_type IN ('order.paid', 'order.accepted', 'order.preparing', "
            "'order.ready_for_pickup', 'order.completed', 'order.rejected', 'order.cancelled')",
            name="ck_notification_outbox_event_type",
        ),
        CheckConstraint(
            "length(dedup_key) > 0 AND length(dedup_key) <= 160",
            name="ck_notification_outbox_dedup_key_length",
        ),
        CheckConstraint(
            "length(topic) > 0 AND length(topic) <= 128",
            name="ck_notification_outbox_topic_length",
        ),
        Index("ix_notification_outbox_order_id", "order_id"),
        Index("ix_notification_outbox_restaurant_id", "restaurant_id"),
    )

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid4)
    event_type: Mapped[str] = mapped_column(String(40), nullable=False)
    dedup_key: Mapped[str] = mapped_column(String(160), nullable=False)
    order_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("orders.id", ondelete="CASCADE"),
        nullable=False,
    )
    restaurant_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("restaurants.id", ondelete="CASCADE"),
        nullable=False,
    )
    customer_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("profiles.id", ondelete="CASCADE"),
        nullable=False,
    )
    topic: Mapped[str] = mapped_column(String(128), nullable=False)
    payload_json: Mapped[str] = mapped_column(String(4096), nullable=False)

    deliveries: Mapped[list["NotificationDelivery"]] = relationship(
        back_populates="outbox",
    )


class NotificationDelivery(TimestampMixin, Base):
    __tablename__ = "notification_deliveries"
    __table_args__ = (
        UniqueConstraint(
            "outbox_id",
            "channel",
            "target_key",
            name="uq_notification_deliveries_outbox_channel_target",
        ),
        CheckConstraint(
            "channel IN ('realtime', 'push')",
            name="ck_notification_deliveries_channel",
        ),
        CheckConstraint(
            "status IN ('pending', 'sent', 'dead_letter', 'obsolete')",
            name="ck_notification_deliveries_status",
        ),
        CheckConstraint(
            "(channel = 'realtime' AND push_subscription_id IS NULL) OR (channel = 'push')",
            name="ck_notification_deliveries_channel_target_shape",
        ),
        CheckConstraint(
            "attempt_count >= 0",
            name="ck_notification_deliveries_attempt_count_nonnegative",
        ),
        CheckConstraint(
            "(lease_token IS NULL AND lease_expires_at IS NULL) "
            "OR (lease_token IS NOT NULL AND lease_expires_at IS NOT NULL)",
            name="ck_notification_deliveries_lease_fields_paired",
        ),
        Index(
            "ix_notification_deliveries_pending_due",
            "next_attempt_at",
            "id",
            postgresql_where=text("status = 'pending'"),
            sqlite_where=text("status = 'pending'"),
        ),
        Index("ix_notification_deliveries_outbox_id", "outbox_id"),
    )

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid4)
    outbox_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("notification_outbox.id", ondelete="CASCADE"),
        nullable=False,
    )
    channel: Mapped[str] = mapped_column(String(16), nullable=False)
    push_subscription_id: Mapped[Optional[UUID]] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("push_subscriptions.id", ondelete="SET NULL"),
    )
    target_key: Mapped[str] = mapped_column(String(128), nullable=False)
    status: Mapped[str] = mapped_column(
        String(24),
        nullable=False,
        default=NotificationDeliveryStatus.PENDING.value,
        server_default=NotificationDeliveryStatus.PENDING.value,
    )
    attempt_count: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        default=0,
        server_default="0",
    )
    next_attempt_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True))
    last_attempt_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True))
    sent_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True))
    lease_token: Mapped[Optional[UUID]] = mapped_column(Uuid(as_uuid=True))
    lease_expires_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True))
    last_http_status: Mapped[Optional[int]] = mapped_column(Integer)
    last_error_code: Mapped[Optional[str]] = mapped_column(String(64))

    outbox: Mapped[NotificationOutbox] = relationship(back_populates="deliveries")
    push_subscription: Mapped[Optional[PushSubscription]] = relationship()


class AdminAuditLog(Base):
    __tablename__ = "admin_audit_logs"
    __table_args__ = (
        CheckConstraint(
            "length(trim(action_type)) > 0 AND length(action_type) <= 64",
            name="ck_admin_audit_logs_action_type_nonblank",
        ),
        CheckConstraint(
            "target_type IN ('restaurant', 'order', 'refund')",
            name="ck_admin_audit_logs_target_type",
        ),
        CheckConstraint(
            "reason IS NULL OR (length(trim(reason)) > 0 AND length(reason) <= 500)",
            name="ck_admin_audit_logs_reason_nonblank",
        ),
        Index("ix_admin_audit_logs_created_at", "created_at", "id"),
        Index("ix_admin_audit_logs_actor_created_at", "actor_id", "created_at"),
        Index("ix_admin_audit_logs_action_created_at", "action_type", "created_at"),
        Index("ix_admin_audit_logs_target", "target_type", "target_id", "created_at"),
    )

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid4)
    actor_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey(
            "profiles.id",
            name="fk_admin_audit_logs_actor_id_profiles",
            ondelete="RESTRICT",
        ),
        nullable=False,
    )
    action_type: Mapped[str] = mapped_column(String(64), nullable=False)
    target_type: Mapped[str] = mapped_column(String(32), nullable=False)
    target_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    target_label: Mapped[Optional[str]] = mapped_column(String(200))
    previous_state: Mapped[Optional[str]] = mapped_column(String(64))
    new_state: Mapped[Optional[str]] = mapped_column(String(64))
    reason: Mapped[Optional[str]] = mapped_column(String(500))
    details: Mapped[Optional[dict[str, object]]] = mapped_column(
        JSON().with_variant(JSONB(), "postgresql")
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
    )

    actor: Mapped[Profile] = relationship()


class PickupBypassAuditLog(Base):
    """Immutable audit log recorded atomically whenever pickup OTP is bypassed."""

    __tablename__ = "pickup_bypass_audit_logs"
    __table_args__ = (
        UniqueConstraint("order_id", name="uq_pickup_bypass_audit_logs_order_id"),
        CheckConstraint(
            "actor_role IN ('owner', 'manager', 'staff')",
            name="ck_pickup_bypass_audit_logs_actor_role",
        ),
        CheckConstraint(
            "action_type = 'OTP_BYPASS'",
            name="ck_pickup_bypass_audit_logs_action_type",
        ),
        CheckConstraint(
            "length(trim(reason)) > 0 AND length(reason) <= 500",
            name="ck_pickup_bypass_audit_logs_reason_nonblank",
        ),
        Index(
            "ix_pickup_bypass_audit_logs_restaurant_created_at",
            "restaurant_id",
            "created_at",
        ),
        Index(
            "ix_pickup_bypass_audit_logs_actor_created_at",
            "actor_id",
            "created_at",
        ),
    )

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid4)
    order_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey(
            "orders.id",
            name="fk_pickup_bypass_audit_logs_order_id_orders",
            ondelete="RESTRICT",
        ),
        nullable=False,
    )
    restaurant_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey(
            "restaurants.id",
            name="fk_pickup_bypass_audit_logs_restaurant_id_restaurants",
            ondelete="RESTRICT",
        ),
        nullable=False,
    )
    actor_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey(
            "profiles.id",
            name="fk_pickup_bypass_audit_logs_actor_id_profiles",
            ondelete="RESTRICT",
        ),
        nullable=False,
    )
    actor_role: Mapped[str] = mapped_column(String(32), nullable=False)
    action_type: Mapped[str] = mapped_column(
        String(32),
        nullable=False,
        default="OTP_BYPASS",
        server_default="OTP_BYPASS",
    )
    reason: Mapped[str] = mapped_column(String(500), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
    )

    order: Mapped[Order] = relationship(back_populates="pickup_bypass_audit_log")
    restaurant: Mapped[Restaurant] = relationship()
    actor: Mapped[Profile] = relationship()


@event.listens_for(PickupBypassAuditLog, "before_update")
def _prevent_pickup_bypass_audit_update(_mapper, _connection, _target) -> None:
    raise ValueError("Pickup bypass audit records are immutable and cannot be updated.")


@event.listens_for(PickupBypassAuditLog, "before_delete")
def _prevent_pickup_bypass_audit_delete(_mapper, _connection, _target) -> None:
    raise ValueError("Pickup bypass audit records are immutable and cannot be deleted.")


class VendorLedgerEntryType(str, Enum):
    ORDER_EARNING = "order_earning"
    REFUND_ADJUSTMENT = "refund_adjustment"
    MANUAL_ADJUSTMENT = "manual_adjustment"


class PayoutBatchStatus(str, Enum):
    DRAFT = "draft"
    PENDING_PAYMENT = "pending_payment"
    PAID = "paid"
    FAILED = "failed"
    CANCELLED = "cancelled"


class PayoutPaymentMethod(str, Enum):
    UPI = "upi"
    BANK_TRANSFER = "bank_transfer"


class VendorLedgerEntry(Base):
    """Append-only authoritative vendor earnings and adjustment ledger."""

    __tablename__ = "vendor_ledger_entries"
    __table_args__ = (
        CheckConstraint(
            "entry_type IN ('order_earning', 'refund_adjustment', 'manual_adjustment')",
            name="ck_vendor_ledger_entry_type",
        ),
        CheckConstraint("currency = 'INR'", name="ck_vendor_ledger_currency_inr"),
        CheckConstraint(
            "gross_amount - commission_amount = net_amount",
            name="ck_vendor_ledger_net_equals_gross_minus_commission",
        ),
        CheckConstraint(
            "(entry_type <> 'order_earning') OR ("
            "order_id IS NOT NULL AND refund_id IS NULL "
            "AND gross_amount >= 0 AND commission_amount >= 0 AND net_amount >= 0)",
            name="ck_vendor_ledger_order_earning_shape",
        ),
        CheckConstraint(
            "(entry_type <> 'refund_adjustment') OR ("
            "order_id IS NOT NULL AND refund_id IS NOT NULL "
            "AND gross_amount <= 0 AND commission_amount <= 0 AND net_amount <= 0 "
            "AND reason IS NOT NULL AND length(trim(reason)) > 0)",
            name="ck_vendor_ledger_refund_adjustment_shape",
        ),
        CheckConstraint(
            "(entry_type <> 'manual_adjustment') OR ("
            "net_amount <> 0 AND created_by IS NOT NULL "
            "AND reason IS NOT NULL AND length(trim(reason)) > 0)",
            name="ck_vendor_ledger_manual_adjustment_shape",
        ),
        CheckConstraint(
            "length(source_event) > 0 AND length(source_event) <= 64",
            name="ck_vendor_ledger_source_event_length",
        ),
        Index(
            "uq_vendor_ledger_order_earning",
            "order_id",
            unique=True,
            postgresql_where=text("entry_type = 'order_earning'"),
            sqlite_where=text("entry_type = 'order_earning'"),
        ),
        Index(
            "uq_vendor_ledger_refund_adjustment",
            "refund_id",
            unique=True,
            postgresql_where=text("entry_type = 'refund_adjustment'"),
            sqlite_where=text("entry_type = 'refund_adjustment'"),
        ),
        Index(
            "ix_vendor_ledger_restaurant_created_at",
            "restaurant_id",
            "created_at",
        ),
        Index("ix_vendor_ledger_order_id", "order_id"),
        Index("ix_vendor_ledger_refund_id", "refund_id"),
    )

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid4)
    restaurant_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("restaurants.id", ondelete="RESTRICT"),
        nullable=False,
    )
    order_id: Mapped[Optional[UUID]] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("orders.id", ondelete="RESTRICT"),
    )
    refund_id: Mapped[Optional[UUID]] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("refunds.id", ondelete="RESTRICT"),
    )
    entry_type: Mapped[str] = mapped_column(String(32), nullable=False)
    gross_amount: Mapped[Decimal] = mapped_column(Numeric(14, 2), nullable=False)
    commission_amount: Mapped[Decimal] = mapped_column(Numeric(14, 2), nullable=False)
    net_amount: Mapped[Decimal] = mapped_column(Numeric(14, 2), nullable=False)
    currency: Mapped[str] = mapped_column(
        String(3),
        nullable=False,
        default="INR",
        server_default="INR",
    )
    source_event: Mapped[str] = mapped_column(String(64), nullable=False)
    description: Mapped[Optional[str]] = mapped_column(String(300))
    reason: Mapped[Optional[str]] = mapped_column(String(500))
    created_by: Mapped[Optional[UUID]] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("profiles.id", ondelete="RESTRICT"),
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
    )

    restaurant: Mapped[Restaurant] = relationship()
    order: Mapped[Optional[Order]] = relationship()
    refund: Mapped[Optional[Refund]] = relationship()
    creator: Mapped[Optional[Profile]] = relationship()


@event.listens_for(VendorLedgerEntry, "before_update")
def _prevent_vendor_ledger_update(_mapper, _connection, _target) -> None:
    raise ValueError("Vendor ledger entries are append-only and cannot be updated.")


@event.listens_for(VendorLedgerEntry, "before_delete")
def _prevent_vendor_ledger_delete(_mapper, _connection, _target) -> None:
    raise ValueError("Vendor ledger entries are append-only and cannot be deleted.")


class PayoutBatch(TimestampMixin, Base):
    """Manual vendor payout batch created by an administrator."""

    __tablename__ = "payout_batches"
    __table_args__ = (
        CheckConstraint(
            "status IN ('draft', 'pending_payment', 'paid', 'failed', 'cancelled')",
            name="ck_payout_batches_status",
        ),
        CheckConstraint("currency = 'INR'", name="ck_payout_batches_currency_inr"),
        CheckConstraint("total_amount > 0", name="ck_payout_batches_total_positive"),
        CheckConstraint("order_count >= 0", name="ck_payout_batches_order_count_nonnegative"),
        CheckConstraint("entry_count > 0", name="ck_payout_batches_entry_count_positive"),
        CheckConstraint(
            "payment_method IS NULL OR payment_method IN ('upi', 'bank_transfer')",
            name="ck_payout_batches_payment_method",
        ),
        CheckConstraint(
            "(status <> 'paid') OR ("
            "payment_method IS NOT NULL "
            "AND payment_reference IS NOT NULL AND length(trim(payment_reference)) > 0 "
            "AND paid_at IS NOT NULL AND confirmed_by IS NOT NULL)",
            name="ck_payout_batches_paid_fields_required",
        ),
        CheckConstraint(
            "length(batch_reference) > 0 AND length(batch_reference) <= 64",
            name="ck_payout_batches_reference_length",
        ),
        CheckConstraint(
            "length(idempotency_key) > 0 AND length(idempotency_key) <= 128",
            name="ck_payout_batches_idempotency_length",
        ),
        UniqueConstraint("batch_reference", name="uq_payout_batches_batch_reference"),
        UniqueConstraint("idempotency_key", name="uq_payout_batches_idempotency_key"),
        Index(
            "uq_payout_batches_payment_reference",
            text("lower(payment_reference)"),
            unique=True,
            postgresql_where=text("payment_reference IS NOT NULL AND status = 'paid'"),
            sqlite_where=text("payment_reference IS NOT NULL AND status = 'paid'"),
        ),
        Index("ix_payout_batches_restaurant_created_at", "restaurant_id", "created_at"),
        Index("ix_payout_batches_status_created_at", "status", "created_at"),
    )

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid4)
    batch_reference: Mapped[str] = mapped_column(String(64), nullable=False)
    restaurant_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("restaurants.id", ondelete="RESTRICT"),
        nullable=False,
    )
    status: Mapped[str] = mapped_column(
        String(24),
        nullable=False,
        default=PayoutBatchStatus.PENDING_PAYMENT.value,
        server_default=PayoutBatchStatus.PENDING_PAYMENT.value,
    )
    gross_amount: Mapped[Decimal] = mapped_column(Numeric(14, 2), nullable=False)
    commission_amount: Mapped[Decimal] = mapped_column(Numeric(14, 2), nullable=False)
    adjustment_amount: Mapped[Decimal] = mapped_column(
        Numeric(14, 2),
        nullable=False,
        default=Decimal("0.00"),
        server_default="0.00",
    )
    total_amount: Mapped[Decimal] = mapped_column(Numeric(14, 2), nullable=False)
    currency: Mapped[str] = mapped_column(
        String(3),
        nullable=False,
        default="INR",
        server_default="INR",
    )
    order_count: Mapped[int] = mapped_column(Integer, nullable=False)
    entry_count: Mapped[int] = mapped_column(Integer, nullable=False)
    payment_method: Mapped[Optional[str]] = mapped_column(String(24))
    payment_reference: Mapped[Optional[str]] = mapped_column(String(128))
    paid_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True))
    admin_note: Mapped[Optional[str]] = mapped_column(String(500))
    failure_reason: Mapped[Optional[str]] = mapped_column(String(500))
    idempotency_key: Mapped[str] = mapped_column(String(128), nullable=False)
    created_by: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("profiles.id", ondelete="RESTRICT"),
        nullable=False,
    )
    confirmed_by: Mapped[Optional[UUID]] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("profiles.id", ondelete="RESTRICT"),
    )

    restaurant: Mapped[Restaurant] = relationship()
    creator: Mapped[Profile] = relationship(foreign_keys=[created_by])
    confirmer: Mapped[Optional[Profile]] = relationship(foreign_keys=[confirmed_by])
    items: Mapped[list["PayoutBatchItem"]] = relationship(back_populates="batch")


@event.listens_for(PayoutBatch, "before_update")
def _prevent_paid_payout_batch_update(_mapper, _connection, target) -> None:
    from sqlalchemy import inspect as sa_inspect

    state = sa_inspect(target)
    status_history = state.attrs.status.history
    previous_status = status_history.deleted[0] if status_history.deleted else target.status
    if previous_status == PayoutBatchStatus.PAID.value:
        raise ValueError("Paid payout batch records are immutable and cannot be updated.")


@event.listens_for(PayoutBatch, "before_delete")
def _prevent_payout_batch_delete(_mapper, _connection, _target) -> None:
    raise ValueError("Payout batch records cannot be deleted.")


class PayoutBatchItem(Base):
    """Links vendor ledger entries to at most one active or paid payout batch."""

    __tablename__ = "payout_batch_items"
    __table_args__ = (
        UniqueConstraint(
            "payout_batch_id",
            "ledger_entry_id",
            name="uq_payout_batch_items_batch_entry",
        ),
        Index(
            "uq_payout_batch_items_active_ledger_entry",
            "ledger_entry_id",
            unique=True,
            postgresql_where=text("is_active_reservation = true"),
            sqlite_where=text("is_active_reservation = 1"),
        ),
        Index("ix_payout_batch_items_batch_id", "payout_batch_id"),
        Index("ix_payout_batch_items_restaurant_id", "restaurant_id"),
    )

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid4)
    payout_batch_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("payout_batches.id", ondelete="RESTRICT"),
        nullable=False,
    )
    ledger_entry_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("vendor_ledger_entries.id", ondelete="RESTRICT"),
        nullable=False,
    )
    restaurant_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("restaurants.id", ondelete="RESTRICT"),
        nullable=False,
    )
    amount: Mapped[Decimal] = mapped_column(Numeric(14, 2), nullable=False)
    is_active_reservation: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        default=True,
        server_default=text("true"),
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
    )

    batch: Mapped[PayoutBatch] = relationship(back_populates="items")
    ledger_entry: Mapped[VendorLedgerEntry] = relationship()
    restaurant: Mapped[Restaurant] = relationship()


@event.listens_for(PayoutBatchItem, "before_delete")
def _prevent_payout_batch_item_delete(_mapper, _connection, _target) -> None:
    raise ValueError("Payout batch item records cannot be deleted.")


class PayoutAuditLog(Base):
    """Immutable audit trail for payout batch and ledger actions."""

    __tablename__ = "payout_audit_logs"
    __table_args__ = (
        CheckConstraint(
            "length(action) > 0 AND length(action) <= 64",
            name="ck_payout_audit_logs_action_length",
        ),
        Index("ix_payout_audit_logs_batch_created_at", "payout_batch_id", "created_at"),
        Index("ix_payout_audit_logs_restaurant_created_at", "restaurant_id", "created_at"),
    )

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid4)
    payout_batch_id: Mapped[Optional[UUID]] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("payout_batches.id", ondelete="RESTRICT"),
    )
    restaurant_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("restaurants.id", ondelete="RESTRICT"),
        nullable=False,
    )
    actor_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("profiles.id", ondelete="RESTRICT"),
        nullable=False,
    )
    action: Mapped[str] = mapped_column(String(64), nullable=False)
    previous_status: Mapped[Optional[str]] = mapped_column(String(24))
    new_status: Mapped[Optional[str]] = mapped_column(String(24))
    amount: Mapped[Optional[Decimal]] = mapped_column(Numeric(14, 2))
    payment_reference: Mapped[Optional[str]] = mapped_column(String(128))
    reason: Mapped[Optional[str]] = mapped_column(String(500))
    details_json: Mapped[Optional[str]] = mapped_column(String)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
    )

    batch: Mapped[Optional[PayoutBatch]] = relationship()
    restaurant: Mapped[Restaurant] = relationship()
    actor: Mapped[Profile] = relationship()


@event.listens_for(PayoutAuditLog, "before_update")
def _prevent_payout_audit_update(_mapper, _connection, _target) -> None:
    raise ValueError("Payout audit records are immutable and cannot be updated.")


@event.listens_for(PayoutAuditLog, "before_delete")
def _prevent_payout_audit_delete(_mapper, _connection, _target) -> None:
    raise ValueError("Payout audit records are immutable and cannot be deleted.")
