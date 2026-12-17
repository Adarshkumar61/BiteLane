# Changelog

All notable verified validation updates and documentation records for BiteLane are tracked in this file.

## 2026-12-17 — Customer UI/UX, Performance & Security Upgrade

### Implemented Improvements (No Schema, Migration, or API Contract Changes)
- **Clean Minimal UI & Tactile Feedback**: Added restrained 150 ms tactile transitions (`cursor-pointer`, `disabled:cursor-not-allowed`, `active:scale-[0.98] motion-reduce:active:scale-100`) on `frontend/src/components/ui/Button.tsx` and interactive discovery, cart, and order cards while preserving warm orange/cream styling and 44 px touch targets across `LandingPage.tsx`, `PublicRestaurantPage.tsx`, `CartPage.tsx`, and `CustomerOrdersPage.tsx`.
- **`ADD` Button & Quantity Stepper (`1–20`)**: Extracted memoized `MenuProductRow` cards in `frontend/src/pages/PublicRestaurantPage.tsx` with per-item Zustand selectors, high-contrast `ADD` button, centered `[ − qty + ]` stepper capped at `MAX_ITEM_QUANTITY = 20`, inline `In cart` feedback, and decrement-to-zero item removal. Hardened `frontend/src/stores/cart-store.ts` (`bitelane-customer-cart`, `version: 6`) to sanitize invalid persisted quantities cleanly without losing valid guest carts, while keeping backend `POST /orders` quantity validation at `1–99`.
- **Sticky Floating Cart Bar**: Added `frontend/src/components/cart/StickyCartBar.tsx`, `frontend/src/lib/cart-ui.ts`, and bottom-padding coordination in `frontend/src/components/layout/AppShell.tsx` using live TanStack Query menu prices (only displaying a subtotal when every cart item resolves to an available menu item, otherwise displaying a clear `Price unverified` / review state; hidden on `/cart`, auth, restaurant, and admin routes).
- **Fixed Thumbnail Layout & 6-Category Fallbacks**: Upgraded `frontend/src/components/menu/ItemThumbnail.tsx` to `80×80` square (`aspect-square`) lazy thumbnails with loading skeleton state (`onLoad`) and smart `onError` SVG fallbacks across Biscuits & Snacks, Maggi & Instant, Chai & Coffee, Street Food, Soaps & Daily Essentials, and Beverages.
- **Unlocked Cart & Pickup Controls with Snapshot Separation & Async Race Guards**: Removed all checkout-based cart and pickup-location locks from `frontend/src/stores/cart-store.ts`, `frontend/src/pages/CartPage.tsx`, and `frontend/src/pages/PublicRestaurantPage.tsx`. Customers can always edit items, quantities, clear cart, switch Campus / Outside Campus, and edit pickup details or special instructions; editing detaches prior order/payment bindings onto a read-only `previousOrder` notice so existing server orders remain immutable and edited carts create a separate order with a fresh idempotency key. Added await-boundary operation/order/payment-key and cart-fingerprint guards across `createOrder`, `fetchPaymentAttempt`, `startPaymentAttempt`, and `loadRazorpayCheckout` so in-flight responses for edited checkouts never attach stale IDs or open Razorpay for an old order.
- **Privacy & Authorization Hardening + RLS Audit**: Added `backend/tests/test_customer_privacy_security.py` and `frontend/src/pages/CustomerUXAndSecurity.test.tsx`, and verified read-only on staging Supabase (`dzrnmzouodvgwxeqcmzd`) that all `16` `public.*` tables have `relrowsecurity = true` with `policy_count = 0` while FastAPI SQL filters enforce tenant/customer ownership.

### Limitations
- Local `BITELANE_TEST_DATABASE_URL` is unset, so live PostgreSQL migration/concurrency tests in `backend/tests/integration/` that require a PostgreSQL database are skipped; local automated verification used SQLite, `httpx.MockTransport`, and Vitest mocks.
- Live browser visual/touch interaction on a phone viewport and live production Razorpay checkout remain outside automated test coverage.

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
- Repository Alembic head is `0014_vendor_types`; staging has been verified at `0014_vendor_types`, while production database rollout remains pending.
- No live payment, live Razorpay Checkout/webhook test, Supabase Realtime Broadcast delivery check, Web Push relay check, or production checkout verification has been performed.
