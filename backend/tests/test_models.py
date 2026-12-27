from collections.abc import Iterator
from decimal import Decimal
from uuid import UUID, uuid4

import pytest
from sqlalchemy import (
    DateTime,
    Numeric,
    Uuid,
    UniqueConstraint,
    create_engine,
    event,
    inspect,
)
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, configure_mappers

from app.db.base import Base
from app.models import (
    AdminAuditLog,
    CommissionLedger,
    MenuCategory,
    MenuItem,
    NotificationChannel,
    NotificationDelivery,
    NotificationDeliveryStatus,
    NotificationEventType,
    NotificationOutbox,
    Order,
    OrderItem,
    OrderLocationType,
    OrderStatus,
    Payment,
    PaymentStatus,
    PickupVerification,
    PickupVerificationEvent,
    Profile,
    PushSubscription,
    Refund,
    RefundSource,
    RefundStatus,
    Restaurant,
)


EXPECTED_TABLES = {
    "profiles",
    "restaurants",
    "vendor_invites",
    "restaurant_members",
    "menu_categories",
    "menu_items",
    "menu_seed_tombstones",
    "orders",
    "order_items",
    "payments",
    "refunds",
    "commission_ledger",
    "pickup_verifications",
    "pickup_verification_events",
    "order_status_history",
    "razorpay_webhook_events",
    "push_subscriptions",
    "notification_outbox",
    "notification_deliveries",
    "admin_audit_logs",
    "pickup_bypass_audit_logs",
    "vendor_ledger_entries",
    "payout_batches",
    "payout_batch_items",
    "payout_audit_logs",
}


@pytest.fixture
def db_session() -> Iterator[Session]:
    engine = create_engine("sqlite://")

    @event.listens_for(engine, "connect")
    def enable_foreign_keys(connection, _record) -> None:
        cursor = connection.cursor()
        cursor.execute("PRAGMA foreign_keys=ON")
        cursor.close()

    connection = engine.connect().execution_options(schema_translate_map={"auth": None})
    Base.metadata.create_all(connection)
    session = Session(bind=connection)
    try:
        yield session
    finally:
        session.close()
        connection.close()
        engine.dispose()


def test_all_application_tables_are_registered() -> None:
    application_tables = {
        table.name for table in Base.metadata.tables.values() if table.schema is None
    }
    assert application_tables == EXPECTED_TABLES


def test_primary_keys_and_timestamps_use_uuid_and_timezone() -> None:
    for table in Base.metadata.tables.values():
        assert isinstance(table.c.id.type, Uuid)

    for table in Base.metadata.tables.values():
        for column in table.columns:
            if isinstance(column.type, DateTime):
                assert column.type.timezone is True


def test_money_columns_use_numeric_and_order_items_keep_snapshots() -> None:
    for table_name, column_names in {
        "menu_items": ("price",),
        "orders": ("subtotal", "commission_amount", "restaurant_amount", "total_amount"),
        "order_items": ("unit_price", "line_total"),
        "payments": ("amount",),
        "refunds": ("amount",),
        "commission_ledger": ("amount",),
    }.items():
        for column_name in column_names:
            assert isinstance(Base.metadata.tables[table_name].c[column_name].type, Numeric)

    item = OrderItem(
        item_name="Snapshot name",
        unit_price=Decimal("12.35"),
        quantity=2,
        line_total=Decimal("24.70"),
    )
    assert item.unit_price == Decimal("12.35")
    assert item.line_total == Decimal("24.70")
    assert Base.metadata.tables["order_items"].c.menu_item_id.nullable is True
    menu_item_fk = next(
        foreign_key
        for foreign_key in Base.metadata.tables["order_items"].foreign_keys
        if foreign_key.parent.name == "menu_item_id"
    )
    assert menu_item_fk.ondelete == "SET NULL"


