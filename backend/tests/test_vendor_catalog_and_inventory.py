"""Tests for vendor types, idempotent catalog seeding, stock toggles, and access control."""

from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
from uuid import UUID, uuid4

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, event, select
from sqlalchemy.orm import Session, sessionmaker

from app.api import admin as admin_api
from app.api import admin_restaurant_applications as admin_apps_api
from app.api.admin_vendor_invites import hash_invite_token
from app.api import orders as orders_api
from app.api import public_restaurants as public_api
from app.api import restaurant_applications as apps_api
from app.api import restaurant_menu as menu_api
from app.api import restaurants as restaurants_api
from app.auth.dependencies import AuthenticatedUser, get_current_user
from app.core.config import Settings, get_settings
from app.db.base import Base
from app.db.session import get_db
from app.models import (
    MenuCategory,
    MenuItem,
    Profile,
    ProfileRole,
    Restaurant,
    RestaurantMember,
    RestaurantMemberRole,
    RestaurantStatus,
    VendorInvite,
    VendorType,
)
from app.models.business import _supabase_auth_users
from app.services.vendor_catalog import seed_vendor_catalog


@pytest.fixture()
def vendor_env(tmp_path: Path):
    db_path = tmp_path / "vendor_catalog.sqlite"
    engine = create_engine(
        f"sqlite:///{db_path}",
        connect_args={"check_same_thread": False},
        future=True,
    )

    @event.listens_for(engine, "connect")
    def _enable_sqlite_fk(dbapi_connection, _connection_record) -> None:
        cursor = dbapi_connection.cursor()
        cursor.execute("PRAGMA foreign_keys=ON")
        cursor.close()

    scoped_engine = engine.execution_options(schema_translate_map={"auth": None})
    Base.metadata.create_all(scoped_engine)
    session_factory = sessionmaker(
        bind=scoped_engine,
        autoflush=False,
        autocommit=False,
        expire_on_commit=False,
        future=True,
    )
    state: dict[str, UUID] = {}

    app = FastAPI()
    app.include_router(apps_api.router)
    app.include_router(admin_api.router)
    app.include_router(admin_apps_api.router)
    app.include_router(restaurants_api.router)
    app.include_router(menu_api.router)
    app.include_router(public_api.router)
    app.include_router(orders_api.router)

    def override_get_db():
        with session_factory() as session:
            yield session

    def override_get_settings() -> Settings:
        return Settings(app_env="test")

    def override_current_user() -> AuthenticatedUser:
        return AuthenticatedUser(id=state["user_id"])

    app.dependency_overrides[get_db] = override_get_db
    app.dependency_overrides[get_settings] = override_get_settings
    app.dependency_overrides[get_current_user] = override_current_user

    try:
        with TestClient(app) as client:
            yield {
                "client": client,
                "session_factory": session_factory,
                "state": state,
            }
    finally:
        app.dependency_overrides.clear()
        engine.dispose()


def _create_profile(session: Session, *, role: str = ProfileRole.CUSTOMER.value) -> UUID:
    user_id = uuid4()
    session.execute(_supabase_auth_users.insert().values(id=user_id))
    session.add(
        Profile(
            id=user_id,
            full_name=f"User {user_id.hex[:6]}",
            email=f"{user_id.hex[:6]}@example.com",
            phone="+919876543210",
            default_location_type="campus",
            default_location="Hostel 1",
            role=role,
            profile_completed_at=datetime.now(timezone.utc),
        )
    )
    session.commit()
    return user_id


