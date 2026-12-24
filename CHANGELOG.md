# Changelog

All notable verified validation updates and documentation records for BiteLane are tracked in this file.


## 2026-12-24 — Production Migrations (`0017`–`0024`) & Phase M Financial Hardening (`feature/phase-k-pickup-bypass-hardening`)

- **Production Database (`dzrnmzouodvgwxeqcmzd`) Migrated to `0024_prevent_paid_batch_item_reassignment`**:
  - Pre-created `bitelane_realtime_menu_select` on `realtime.messages` and executed Alembic migrations `0017` through `0024` strictly in order on the production Supabase project `dzrnmzouodvgwxeqcmzd` (`0021` duplicate-owner check returned `0` rows).
  - Verified RLS enabled on Phase M tables (`vendor_ledger_entries`, `payout_batches`, `payout_batch_items`, `payout_audit_logs`) and `menu_seed_tombstones`, immutability triggers (`0023`, `0024` `BEFORE INSERT OR UPDATE OR DELETE` on `payout_batch_items`), `search_path=""`, and `EXECUTE` revoked from `PUBLIC`/`anon`/`authenticated`.
- **Phase M & PR #1 Financial Integrity Hardening (`991a357`)**:
  - Enforced strict captured Razorpay payment validation (`provider='razorpay'`, non-blank `provider_payment_id` and `provider_order_id`, positive `amount == order.total_amount`, `provider_amount == amount`, `currency == provider_currency == 'INR'`, single `success` payment) in `_has_verified_captured_payment` (`payouts.py`) for both `order.completed` and `ledger.sync`.
  - Enforced server-side reconciliation (`reconciliation_ok == True`, `reconciliation_discrepancy == 0.00`) inside `create_payout_batch` under row locks before creating payout batches or reserving entries.
  - Preserved the manual vendor payout model (UPI / bank transfer); automated Razorpay Route transfers remain out of scope.
- **Verification boundary:** Backend non-integration (`418 passed`), local PostgreSQL 16 integration (`147 passed`), frontend Vitest (`122 passed`), `oxlint` (`0` errors), `tsc -b` + `vite build`, and headless Chrome CDP viewport checks (`320px`–`430px`, mocked local auth/API) all passed. Live Render/Vercel deployments and live Razorpay acceptance testing remain **Pending**.


## 2026-12-19 — Catalog Completion, Pre-Launch Hardening & Hosting Preparation (Historical)

- **Complete Vendor Catalogs & Bundled Photography (`a21cd00`)**: Added `0018_catalog_seed_tracking` (`seed_key` partial unique indexes on `menu_categories`/`menu_items` plus RLS-enabled `menu_seed_tombstones`), expanded `vendor_catalog.py` to 56 Shop items, 45 unified Restaurant & Cafe items, and 12 Street Food items (`is_available=false` by default, tombstones prevent recreating deleted defaults), bundled 56 square (`384×384`, `< 40 KB`) local WebP product photos under `frontend/public/catalog/`, and upgraded `RestaurantManagementPage.tsx` with category reordering, item reassignment before deleting non-empty categories, custom photo upload/replace/remove restoring bundled defaults, and inline stock/edit/delete controls.
- **Staging & Hosting Readiness Hardening**:
  - Added PostgreSQL `FOR UPDATE` row locking on parent `Restaurant` inside `seed_vendor_catalog()` to serialize concurrent direct seeding attempts.
  - Added PostgreSQL connection pool sizing (`pool_size=5`, `max_overflow=10`, `pool_timeout=30`, `pool_recycle=1800`) in `backend/app/db/session.py` and a `no-store` `GET /ready` database readiness endpoint in `backend/app/api/health.py`.
  - Added `render.yaml` (`bitelane-api` with `--proxy-headers` + separate persistent `bitelane-worker` running `python -m app.worker`) and `frontend/vercel.json` (SPA fallback rewrites + `/sw.js` cache headers).
  - Expanded `test_migration_0017_postgres.py` to test the non-owner `postgres` validator branch against `realtime.messages` (`bitelane_realtime_menu_select`) alongside `test_health.py` readiness/pool checks.