def test_schema_constraints_and_relationships_are_configured() -> None:
    constraints = {
        constraint.name: str(constraint.sqltext)
        for table in Base.metadata.tables.values()
        for constraint in table.constraints
        if constraint.name and hasattr(constraint, "sqltext")
    }
    assert "price >= 0" in constraints["ck_menu_items_price_nonnegative"]
    assert "quantity > 0" in constraints["ck_order_items_quantity_positive"]
    assert (
        "line_total = unit_price * quantity"
        in constraints["ck_order_items_line_total_matches_quantity"]
    )
    assert "amount >= 0" in constraints["ck_payments_amount_nonnegative"]
    assert (
        Base.metadata.tables["orders"].c.payment_status.type.length
        >= len("reconciliation_required")
    )

    configure_mappers()
    assert "items" in inspect(Order).relationships
    assert "restaurant" in inspect(MenuItem).relationships
    assert "payments" in inspect(Order).relationships


def test_supabase_profile_reference_and_uniqueness_constraints() -> None:
    profile_fk = next(iter(Base.metadata.tables["profiles"].foreign_keys))
    assert profile_fk.target_fullname == "auth.users.id"
    assert profile_fk.ondelete == "CASCADE"

    unique_constraints = {
        constraint.name
        for table in Base.metadata.tables.values()
        for constraint in table.constraints
        if isinstance(constraint, UniqueConstraint)
    }
    assert "uq_restaurants_slug" in unique_constraints
    assert "uq_restaurant_members_restaurant_user" in unique_constraints
    assert "uq_orders_order_number" in unique_constraints
    assert "uq_orders_customer_idempotency_key" in unique_constraints
    assert "uq_payments_idempotency_key" in unique_constraints


def test_order_idempotency_is_unique_per_customer(db_session: Session) -> None:
    first_user_id = uuid4()
    second_user_id = uuid4()
    auth_users = Base.metadata.tables["auth.users"]
    db_session.execute(
        auth_users.insert(),
        [{"id": first_user_id}, {"id": second_user_id}],
    )
    first_profile = Profile(id=first_user_id)
    second_profile = Profile(id=second_user_id)
    restaurant = Restaurant(name="Idempotency cafe", slug="idempotency-cafe")
    db_session.add_all([first_profile, second_profile, restaurant])
    db_session.flush()
    restaurant_id = restaurant.id

    def make_order(customer_id, order_number: str) -> Order:
        return Order(
            customer_id=customer_id,
            restaurant_id=restaurant_id,
            idempotency_key="same-key",
            idempotency_payload_hash="a" * 64,
            order_number=order_number,
            subtotal=Decimal("1.00"),
            commission_amount=Decimal("0.05"),
            restaurant_amount=Decimal("0.95"),
            total_amount=Decimal("1.00"),
        )

    db_session.add(make_order(first_user_id, "IDEMPOTENCY-1"))
    db_session.commit()
    with pytest.raises(IntegrityError):
        with db_session.begin_nested():
            db_session.add(make_order(first_user_id, "IDEMPOTENCY-2"))
            db_session.flush()

    db_session.add(make_order(second_user_id, "IDEMPOTENCY-3"))
    db_session.commit()