def test_shop_approval_seeds_expected_categories_items_and_is_idempotent(vendor_env) -> None:
    session_factory = vendor_env["session_factory"]
    client: TestClient = vendor_env["client"]
    state: dict[str, UUID] = vendor_env["state"]

    with session_factory() as session:
        owner_id = _create_profile(session)
        admin_id = _create_profile(session, role=ProfileRole.ADMIN.value)
        inv_tok = f"vc-shop-{uuid4().hex}"
        session.add(
            VendorInvite(
                token_hash=hash_invite_token(inv_tok),
                created_by=admin_id,
                expires_at=datetime.now(timezone.utc) + timedelta(hours=24),
            )
        )
        session.commit()

    state["user_id"] = owner_id
    apply_res = client.post(
        "/restaurant-applications",
        json={
            "invite_token": inv_tok,
            "name": "Hostel 4 Tuck Shop",
            "vendor_type": "shop",
            "description": "Night snacks and essentials",
            "address": "Hostel 4",
        },
    )
    assert apply_res.status_code == 201
    app_data = apply_res.json()
    assert app_data["vendor_type"] == "shop"
    shop_id = UUID(app_data["id"])

    with session_factory() as session:
        r = session.get(Restaurant, shop_id)
        assert r is not None
        r.fssai_status = "verified"
        session.commit()

    state["user_id"] = admin_id
    approve_res = client.post(
        f"/admin/restaurant-applications/{shop_id}/approve",
        json={"verified_vendor_type": "shop"},
    )
    assert approve_res.status_code == 200
    assert approve_res.json()["status"] == RestaurantStatus.APPROVED.value

    with session_factory() as session:
        categories = list(
            session.scalars(
                select(MenuCategory)
                .where(MenuCategory.restaurant_id == shop_id)
                .order_by(MenuCategory.display_order)
            ).all()
        )
        assert [(c.name, c.display_order) for c in categories] == [
            ("Beverages", 1),
            ("Maggi, Chai & Hot Snacks", 2),
            ("Chips & Namkeen", 3),
            ("Biscuits & Chocolates", 4),
            ("Soaps & Daily Essentials", 5),
            ("Fruits & Fresh", 6),
            ("Other", 99),
        ]

        items = list(
            session.scalars(select(MenuItem).where(MenuItem.restaurant_id == shop_id)).all()
        )
        assert all(category.is_active is True for category in categories)
        # 43 original Shop items + 13 newly appended Shop items = 56 items.
        assert len(items) == 56
        assert all(item.is_available is False for item in items)

        by_name = {item.name: item for item in items}
        assert by_name["Hot Prepared Masala Maggi"].price == Decimal("40.00")
        assert (
            by_name["Hot Prepared Masala Maggi"].image_url
            == "/catalog/masala-maggi.webp"
        )
        assert by_name["Masala Chai"].price == Decimal("10.00")
        assert sum(1 for item in items if "chai" in item.name.lower()) == 1
        assert by_name["Hot Coffee"].price == Decimal("20.00")
        assert by_name["Veg Patties"].price == Decimal("20.00")
        assert by_name["Diet Coke Can (300ml)"].price == Decimal("35.00")
        assert by_name["Campa Energy (250ml)"].price == Decimal("20.00")
        assert by_name["Amul Taaza Milk (500ml)"].price == Decimal("38.00")
        assert by_name["Mother Dairy Milk (Small Pack)"].price == Decimal("10.00")
        assert by_name["Dettol Soap (Small)"].price == Decimal("10.00")
        assert by_name["Dove Soap (Small)"].price == Decimal("10.00")
        # Verify all newly requested Shop items & exact /catalog/*.webp images.
        assert (by_name["Milk Packet (500ml)"].price, by_name["Milk Packet (500ml)"].image_url) == (Decimal("38.00"), "/catalog/milk-38.webp")
        assert (by_name["Milk Small Pack"].price, by_name["Milk Small Pack"].image_url) == (Decimal("10.00"), "/catalog/milk-10.webp")
        assert (by_name["Instant Coffee Sachet"].price, by_name["Instant Coffee Sachet"].image_url) == (Decimal("2.00"), "/catalog/coffee-sachet-2.webp")
        assert (by_name["Roasted Chana Pack"].price, by_name["Roasted Chana Pack"].image_url) == (Decimal("10.00"), "/catalog/roasted-chana.webp")
        assert (by_name["Lay's India's Magic Masala"].price, by_name["Lay's India's Magic Masala"].image_url) == (Decimal("10.00"), "/catalog/lays-magic-masala.webp")
        assert (by_name["Lay's American Style Cream & Onion"].price, by_name["Lay's American Style Cream & Onion"].image_url) == (Decimal("10.00"), "/catalog/lays-cream-onion.webp")
        assert (by_name["Kurkure Puffcorn"].price, by_name["Kurkure Puffcorn"].image_url) == (Decimal("10.00"), "/catalog/kurkure-puffcorn.webp")
        assert (by_name["Haldiram's Taka Tak (Chatpata Masala)"].price, by_name["Haldiram's Taka Tak (Chatpata Masala)"].image_url) == (Decimal("5.00"), "/catalog/taka-tak-5.webp")
        assert (by_name["Haldiram's Taka Tak (Regular Pack)"].price, by_name["Haldiram's Taka Tak (Regular Pack)"].image_url) == (Decimal("10.00"), "/catalog/taka-tak-10.webp")
        assert (by_name["Dove Shampoo Sachet"].price, by_name["Dove Shampoo Sachet"].image_url) == (Decimal("5.00"), "/catalog/dove-shampoo-5.webp")
        assert (by_name["Clinic Plus / Sunsilk Shampoo Sachet"].price, by_name["Clinic Plus / Sunsilk Shampoo Sachet"].image_url) == (Decimal("5.00"), "/catalog/shampoo-sachet-5.webp")
        assert (by_name["Surf Excel Sachet"].price, by_name["Surf Excel Sachet"].image_url) == (Decimal("10.00"), "/catalog/surf-excel-10.webp")
        assert (by_name["Banana (Kela — 1 kg)"].price, by_name["Banana (Kela — 1 kg)"].image_url) == (Decimal("60.00"), "/catalog/banana-1kg.webp")

        other_cat = categories[-1]
        assert other_cat.name == "Other"
        assert [i for i in items if i.category_id == other_cat.id] == []

        # Simulate vendor activating and customizing an item before re-seeding.
        chai = by_name["Masala Chai"]
        chai.is_available = True
        chai.price = Decimal("15.00")
        chai.description = "House special ginger masala chai"
        session.commit()

        # Re-running seeding must be idempotent and never reset vendor edits/activation.
        created_cats, created_items = seed_vendor_catalog(session, shop_id, VendorType.SHOP.value)
        session.commit()
        assert (created_cats, created_items) == (0, 0)
        refreshed_chai = session.get(MenuItem, chai.id)
        assert refreshed_chai is not None
        assert refreshed_chai.is_available is True
        assert refreshed_chai.price == Decimal("15.00")
        assert refreshed_chai.description == "House special ginger masala chai"
        assert (
            len(
                session.scalars(
                    select(MenuItem).where(MenuItem.restaurant_id == shop_id)
                ).all()
            )
            == len(items)
        )