- **Verification boundary (Historical):** Verified locally against SQLite/Vitest mocks and isolated local Docker PostgreSQL 16.16 at the time; production Supabase (`dzrnmzouodvgwxeqcmzd`) was subsequently migrated through `0024_prevent_paid_batch_item_reassignment` on `2026-12-24`.

## 2026-12-18 — Phase K Pickup Bypass Hardening (Feature Branch)

- Created `feature/phase-k-pickup-bypass-hardening` from the reviewed 22-file pickup-bypass implementation.
- Added a dedicated per-actor/restaurant/client-IP sliding-window limiter for `complete-without-otp` (default 5 requests per 60 seconds per backend worker), with a repeated-attempt API test.
- Hardened the PostgreSQL audit trigger function with an explicitly empty `search_path`; added a statement-level `BEFORE TRUNCATE` trigger alongside UPDATE/DELETE protection and PostgreSQL integration assertions.
- Updated PRD, architecture, development, and roadmap documentation to reflect the approved reason-required, immutable-audited OTP-bypass exception for owner/manager/staff.
- **Verification boundary:** changes are committed on this feature branch only. Automated tests have not been executed in this environment; migration `0016` has not been applied to staging or production.


## 2026-12-17 — Production Preflight & Phase 7 Security Migration Preparation (Historical)

### Verified Checks & Configuration (Historical)
- **Supabase Production Preflight (`dzrnmzouodvgwxeqcmzd`)**: Verified `alembic_version = 0014_vendor_types` (subsequently migrated through `0024` on `2026-12-24`), `realtime.messages` RLS (`relrowsecurity = true`, owner `supabase_realtime_admin`) with `bitelane_realtime_customer_select` and `bitelane_realtime_restaurant_select` (`SELECT`, `authenticated`), `GET /auth/v1/.well-known/jwks.json` HTTP `200` (`ES256`), and `GET /auth/v1/settings` HTTP `200` (`external.google = true`, `external.phone = false`).
- **Web Push & Worker Dry Tick**: Configured dedicated distinct `PICKUP_CODE_SECRET`, `PUSH_SUBSCRIPTION_ENCRYPTION_KEY`, and matching ECDSA P-256 `VAPID_PUBLIC_KEY` / `VAPID_PRIVATE_KEY` in gitignored local `backend/.env`; `validate_notification_settings()` returned zero warnings and `python -m app.worker --once` completed a clean non-mutating tick against the database (`orders = 0`).
- **Security Audit Migration (`0015_revoke_security_definer_exec`)**: Prepared idempotent/reversible Alembic migration `backend/alembic/versions/0015_revoke_security_definer_exec.py` plus unit/PostgreSQL integration tests (`backend/tests/test_migration_0015.py`, `backend/tests/integration/test_migration_0015_postgres.py`) to revoke `PUBLIC`, `anon`, and `authenticated` `EXECUTE` privileges on `public.handle_new_user()`, `public.handle_auth_user_email_updated()`, and `public.rls_auto_enable()` while preserving trigger execution (`postgres` / `supabase_auth_admin`).

### Historical External Gates (2026-12-17 Snapshot — Non-Current)
- The 2026-12-17 preflight noted migration `0015` (migrations `0015`–`0024` have since been applied and verified on production `dzrnmzouodvgwxeqcmzd` on `2026-12-24`) and Supabase Auth Leaked Password Protection.
- The 2026-12-17 checklist also noted future hosting prerequisites (`SUPABASE_SERVICE_ROLE_KEY`, Razorpay credentials, Web Push/VAPID variables on Render API/`app.worker`, Realtime `Allow public access` disabled, and HTTPS OAuth/CORS origins matching Vercel) — these are **not** current deployment instructions; current Render/Vercel deployment and separate live Razorpay acceptance testing (distinct from Razorpay Test Mode validation) remain **Pending**.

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