def test_payment_attempt_and_commission_uniqueness_constraints(
    db_session: Session,
) -> None:
    user_id = uuid4()
    db_session.execute(
        Base.metadata.tables["auth.users"].insert().values(id=user_id)
    )
    profile = Profile(id=user_id)
    restaurant = Restaurant(name="Payment cafe", slug="payment-constraint-cafe")
    db_session.add_all([profile, restaurant])
    db_session.flush()
    order = Order(
        customer_id=user_id,
        restaurant_id=restaurant.id,
        order_number="PAYMENT-UNIQUE-001",
        subtotal=Decimal("10.00"),
        commission_amount=Decimal("0.50"),
        restaurant_amount=Decimal("9.50"),
        total_amount=Decimal("10.00"),
    )
    db_session.add(order)
    db_session.flush()

    first_attempt = Payment(
        order_id=order.id,
        amount=Decimal("10.00"),
        idempotency_key="payment-attempt-first",
    )
    db_session.add(first_attempt)
    db_session.commit()

    with pytest.raises(IntegrityError):
        with db_session.begin_nested():
            db_session.add(
                Payment(
                    order_id=order.id,
                    amount=Decimal("10.00"),
                    idempotency_key="payment-attempt-overlap",
                )
            )
            db_session.flush()

    first_attempt.status = "failed"
    db_session.commit()
    successful_attempt = Payment(
        order_id=order.id,
        amount=Decimal("10.00"),
        idempotency_key="payment-attempt-success",
        status="success",
    )
    db_session.add(successful_attempt)
    db_session.commit()

    with pytest.raises(IntegrityError):
        with db_session.begin_nested():
            db_session.add(
                Payment(
                    order_id=order.id,
                    amount=Decimal("10.00"),
                    idempotency_key="payment-after-success",
                )
            )
            db_session.flush()

    ledger_entry = CommissionLedger(
        order_id=order.id,
        restaurant_id=restaurant.id,
        payment_id=successful_attempt.id,
        entry_type="commission",
        amount=Decimal("0.50"),
    )
    db_session.add(ledger_entry)
    db_session.commit()

    with pytest.raises(IntegrityError):
        with db_session.begin_nested():
            db_session.add(
                CommissionLedger(
                    order_id=order.id,
                    restaurant_id=restaurant.id,
                    payment_id=successful_attempt.id,
                    entry_type="commission",
                    amount=Decimal("0.50"),
                )
            )
            db_session.flush()


def test_database_rejects_negative_amounts_and_nonpositive_quantities(
    db_session: Session,
) -> None:
    user_id = uuid4()
    auth_users = Base.metadata.tables["auth.users"]
    db_session.execute(auth_users.insert().values(id=user_id))
    profile = Profile(id=user_id)
    restaurant = Restaurant(name="Test restaurant", slug="test-restaurant")
    db_session.add_all([profile, restaurant])
    db_session.commit()
    profile_id = profile.id
    restaurant_id = restaurant.id

    order = Order(
        customer_id=profile_id,
        restaurant_id=restaurant_id,
        order_number="TEST-001",
        subtotal=Decimal("10.00"),
        commission_amount=Decimal("0.50"),
        restaurant_amount=Decimal("9.50"),
        total_amount=Decimal("10.00"),
    )
    db_session.add(order)
    db_session.commit()
    order_id = order.id

    def assert_rejected(record: Base) -> None:
        db_session.add(record)
        with pytest.raises(IntegrityError):
            db_session.commit()
        db_session.rollback()

    assert_rejected(
        MenuItem(
            restaurant_id=restaurant.id,
            name="Invalid price",
            price=Decimal("-0.01"),
        )
    )
    assert_rejected(
        Order(
            customer_id=profile_id,
            restaurant_id=restaurant_id,
            order_number="TEST-NEGATIVE",
            subtotal=Decimal("-1.00"),
            commission_amount=Decimal("0.00"),
            restaurant_amount=Decimal("0.00"),
            total_amount=Decimal("0.00"),
        )
    )
    assert_rejected(
        OrderItem(
            order_id=order_id,
            item_name="Invalid quantity",
            unit_price=Decimal("5.00"),
            quantity=0,
            line_total=Decimal("0.00"),
        )
    )
    assert_rejected(
        Payment(
            order_id=order_id,
            amount=Decimal("-0.01"),
            idempotency_key="negative-payment",
        )
    )
    assert_rejected(
        CommissionLedger(
            order_id=order_id,
            restaurant_id=restaurant_id,
            entry_type="commission",
            amount=Decimal("-0.01"),
        )
    )