def test_restaurant_and_street_food_approval_seed_exact_catalogs(vendor_env) -> None:
    session_factory = vendor_env["session_factory"]
    client: TestClient = vendor_env["client"]
    state: dict[str, UUID] = vendor_env["state"]

    with session_factory() as session:
        rest_owner_id = _create_profile(session)
        street_owner_id = _create_profile(session)
        admin_id = _create_profile(session, role=ProfileRole.ADMIN.value)
        inv_r1 = f"vc-r1-{uuid4().hex}"
        inv_r2 = f"vc-r2-{uuid4().hex}"
        inv_s1 = f"vc-s1-{uuid4().hex}"
        session.add_all(
            [
                VendorInvite(
                    token_hash=hash_invite_token(tok),
                    created_by=admin_id,
                    expires_at=datetime.now(timezone.utc) + timedelta(hours=24),
                )
                for tok in (inv_r1, inv_r2, inv_s1)
            ]
        )
        session.commit()

    state["user_id"] = rest_owner_id
    rest_app = client.post(
        "/restaurant-applications",
        json={"invite_token": inv_r1, "name": "Campus Dining Hall", "vendor_type": "restaurant"},
    ).json()
    # One vendor registration per account is strictly enforced.
    duplicate_vendor = client.post(
        "/restaurant-applications",
        json={"invite_token": inv_r2, "name": "Second Restaurant", "vendor_type": "restaurant"},
    )
    assert duplicate_vendor.status_code == 409

    state["user_id"] = street_owner_id
    street_app = client.post(
        "/restaurant-applications",
        json={"invite_token": inv_s1, "name": "Raju Chaat Tapri", "vendor_type": "street_food"},
    ).json()

    rest_id = UUID(rest_app["id"])
    street_id = UUID(street_app["id"])

    with session_factory() as session:
        for rid in (rest_id, street_id):
            r = session.get(Restaurant, rid)
            assert r is not None
            r.fssai_status = "verified"
        session.commit()

    state["user_id"] = admin_id
    assert (
        client.post(
            f"/admin/restaurant-applications/{rest_id}/approve",
            json={"verified_vendor_type": "restaurant"},
        ).status_code
        == 200
    )
    assert (
        client.post(
            f"/admin/restaurant-applications/{street_id}/approve",
            json={"verified_vendor_type": "street_food"},
        ).status_code
        == 200
    )

    with session_factory() as session:
        rest_cats = list(
            session.scalars(
                select(MenuCategory)
                .where(MenuCategory.restaurant_id == rest_id)
                .order_by(MenuCategory.display_order)
            ).all()
        )
        assert [(c.name, c.display_order) for c in rest_cats] == [
            ("Cafe & Coffee", 1),
            ("Starters", 2),
            ("Main Course", 3),
            ("Breads & Rice", 4),
            ("Combos", 5),
            ("Beverages", 6),
            ("Other", 99),
        ]
        rest_items = list(
            session.scalars(select(MenuItem).where(MenuItem.restaurant_id == rest_id)).all()
        )
        assert all(category.is_active is True for category in rest_cats)
        assert all(item.is_available is False for item in rest_items)
        # 5 Cafe & Coffee + 7 Starters + 4 Main Course + 4 Breads & Rice + 3 Combos + 22 Beverages = 45
        assert len(rest_items) == 45
        rest_by_name = {item.name: item for item in rest_items}
        assert rest_by_name["Paneer Butter Masala"].price == Decimal("170.00")
        assert rest_by_name["Hot Cafe Coffee (Cappuccino / Latte)"].price == Decimal("60.00")
        assert rest_by_name["Paneer Tikka Pizza"].price == Decimal("190.00")
        assert rest_by_name["Tandoori Butter Roti"].price == Decimal("15.00")
        assert rest_by_name["Paneer Curry + 2 Butter Naan Combo"].price == Decimal("150.00")
        assert {item.price for item in rest_items if item.name.startswith("Coca-Cola")} == {
            Decimal("20.00"),
            Decimal("40.00"),
            Decimal("50.00"),
            Decimal("100.00"),
        }

        street_cats = list(
            session.scalars(
                select(MenuCategory)
                .where(MenuCategory.restaurant_id == street_id)
                .order_by(MenuCategory.display_order)
            ).all()
        )
        assert [(c.name, c.display_order) for c in street_cats] == [
            ("Momos & Rolls", 1),
            ("Chaat & Snacks", 2),
            ("Fast Food", 3),
            ("Other", 99),
        ]
        assert all(category.is_active is True for category in street_cats)
        street_items = list(
            session.scalars(select(MenuItem).where(MenuItem.restaurant_id == street_id)).all()
        )
        assert len(street_items) == 12
        assert all(item.is_available is False for item in street_items)
        street_by_name = {item.name: item for item in street_items}
        assert street_by_name["Veg Momos (Steamed)"].price == Decimal("50.00")
        assert street_by_name["Kurkure Cheese Corn Momos"].price == Decimal("90.00")
        assert street_by_name["Pani Puri (6 pcs)"].price == Decimal("30.00")
        assert street_by_name["Paneer Chowmein"].price == Decimal("90.00")

        # Verify every bundled local /catalog/*.webp asset resolves to a real file in frontend/public/.
        public_dir = Path(__file__).resolve().parents[2] / "frontend" / "public"
        for item in (*rest_items, *street_items):
            assert item.image_url and item.image_url.startswith("/catalog/")
            assert (public_dir / item.image_url.lstrip("/")).is_file()

    # Public discovery separates vendor types cleanly when filtering.
    shops = client.get("/public/restaurants?vendor_type=shop").json()
    restaurants = client.get("/public/restaurants?vendor_type=restaurant").json()
    street_foods = client.get("/public/restaurants?vendor_type=street_food").json()
    assert shops == []
    assert [r["slug"] for r in restaurants] == [rest_app["slug"]]
    assert [r["slug"] for r in street_foods] == [street_app["slug"]]


