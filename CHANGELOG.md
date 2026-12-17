# Changelog

All notable verified validation updates and documentation records for BiteLane are tracked in this file.

## 2026-12-17 — Local API, Menu & End-to-End Customer Order Journey Validation

### Verified Behavior
- **Health & environment**: `GET /health` passed in local development and reported `development`.
- **Public discovery & vendor-type filters**: `GET /public/restaurants` passed and returned one approved restaurant; vendor-type filtering for `shop`, `restaurant`, and `street_food` passed.
- **Public menu & inventory visibility**: Default `GET /public/restaurants/{slug}` (excluding unavailable items) and `?include_unavailable=true` (returning unavailable items with `is_available=false`) both passed.
- **Frontend UI visual check**: Frontend screenshot confirmed available products display **Add to cart** (`Add to Cart`) and unavailable products display **Out of Stock**.
- **Checkout & end-to-end journey test**:
  - Command: `pytest tests/test_phase_j_e2e_journey.py -k "full_end_to_end_customer_order_journey" -v`
  - Result: **`2 passed, 1 deselected`**
  - Coverage: Verified unavailable-item rejection during order creation (`POST /orders` returning **HTTP 409 Conflict**) and complete **Campus** and **Outside Campus** customer order journeys through discovery, cart, mocked Razorpay verification, kitchen transitions, pickup code retrieval, pickup verification, and completion.

### Limitations & Unverified Areas
- Automated backend E2E tests execute against an isolated SQLite database and mocked Razorpay HTTP responses (`httpx.MockTransport`), not live PostgreSQL row locks or live Razorpay APIs.
- The local API's exact connected Supabase project has not yet been independently identified.
- Repository Alembic head is `0014_vendor_types`; rollout across staging and production databases remains pending.
- No live payment, live Razorpay Checkout/webhook test, or production checkout verification has been performed.