def _create_refund_parents(
    db_session: Session,
) -> tuple[UUID, Restaurant, Order, Payment]:
    user_id = uuid4()
    db_session.execute(
        Base.metadata.tables["auth.users"].insert().values(id=user_id)
    )
    profile = Profile(id=user_id, role="admin")
    restaurant = Restaurant(
        name="Refund restaurant",
        slug=f"refund-restaurant-{uuid4().hex}",
    )
    db_session.add_all([profile, restaurant])
    db_session.flush()
    order = Order(
        customer_id=user_id,
        restaurant_id=restaurant.id,
        order_number=f"REFUND-{uuid4().hex}",
        subtotal=Decimal("10.00"),
        commission_amount=Decimal("0.50"),
        restaurant_amount=Decimal("9.50"),
        total_amount=Decimal("10.00"),
        order_status=OrderStatus.REJECTED.value,
        payment_status=PaymentStatus.SUCCESS.value,
    )
    db_session.add(order)
    db_session.flush()
    payment = Payment(
        order_id=order.id,
        provider_payment_id="pay_refund_model",
        amount=Decimal("10.00"),
        idempotency_key="refund-model-payment",
        status=PaymentStatus.SUCCESS.value,
    )
    db_session.add(payment)
    db_session.commit()
    return user_id, restaurant, order, payment


def test_refund_constraints_and_relationships(db_session: Session) -> None:
    user_id, _restaurant, order, payment = _create_refund_parents(db_session)
    refund = Refund(
        payment_id=payment.id,
        order_id=order.id,
        amount=Decimal("10.00"),
        reason="Rejected order",
        initiated_by=user_id,
        provider_idempotency_key="blref_model",
        status=RefundStatus.PENDING.value,
    )
    db_session.add(refund)
    db_session.commit()

    assert payment.refund is not None
    assert payment.refund.id == refund.id
    assert refund.order.id == order.id
    assert refund.admin.id == user_id


def test_refund_rejects_negative_amount(db_session: Session) -> None:
    user_id, _restaurant, order, payment = _create_refund_parents(db_session)
    invalid_refund = Refund(
        payment_id=payment.id,
        order_id=order.id,
        amount=Decimal("-0.01"),
        reason="Negative refund",
        initiated_by=user_id,
        provider_idempotency_key="blref_negative",
    )
    db_session.add(invalid_refund)
    with pytest.raises(IntegrityError):
        db_session.commit()
    db_session.rollback()


def test_commission_reversal_requires_refund_link(db_session: Session) -> None:
    _user_id, restaurant, order, _payment = _create_refund_parents(db_session)
    unlinked_reversal = CommissionLedger(
        order_id=order.id,
        restaurant_id=restaurant.id,
        entry_type="commission_reversal",
        amount=Decimal("0.50"),
    )
    db_session.add(unlinked_reversal)
    with pytest.raises(IntegrityError):
        db_session.commit()
    db_session.rollback()


def test_deleting_menu_item_preserves_order_item_snapshot(db_session: Session) -> None:
    user_id = uuid4()
    db_session.execute(
        Base.metadata.tables["auth.users"].insert().values(id=user_id)
    )
    profile = Profile(id=user_id)
    restaurant = Restaurant(name="Test restaurant", slug="snapshot-restaurant")
    db_session.add_all([profile, restaurant])
    db_session.flush()
    menu_item = MenuItem(
        restaurant_id=restaurant.id,
        name="Original name",
        price=Decimal("12.35"),
    )
    order = Order(
        customer=profile,
        restaurant=restaurant,
        order_number="TEST-002",
        subtotal=Decimal("24.70"),
        commission_amount=Decimal("1.24"),
        restaurant_amount=Decimal("23.46"),
        total_amount=Decimal("24.70"),
    )
    order_item = OrderItem(
        order=order,
        menu_item=menu_item,
        item_name="Original name",
        unit_price=Decimal("12.35"),
        quantity=2,
        line_total=Decimal("24.70"),
    )
    db_session.add(order_item)
    db_session.commit()

    db_session.delete(menu_item)
    db_session.commit()
    db_session.refresh(order_item)

    assert order_item.menu_item_id is None
    assert order_item.item_name == "Original name"
    assert order_item.unit_price == Decimal("12.35")


def test_menu_item_cannot_use_another_restaurants_category(db_session: Session) -> None:
    first_restaurant = Restaurant(name="First restaurant", slug="first-restaurant")
    second_restaurant = Restaurant(name="Second restaurant", slug="second-restaurant")
    db_session.add_all([first_restaurant, second_restaurant])
    db_session.flush()
    category = MenuCategory(
        restaurant_id=second_restaurant.id,
        name="Second restaurant category",
    )
    db_session.add(category)
    db_session.commit()
    first_restaurant_id = first_restaurant.id

    db_session.add(
        MenuItem(
            restaurant_id=first_restaurant_id,
            category_id=category.id,
            name="Invalid cross-restaurant item",
            price=Decimal("10.00"),
        )
    )
    with pytest.raises(IntegrityError):
        db_session.commit()