def test_availability_toggle_security_and_checkout_rejection(vendor_env) -> None:
    session_factory = vendor_env["session_factory"]
    client: TestClient = vendor_env["client"]
    state: dict[str, UUID] = vendor_env["state"]

    with session_factory() as session:
        owner_id = _create_profile(session)
        manager_id = _create_profile(session)
        staff_id = _create_profile(session)
        outsider_id = _create_profile(session)
        customer_id = _create_profile(session)

        shop = Restaurant(
            name="Night Tuck",
            slug="night-tuck",
            vendor_type=VendorType.SHOP.value,
            status=RestaurantStatus.APPROVED.value,
        )
        session.add(shop)
        session.flush()
        session.add_all(
            [
                RestaurantMember(
                    restaurant_id=shop.id,
                    user_id=owner_id,
                    role=RestaurantMemberRole.OWNER.value,
                ),
                RestaurantMember(
                    restaurant_id=shop.id,
                    user_id=manager_id,
                    role=RestaurantMemberRole.MANAGER.value,
                ),
                RestaurantMember(
                    restaurant_id=shop.id,
                    user_id=staff_id,
                    role=RestaurantMemberRole.STAFF.value,
                ),
            ]
        )
        seed_vendor_catalog(session, shop.id, VendorType.SHOP.value)
        session.commit()
        shop_id = shop.id
        maggi = session.scalar(
            select(MenuItem).where(
                MenuItem.restaurant_id == shop_id,
                MenuItem.name == "Hot Prepared Masala Maggi",
            )
        )
        assert maggi is not None
        assert maggi.is_available is False
        maggi_id = maggi.id

    # Vendors cannot mutate vendor_type or commission_rate.
    state["user_id"] = owner_id
    forbid_type_patch = client.patch(
        f"/restaurants/{shop_id}",
        json={"vendor_type": "restaurant"},
    )
    assert forbid_type_patch.status_code == 422
    forbid_commission_patch = client.patch(
        f"/restaurants/{shop_id}",
        json={"commission_rate": "0.00"},
    )
    assert forbid_commission_patch.status_code == 422

    # Manually created menu item defaults to available and stays unaffected by re-seeding.
    manual_create = client.post(
        f"/restaurants/{shop_id}/menu/items",
        json={"name": "Special Bun Maska", "price": "25.00"},
    )
    assert manual_create.status_code == 201
    manual_item_id = UUID(manual_create.json()["id"])
    assert manual_create.json()["is_available"] is True

    # Non-member cannot toggle availability (strict tenant isolation: 404).
    state["user_id"] = outsider_id
    outsider_res = client.patch(
        f"/restaurants/{shop_id}/menu/items/{maggi_id}/availability",
        json={"is_available": True},
    )
    assert outsider_res.status_code == 404

    # Seeded Maggi starts unavailable so customer direct checkout returns 409 Conflict.
    state["user_id"] = customer_id
    order_payload = {
        "restaurant_slug": "night-tuck",
        "items": [{"menu_item_id": str(maggi_id), "quantity": 1}],
        "order_location_type": "campus",
        "customer_location": "Hostel 4 Gate",
    }
    blocked_initial = client.post(
        "/orders",
        json=order_payload,
        headers={"Idempotency-Key": str(uuid4())},
    )
    assert blocked_initial.status_code == 409

    # Public default hides unactivated seeded items while include_unavailable=true surfaces them as Out of Stock.
    default_public = client.get("/public/restaurants/night-tuck").json()
    default_item_ids = {
        item["id"]
        for cat in default_public["categories"]
        for item in cat["items"]
    } | {item["id"] for item in default_public["uncategorized_items"]}
    assert str(maggi_id) not in default_item_ids
    assert str(manual_item_id) in default_item_ids

    full_public = client.get("/public/restaurants/night-tuck?include_unavailable=true").json()
    maggi_public = next(
        item
        for cat in full_public["categories"]
        for item in cat["items"]
        if item["id"] == str(maggi_id)
    )
    assert maggi_public["is_available"] is False

    # Owner and manager can both toggle availability and edit prices; staff can toggle availability only (403 on price edit).
    state["user_id"] = owner_id
    assert (
        client.patch(
            f"/restaurants/{shop_id}/menu/items/{maggi_id}/availability",
            json={"is_available": True},
        ).json()["is_available"]
        is True
    )
    assert (
        client.patch(
            f"/restaurants/{shop_id}/menu/items/{maggi_id}",
            json={"price": "45.00"},
        ).status_code
        == 200
    )

    state["user_id"] = manager_id
    assert (
        client.patch(
            f"/restaurants/{shop_id}/menu/items/{maggi_id}/availability",
            json={"is_available": False},
        ).json()["is_available"]
        is False
    )
    assert (
        client.patch(
            f"/restaurants/{shop_id}/menu/items/{maggi_id}",
            json={"price": "42.00"},
        ).status_code
        == 200
    )

    state["user_id"] = staff_id
    assert (
        client.patch(
            f"/restaurants/{shop_id}/menu/items/{maggi_id}",
            json={"price": "1.00"},
        ).status_code
        == 403
    )

    # Staff activates seeded item -> direct checkout succeeds; re-seeding does not deactivate either item.
    on_res = client.patch(
        f"/restaurants/{shop_id}/menu/items/{maggi_id}/availability",
        json={"is_available": True},
    )
    assert on_res.status_code == 200
    assert on_res.json()["is_available"] is True

    with session_factory() as session:
        assert seed_vendor_catalog(session, shop_id, VendorType.SHOP.value) == (0, 0)
        session.commit()
        assert session.get(MenuItem, maggi_id).is_available is True
        assert session.get(MenuItem, manual_item_id).is_available is True

    state["user_id"] = customer_id
    ok_order = client.post(
        "/orders",
        json=order_payload,
        headers={"Idempotency-Key": str(uuid4())},
    )
    assert ok_order.status_code == 201