def test_menu_item_can_have_no_category(db_session: Session) -> None:
    restaurant = Restaurant(name="Uncategorized restaurant", slug="uncategorized-restaurant")
    db_session.add(restaurant)
    db_session.commit()
    restaurant_id = restaurant.id
    uncategorized_item = MenuItem(
        restaurant_id=restaurant_id,
        category_id=None,
        name="Uncategorized item",
        price=Decimal("10.00"),
    )
    db_session.add(uncategorized_item)
    db_session.commit()
    assert uncategorized_item.category_id is None


def test_order_item_line_total_must_match_quantity_calculation(
    db_session: Session,
) -> None:
    user_id = uuid4()
    db_session.execute(
        Base.metadata.tables["auth.users"].insert().values(id=user_id)
    )
    profile = Profile(id=user_id)
    restaurant = Restaurant(name="Calculation restaurant", slug="calculation-restaurant")
    db_session.add_all([profile, restaurant])
    db_session.flush()
    order = Order(
        customer=profile,
        restaurant=restaurant,
        order_number="TEST-CALCULATION",
        subtotal=Decimal("25.00"),
        commission_amount=Decimal("1.25"),
        restaurant_amount=Decimal("23.75"),
        total_amount=Decimal("25.00"),
    )
    db_session.add(order)
    db_session.commit()
    order_id = order.id

    correctly_calculated_item = OrderItem(
        order_id=order_id,
        item_name="Correct calculation",
        unit_price=Decimal("12.50"),
        quantity=2,
        line_total=Decimal("25.00"),
    )
    db_session.add(correctly_calculated_item)
    db_session.commit()
    assert correctly_calculated_item.line_total == Decimal("25.00")

    db_session.add(
        OrderItem(
            order_id=order_id,
            item_name="Incorrect calculation",
            unit_price=Decimal("12.50"),
            quantity=2,
            line_total=Decimal("24.99"),
        )
    )
    with pytest.raises(IntegrityError):
        db_session.commit()


@pytest.mark.parametrize(
    ("location_type", "customer_location"),
    [
        ("delivery", "Main Gate"),
        (OrderLocationType.CAMPUS.value, "   "),
        (OrderLocationType.CAMPUS.value, ""),
        (OrderLocationType.CAMPUS.value, None),
        (None, "Hostel 4"),
        (OrderLocationType.OUTSIDE.value, "x" * 501),
    ],
)
def test_order_location_constraints_reject_invalid_or_unpaired_values(
    db_session: Session,
    location_type: str | None,
    customer_location: str | None,
) -> None:
    user_id = uuid4()
    db_session.execute(
        Base.metadata.tables["auth.users"].insert().values(id=user_id)
    )
    profile = Profile(id=user_id)
    restaurant = Restaurant(name="Location cafe", slug=f"loc-{uuid4().hex[:8]}")
    db_session.add_all([profile, restaurant])
    db_session.flush()

    db_session.add(
        Order(
            customer_id=profile.id,
            restaurant_id=restaurant.id,
            order_number=f"LOC-{uuid4().hex[:8]}",
            subtotal=Decimal("10.00"),
            commission_amount=Decimal("0.50"),
            restaurant_amount=Decimal("9.50"),
            total_amount=Decimal("10.00"),
            order_location_type=location_type,
            customer_location=customer_location,
        )
    )
    with pytest.raises(IntegrityError):
        db_session.commit()


def test_pickup_verification_constraints_enforce_nonblank_and_nonnegative(
    db_session: Session,
) -> None:
    from datetime import datetime, timezone

    user_id, _restaurant, order, _payment = _create_refund_parents(db_session)
    order_id = order.id

    valid = PickupVerification(
        order_id=order_id,
        code_hash="0" * 64,
        code_ciphertext="gAAAAABtestciphertext",
        expires_at=datetime(2026, 12, 6, 12, 0, tzinfo=timezone.utc),
        failed_attempts=0,
        verified_by=user_id,
    )
    db_session.add(valid)
    db_session.commit()
    assert order.pickup_verification is not None
    assert order.pickup_verification.id == valid.id

    event = PickupVerificationEvent(
        pickup_verification_id=valid.id,
        order_id=order_id,
        event_type="issued",
        actor_id=user_id,
    )
    db_session.add(event)
    db_session.commit()
    assert valid.events[0].id == event.id

    db_session.delete(event)
    db_session.delete(valid)
    db_session.commit()
    db_session.get_bind().commit()

    bad_event = PickupVerificationEvent(
        pickup_verification_id=uuid4(),
        order_id=order_id,
        event_type="invalid_event",
        actor_id=user_id,
    )
    db_session.add(bad_event)
    with pytest.raises(IntegrityError):
        db_session.commit()
    db_session.rollback()

    for bad_row in (
        PickupVerification(
            order_id=order_id,
            code_hash="",
            code_ciphertext="cipher",
            expires_at=datetime(2026, 12, 6, 12, 0, tzinfo=timezone.utc),
        ),
        PickupVerification(
            order_id=order_id,
            code_hash="hash",
            code_ciphertext="",
            expires_at=datetime(2026, 12, 6, 12, 0, tzinfo=timezone.utc),
        ),
        PickupVerification(
            order_id=order_id,
            code_hash="hash",
            code_ciphertext="cipher",
            expires_at=datetime(2026, 12, 6, 12, 0, tzinfo=timezone.utc),
            failed_attempts=-1,
        ),
    ):
        db_session.add(bad_row)
        with pytest.raises(IntegrityError):
            db_session.commit()
        db_session.rollback()


def test_phase_f_refund_system_source_and_lease_constraints(
    db_session: Session,
) -> None:
    user_id, _restaurant, order, payment = _create_refund_parents(db_session)
    order_id = order.id
    payment_id = payment.id
    db_session.get_bind().commit()

    # Non-system refunds require a human initiator.
    db_session.add(
        Refund(
            payment_id=payment_id,
            order_id=order_id,
            amount=Decimal("10.00"),
            reason="Missing actor",
            source=RefundSource.RESTAURANT_REJECTION.value,
            initiated_by=None,
            provider_idempotency_key="blref_missing_actor",
        )
    )
    with pytest.raises(IntegrityError):
        db_session.commit()
    db_session.rollback()

    # Unpaired lease fields are rejected.
    db_session.add(
        Refund(
            payment_id=payment_id,
            order_id=order_id,
            amount=Decimal("10.00"),
            reason="Unpaired lease",
            source=RefundSource.AUTO_CANCEL_TIMEOUT.value,
            initiated_by=None,
            lease_token=uuid4(),
            lease_expires_at=None,
            provider_idempotency_key="blref_unpaired_lease",
        )
    )
    with pytest.raises(IntegrityError):
        db_session.commit()
    db_session.rollback()

    # System auto-cancel refunds allow initiated_by=None cleanly.
    system_refund = Refund(
        payment_id=payment_id,
        order_id=order_id,
        amount=Decimal("10.00"),
        reason="Auto-cancel timeout",
        source=RefundSource.AUTO_CANCEL_TIMEOUT.value,
        initiated_by=None,
        provider_idempotency_key="blref_valid_system",
        attempt_count=0,
    )
    db_session.add(system_refund)
    db_session.commit()
    assert system_refund.admin is None
    assert system_refund.source == RefundSource.AUTO_CANCEL_TIMEOUT.value