def test_full_menu_customization_preservation_tombstones_and_isolation(vendor_env) -> None:
    session_factory = vendor_env["session_factory"]
    client: TestClient = vendor_env["client"]
    state: dict[str, UUID] = vendor_env["state"]

    with session_factory() as session:
        owner_a = _create_profile(session)
        owner_b = _create_profile(session)
        customer_id = _create_profile(session)

        rest_a = Restaurant(
            name="BiteLane Bistro",
            slug="bitelane-bistro",
            vendor_type=VendorType.RESTAURANT.value,
            status=RestaurantStatus.APPROVED.value,
        )
        rest_b = Restaurant(
            name="Other Kitchen",
            slug="other-kitchen",
            vendor_type=VendorType.STREET_FOOD.value,
            status=RestaurantStatus.APPROVED.value,
        )
        session.add_all([rest_a, rest_b])
        session.flush()
        session.add_all(
            [
                RestaurantMember(
                    restaurant_id=rest_a.id,
                    user_id=owner_a,
                    role=RestaurantMemberRole.OWNER.value,
                ),
                RestaurantMember(
                    restaurant_id=rest_b.id,
                    user_id=owner_b,
                    role=RestaurantMemberRole.OWNER.value,
                ),
            ]
        )
        seed_vendor_catalog(session, rest_a.id, VendorType.RESTAURANT.value)
        seed_vendor_catalog(session, rest_b.id, VendorType.STREET_FOOD.value)
        session.commit()
        rest_a_id = rest_a.id
        rest_b_id = rest_b.id

        paneer = session.scalar(
            select(MenuItem).where(
                MenuItem.restaurant_id == rest_a_id,
                MenuItem.name == "Paneer Butter Masala",
            )
        )
        naan = session.scalar(
            select(MenuItem).where(
                MenuItem.restaurant_id == rest_a_id,
                MenuItem.name == "Butter Naan",
            )
        )
        main_course = session.scalar(
            select(MenuCategory).where(
                MenuCategory.restaurant_id == rest_a_id,
                MenuCategory.name == "Main Course",
            )
        )
        assert paneer is not None and naan is not None and main_course is not None
        paneer_id = paneer.id
        naan_id = naan.id
        main_course_id = main_course.id

    # 1. Create, rename, and reorder a category; move Paneer Butter Masala and customize everything.
    state["user_id"] = owner_a
    chef_cat = client.post(
        f"/restaurants/{rest_a_id}/menu/categories",
        json={"name": "House Specials", "display_order": 0},
    )
    assert chef_cat.status_code == 201
    chef_cat_id = chef_cat.json()["id"]

    renamed_cat = client.patch(
        f"/restaurants/{rest_a_id}/menu/categories/{chef_cat_id}",
        json={"name": "Chef Special", "display_order": 0},
    )
    assert renamed_cat.status_code == 200
    assert renamed_cat.json()["name"] == "Chef Special"

    custom_edit = client.patch(
        f"/restaurants/{rest_a_id}/menu/items/{paneer_id}",
        json={
            "name": "Special Paneer Butter Masala",
            "price": "190.00",
            "description": "Slow simmered signature curry",
            "category_id": chef_cat_id,
            "image_url": "https://cdn.example.com/special-paneer.webp",
            "is_available": True,
        },
    )
    assert custom_edit.status_code == 200
    assert custom_edit.json()["name"] == "Special Paneer Butter Masala"
    assert Decimal(custom_edit.json()["price"]) == Decimal("190.00")
    assert custom_edit.json()["category_id"] == chef_cat_id
    assert custom_edit.json()["is_available"] is True

    # Invalid negative price and cross-vendor category are rejected.
    assert (
        client.patch(
            f"/restaurants/{rest_a_id}/menu/items/{paneer_id}",
            json={"price": "-5.00"},
        ).status_code
        == 422
    )
    state["user_id"] = owner_b
    other_cat_id = client.get(f"/restaurants/{rest_b_id}/menu/categories").json()[0]["id"]
    state["user_id"] = owner_a
    assert (
        client.patch(
            f"/restaurants/{rest_a_id}/menu/items/{paneer_id}",
            json={"category_id": other_cat_id},
        ).status_code
        == 404
    )

    # Removing custom image restores the original bundled default photo even though item was renamed.
    restored_img = client.patch(
        f"/restaurants/{rest_a_id}/menu/items/{paneer_id}",
        json={"image_url": None},
    )
    assert restored_img.status_code == 200
    assert restored_img.json()["image_url"] == "/catalog/paneer-butter-masala.webp"

    # Cross-vendor isolation: owner_b cannot mutate or delete owner_a items or categories.
    state["user_id"] = owner_b
    assert (
        client.patch(
            f"/restaurants/{rest_a_id}/menu/items/{paneer_id}",
            json={"price": "1.00"},
        ).status_code
        == 404
    )
    assert client.delete(f"/restaurants/{rest_a_id}/menu/items/{naan_id}").status_code == 404

    # Deleting a non-empty category without reassignment returns 409; reassigning moves items and deletes cleanly.
    state["user_id"] = owner_a
    assert client.delete(f"/restaurants/{rest_a_id}/menu/categories/{main_course_id}").status_code == 409
    reassign_del = client.delete(
        f"/restaurants/{rest_a_id}/menu/categories/{main_course_id}?reassign_to_category_id={chef_cat_id}"
    )
    assert reassign_del.status_code == 204

    # Delete a seeded default item -> tombstoned so re-seeding never recreates it.
    assert client.delete(f"/restaurants/{rest_a_id}/menu/items/{naan_id}").status_code == 204

    with session_factory() as session:
        assert seed_vendor_catalog(session, rest_a_id, VendorType.RESTAURANT.value) == (0, 0)
        session.commit()
        rest_a_items = list(
            session.scalars(select(MenuItem).where(MenuItem.restaurant_id == rest_a_id)).all()
        )
        assert not any(entry.name == "Paneer Butter Masala" for entry in rest_a_items)
        assert not any(entry.name == "Butter Naan" for entry in rest_a_items)
        rechecked_special = session.get(MenuItem, paneer_id)
        assert rechecked_special is not None
        assert rechecked_special.name == "Special Paneer Butter Masala"
        assert rechecked_special.price == Decimal("190.00")
        assert rechecked_special.is_available is True

    # Place order, then delete the item -> historical order snapshot stays untouched.
    state["user_id"] = customer_id
    placed = client.post(
        "/orders",
        json={
            "restaurant_slug": "bitelane-bistro",
            "items": [{"menu_item_id": str(paneer_id), "quantity": 1}],
            "order_location_type": "campus",
            "customer_location": "Main Gate",
        },
        headers={"Idempotency-Key": str(uuid4())},
    )
    assert placed.status_code == 201
    order_id = placed.json()["id"]

    pub_menu = client.get("/public/restaurants/bitelane-bistro").json()
    assert pub_menu["categories"][0]["name"] == "Chef Special"
    assert any(i["name"] == "Special Paneer Butter Masala" for i in pub_menu["categories"][0]["items"])

    state["user_id"] = owner_a
    assert client.delete(f"/restaurants/{rest_a_id}/menu/items/{paneer_id}").status_code == 204

    state["user_id"] = customer_id
    detail = client.get(f"/orders/{order_id}")
    assert detail.status_code == 200
    assert detail.json()["items"][0]["item_name"] == "Special Paneer Butter Masala"
    assert detail.json()["items"][0]["unit_price"] == "190.00"