def test_phase_g_notification_model_constraints(db_session: Session) -> None:
    from datetime import datetime, timezone

    customer_id = uuid4()
    other_user_id = uuid4()
    customer = Profile(id=customer_id, role="customer")
    other_user = Profile(id=other_user_id, role="customer")
    restaurant = Restaurant(name="Model Cafe", slug="model-cafe", status="approved")
    db_session.add_all([customer, other_user, restaurant])
    db_session.flush()
    restaurant_id = restaurant.id

    order = Order(
        order_number="BL-MG-1",
        customer_id=customer_id,
        restaurant_id=restaurant_id,
        subtotal=Decimal("100.00"),
        commission_amount=Decimal("5.00"),
        restaurant_amount=Decimal("95.00"),
        total_amount=Decimal("100.00"),
        order_status=OrderStatus.PENDING_ACCEPTANCE.value,
        payment_status=PaymentStatus.SUCCESS.value,
    )
    db_session.add(order)
    db_session.flush()
    order_id = order.id

    endpoint_hash = "a" * 64
    sub1 = PushSubscription(
        user_id=customer_id,
        endpoint_hash=endpoint_hash,
        endpoint_ciphertext="enc-endpoint",
        p256dh_ciphertext="enc-p256dh",
        auth_ciphertext="enc-auth",
        content_encoding="aes128gcm",
        is_active=True,
    )
    db_session.add(sub1)
    db_session.flush()

    # Active endpoint cannot simultaneously belong to two users.
    with pytest.raises(IntegrityError):
        with db_session.begin_nested():
            db_session.add(
                PushSubscription(
                    user_id=other_user_id,
                    endpoint_hash=endpoint_hash,
                    endpoint_ciphertext="enc-endpoint-2",
                    p256dh_ciphertext="enc-p256dh-2",
                    auth_ciphertext="enc-auth-2",
                    is_active=True,
                )
            )
            db_session.flush()

    # Revoking active=False requires revoked_at.
    with pytest.raises(IntegrityError):
        with db_session.begin_nested():
            db_session.add(
                PushSubscription(
                    user_id=other_user_id,
                    endpoint_hash="b" * 64,
                    endpoint_ciphertext="enc-endpoint-3",
                    p256dh_ciphertext="enc-p256dh-3",
                    auth_ciphertext="enc-auth-3",
                    is_active=False,
                    revoked_at=None,
                )
            )
            db_session.flush()

    outbox = NotificationOutbox(
        event_type=NotificationEventType.ORDER_PAID.value,
        dedup_key=f"order.paid:{order_id}",
        order_id=order_id,
        restaurant_id=restaurant_id,
        customer_id=customer_id,
        topic=f"restaurant:{restaurant_id}",
        payload_json="{}",
    )
    db_session.add(outbox)
    db_session.flush()

    # Unpaired lease fields rejected on delivery.
    with pytest.raises(IntegrityError):
        with db_session.begin_nested():
            db_session.add(
                NotificationDelivery(
                    outbox_id=outbox.id,
                    channel=NotificationChannel.REALTIME.value,
                    target_key=f"topic:restaurant:{restaurant_id}",
                    status=NotificationDeliveryStatus.PENDING.value,
                    lease_token=uuid4(),
                    lease_expires_at=None,
                    next_attempt_at=datetime.now(timezone.utc),
                )
            )
            db_session.flush()
    db_session.rollback()


def test_admin_audit_log_constraints_and_defaults(db_session: Session) -> None:
    actor_id = uuid4()
    db_session.execute(Base.metadata.tables["auth.users"].insert(), [{"id": actor_id}])
    db_session.add(Profile(id=actor_id, role="admin"))
    db_session.flush()

    valid_entry = AdminAuditLog(
        actor_id=actor_id,
        action_type="restaurant.suspend",
        target_type="restaurant",
        target_id=uuid4(),
        target_label="Night Canteen",
        previous_state="approved",
        new_state="suspended",
    )
    db_session.add(valid_entry)
    db_session.flush()
    assert valid_entry.id is not None
    assert valid_entry.created_at is not None

    # Invalid target_type rejected by check constraint.
    with pytest.raises(IntegrityError):
        with db_session.begin_nested():
            db_session.add(
                AdminAuditLog(
                    actor_id=actor_id,
                    action_type="unknown.action",
                    target_type="invalid_target",
                    target_id=uuid4(),
                )
            )
            db_session.flush()
    db_session.rollback()
