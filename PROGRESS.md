# BiteLane Implementation Progress (`PROGRESS.md`)

**Date:** 2026-12-24  
**Branch:** `main` (Phase K–M implementation and documentation changes merged; this file does not describe a local working-tree state)  
**Scope:** Current implementation progress for security/lifecycle hardening, real-time menu and order updates, partner UX, pickup flows, and Phase M vendor earnings/manual payout hardening.

---

## 1. Completed Work & Fixes

### A. Deleted / Disabled Owner Security & Session Revocation
- **Orphaned Shop Cleanup Trigger ([`0020_security_ux_lifecycle.py`](backend/alembic/versions/0020_security_ux_lifecycle.py)):**
  - Added schema-aware PostgreSQL trigger functions `cleanup_orphaned_restaurant`, `handle_restaurant_member_owner_change` (`AFTER DELETE OR UPDATE OF role, user_id` on `restaurant_members`), and `handle_profile_disabled_owner_change` (`AFTER UPDATE OF disabled_at` on `profiles`), with `EXECUTE` revoked from `PUBLIC`, `anon`, and `authenticated`.
  - When an owner's Supabase Auth account is deleted (`auth.users` → `profiles` → `restaurant_members` cascade) or disabled and zero non-disabled owners remain:
    - Restaurants with **no** `orders` or `commission_ledger` references are deleted immediately.
    - Restaurants **with** financial records (`ON DELETE RESTRICT` integrity) are immediately transitioned to `status = 'suspended'` and `is_closed = true` so they vanish from public discovery, menus, and ordering.
- **Auto Sign-Out on Rejected/Deleted Accounts ([`useCurrentProfile.ts`](frontend/src/hooks/useCurrentProfile.ts), [`SiteHeader.tsx`](frontend/src/components/layout/SiteHeader.tsx)):**
  - Automatically signs out the client session when `GET /auth/me` fails with `401` or `403` (`not provisioned` / `disabled` / `suspended`), preventing deleted accounts from retaining cached browser sessions.

### B. Partner Onboarding, Single-Shop Rule & Optional KYC
- **One Shop Per User ([`restaurant_applications.py`](backend/app/api/restaurant_applications.py), [`RestaurantApplicationPage.tsx`](frontend/src/pages/RestaurantApplicationPage.tsx)):**
  - `POST /restaurant-applications` enforces at most one non-rejected vendor membership per user (`409 Conflict`).
  - Added optional KYC metadata columns (`owner_full_name`, `fssai_number`, `pan_number`, `gst_number`) on `restaurants` in `0020_security_ux_lifecycle` and [`business.py`](backend/app/models/business.py) with Pydantic format validation (remaining unreadable to `anon`/`authenticated` under `0019_public_api_rls_hardening` column grants).
  - After form submission on `/partner/apply`, the vendor-type selector and application form close cleanly and render **"Application verification is in process."**; existing vendor accounts see the single-shop status block instead of the application form.

### C. Vendor Menu Management & Real-Time Stock Sync
- **Immediate Edit Save Closure & Collapsible Profile Form ([`RestaurantManagementPage.tsx`](frontend/src/pages/RestaurantManagementPage.tsx)):**
  - Updated `mutation.onSuccess` to update local TanStack Query caches directly (`queryClient.setQueryData`) and trigger background public invalidations so clicking **Save item** closes `MenuItemForm` immediately.
  - Collapsed `Restaurant profile & hours` behind a **Restaurant profile & hours** toggle button (closed by default and auto-closed on save) so categories and menu items appear at the top.
- **`Out of Stock` ↔ `Mark Available` Live Sync ([`useMenuRealtime.ts`](frontend/src/hooks/useMenuRealtime.ts), [`PublicRestaurantPage.tsx`](frontend/src/pages/PublicRestaurantPage.tsx)):**
  - Fixed stale 30-second HTTP cache reads (`Cache-Control: max-age=30` on `GET /public/restaurants/{slug}`): `useMenuRealtime` notifies `onEvent` before `invalidateQueries` and `PublicRestaurantPage` forces `cache: 'no-store'` on Realtime `menu.updated` / `menu.availability_updated` and reconnect events, alongside invalidating `['public-restaurants']` and shortening disconnected/reconnecting fallback polling to `5s`.

### D. Pickup Completion (`<= ₹49`), Inline Errors & Streamlined Vendor Orders
- **`Complete pickup` Fix & Inline OTP Error Handling ([`restaurant_orders.py`](backend/app/api/restaurant_orders.py), [`api.ts`](frontend/src/lib/api.ts), [`RestaurantOrdersPage.tsx`](frontend/src/pages/RestaurantOrdersPage.tsx)):**
  - Updated `complete_low_value_restaurant_order_pickup` to accept `Body(default=None)` and updated `completeRestaurantOrderPickup` to send `{}`.
  - Stopped `mutation.onError` from invalidating the orders list on failed pickup actions (preventing page reload flicker), cleared `pickupCodeInput` automatically on invalid OTP errors, and rendered error messages inline inside both the **Complete pickup** (`<= ₹49`) card and **Verify Pickup OTP** (`> ₹49`) card.
- **Scannable Order Cards & Direct `Accept` → `Mark ready for pickup` ([`RestaurantOrdersPage.tsx`](frontend/src/pages/RestaurantOrdersPage.tsx), [`CustomerOrdersPage.tsx`](frontend/src/pages/CustomerOrdersPage.tsx)):**
  - Left order cards highlight item names/quantities and net price with pickup type badge and a compact `#...` reference.
  - Removed the **Mark preparing** button from vendor order controls so accepted orders move directly to **Mark ready for pickup** (`POST /preparing` API route preserved for compatibility). Customer tracking UI displays `accepted` and `preparing` as **"Order is preparing"**.
- **Vendor Net Income Metrics (After 5% Platform Fee) ([`restaurants.py`](backend/app/api/restaurants.py), [`restaurant_orders.py`](backend/app/api/restaurant_orders.py), [`RestaurantDashboardPage.tsx`](frontend/src/pages/RestaurantDashboardPage.tsx), [`SiteHeader.tsx`](frontend/src/components/layout/SiteHeader.tsx), [`money.ts`](frontend/src/lib/money.ts)):**
  - Added `today_net_income` (IST calendar day) and `lifetime_net_income` to `GET /restaurants/mine/summary` from `Order.restaurant_amount` (paid non-cancelled/non-rejected/non-expired/non-refunded orders) and added `subtotal`, `commission_amount`, and `restaurant_amount` to `RestaurantOrderResponse`.
  - Displayed per-order net payout on `RestaurantOrdersPage` and Today/Lifetime net income across `RestaurantDashboardPage`, `RestaurantOrdersPage`, and `SiteHeader`.

### E. Every-Step Live Notifications, Push OTP & Customer Sticky Order Bar
- **Outbox Events & Best-Effort Immediate Broadcasts ([`business.py`](backend/app/models/business.py), [`notifications.py`](backend/app/services/notifications.py), [`payments.py`](backend/app/api/payments.py), [`webhooks.py`](backend/app/api/webhooks.py), [`restaurant_orders.py`](backend/app/api/restaurant_orders.py), [`refunds.py`](backend/app/services/refunds.py), [`auto_cancel.py`](backend/app/services/auto_cancel.py)):**
  - Extended `NotificationEventType` and `ck_notification_outbox_event_type` to include `order.accepted`, `order.preparing`, `order.rejected`, and `order.cancelled` alongside `order.paid`, `order.ready_for_pickup`, and `order.completed`.
  - Added `dispatch_order_outbox_realtime_best_effort` after DB commits so connected Supabase Realtime clients update immediately instead of waiting for background worker polls, while preserving durable `NotificationOutbox` / `NotificationDelivery` deduplication.
  - Updated `claim_due_notification_delivery` to decrypt `pickup_code` transiently in memory **only** for encrypted Web Push dispatch on `order.ready_for_pickup` (`> ₹49`), leaving `NotificationOutbox.payload_json` without `pickup_code`. Added foreground browser notifications on `CustomerOrdersPage` when notification permission is granted.
- **Sticky Customer Active-Order Bar ([`StickyActiveOrderBar.tsx`](frontend/src/components/orders/StickyActiveOrderBar.tsx), [`AppShell.tsx`](frontend/src/components/layout/AppShell.tsx), [`orders.py`](backend/app/api/orders.py)):**
  - Added `image_url` on `OrderItemSnapshotResponse` and `logo_url` on `OrderRestaurantResponse`.
  - Added `StickyActiveOrderBar` across customer browsing pages showing item thumbnail, item summary, live status, 4-digit OTP (or `No OTP needed` for `<= ₹49`), and `Track order` link.

### F. Role UI Separation
- Updated [`SiteHeader.tsx`](frontend/src/components/layout/SiteHeader.tsx), [`LandingPage.tsx`](frontend/src/pages/LandingPage.tsx), and [`AccountPage.tsx`](frontend/src/pages/AccountPage.tsx) so vendor accounts (`has_restaurant_access` / active or pending membership) do not see customer **My orders**, **Cart**, or duplicate **Register your Shop / Restaurant** CTAs, and instead see vendor workspace controls and net earnings.

---

## 2. Changed & New Files Summary

- **Migrations & Models:** `backend/alembic/versions/0020_security_ux_lifecycle.py`, `backend/app/models/business.py`
- **Backend APIs & Services:** `backend/app/api/orders.py`, `backend/app/api/payments.py`, `backend/app/api/restaurant_applications.py`, `backend/app/api/restaurant_orders.py`, `backend/app/api/restaurants.py`, `backend/app/api/webhooks.py`, `backend/app/services/auto_cancel.py`, `backend/app/services/notifications.py`, `backend/app/services/refunds.py`
- **Backend Tests:** `backend/tests/test_phase_l_hardening_ux.py`, `backend/tests/test_auth.py`, `backend/tests/test_vendor_catalog_and_inventory.py`, `backend/tests/integration/test_migration_0020_postgres.py`, `backend/tests/integration/test_migration_0012_postgres.py` through `test_migration_0018_postgres.py`
- **Frontend App & Components:** `frontend/src/components/orders/StickyActiveOrderBar.tsx`, `frontend/src/components/layout/AppShell.tsx`, `frontend/src/components/layout/SiteHeader.tsx`, `frontend/src/hooks/useCurrentProfile.ts`, `frontend/src/hooks/useMenuRealtime.ts`, `frontend/src/hooks/useOrderRealtime.ts`, `frontend/src/lib/api.ts`, `frontend/src/lib/money.ts`, `frontend/src/types/index.ts`, `frontend/src/pages/AccountPage.tsx`, `frontend/src/pages/CustomerOrdersPage.tsx`, `frontend/src/pages/LandingPage.tsx`, `frontend/src/pages/PublicRestaurantPage.tsx`, `frontend/src/pages/RestaurantApplicationPage.tsx`, `frontend/src/pages/RestaurantDashboardPage.tsx`, `frontend/src/pages/RestaurantManagementPage.tsx`, `frontend/src/pages/RestaurantOrdersPage.tsx`
- **Frontend Tests:** `frontend/src/hooks/useOrderRealtime.test.tsx`, `frontend/src/pages/CustomerOrderJourneyE2E.test.tsx`, `frontend/src/pages/PhaseIDashboards.test.tsx`, `frontend/src/pages/ProductReadiness.test.tsx`, `frontend/src/pages/RestaurantOrdersPage.test.tsx`, `frontend/src/pages/VendorAndDiscovery.test.tsx`

---

## 3. Verification Status (Historical Phase L Snapshot)

The following is a historical snapshot from the Phase L work, not the current merged repository's complete test status:
- **Backend unit/API suite:** `404 passed` (isolated SQLite, mocked Razorpay/Realtime/WebPush).
- **Alembic heads:** Single head `0020_security_ux_lifecycle` at that historical checkpoint.
- **PostgreSQL integration suite:** Live PostgreSQL tests were skipped at that checkpoint because `BITELANE_TEST_DATABASE_URL` was unset and Docker was not running.
- **Frontend Vitest suite:** `18` test files passed, `111` tests passed, `0` failed, `0` skipped.
- **Frontend lint:** `0` errors (`1` pre-existing warning on `Button.tsx`).
- **Frontend TypeScript + Vite PWA build:** Passed at that historical checkpoint.
- **`git diff --check`:** Clean at that historical checkpoint.

---

## 4. Remaining Production / Swiggy-Parity Roadmap Items

1. **Hosted Render/Vercel Deployment & Live Verification (Pending):** Deploy `bitelane-api` + `bitelane-worker` on Render and the Vite PWA on Vercel with production secrets for Supabase `dzrnmzouodvgwxeqcmzd` (migrations `0017`–`0024` already applied and verified, as previously reported). Configure CORS and Supabase Auth redirect URLs, then run live acceptance verification (non-financial flows first; live Razorpay verification requires separate authorization).
2. **Manual Vendor Payout Operations (Current Policy):** BiteLane uses manual vendor payouts (`0022`–`0024` ledger, batch reservations, and UTR/RRN confirmation) rather than automated Razorpay Route / RazorpayX transfers.
3. **Event-Driven Push Delivery & Escalation:** Replace fixed worker polling latency with PostgreSQL `LISTEN/NOTIFY` or a dedicated job queue, plus automated unaccepted-order escalation alerts before the 10-minute auto-cancel cutoff.
4. **Vendor Capacity Controls, Variants & Customer Discovery:** Add temporary busy-mode pause windows (`paused_until`), prep-time ETAs, item variants/add-ons, dish-level search, post-pickup ratings, and GST/commission CSV exports.

---

## 5. Phase M — Vendor Earnings, Manual Payouts & Hardening (`2026-12-24`)

- **Migrations `0021`–`0024` (Local PostgreSQL 16 & Production `dzrnmzouodvgwxeqcmzd` Verified):**
  - `0021_single_vendor_owner_lock`: Enforces at most one non-rejected owner membership per user via `is_active_owner` + `uq_restaurant_members_active_owner_user` and sync triggers.
  - `0022_vendor_earnings_and_payouts`: Adds `vendor_ledger_entries`, `payout_batches`, `payout_batch_items`, and `payout_audit_logs` with `RESTRICT` FKs, RLS enabled, and public privileges revoked.
  - `0023_payout_immutability_triggers`: Adds PostgreSQL `BEFORE UPDATE OR DELETE` immutability triggers (`SET search_path = ''`, `EXECUTE` revoked from `PUBLIC`/`anon`/`authenticated`) plus ORM `before_update` guard on `PayoutBatch`.
  - `0024_prevent_paid_batch_item_reassignment`: Upgrades `prevent_paid_payout_batch_item_mutation()` and `trg_payout_batch_items_paid_immutable` to `BEFORE INSERT OR UPDATE OR DELETE`, inspecting both `OLD.payout_batch_id` and `NEW.payout_batch_id` and rejecting missing parent batches.
- **Hardening & Real-Browser Fixes:**
  - Enforced full captured Razorpay payment integrity (`provider = 'razorpay'`, non-empty `provider_payment_id` and `provider_order_id`, positive `amount == order.total_amount`, `provider_amount == amount`, `currency == provider_currency == 'INR'`, and single successful payment) in `_has_verified_captured_payment` (`payouts.py`) for both `order.completed` and `ledger.sync`.
  - Enforced server-side reconciliation (`summary.reconciliation_ok` and `reconciliation_discrepancy == 0.00`) inside `create_payout_batch` (`payouts.py`) under row locks before reserving entries or creating payout batches.
  - Added 5-minute future `paid_at` clock-skew tolerance validation in `confirm_payout_batch_payment` (`payouts.py`).
  - Surfaced `payoutsQuery.isError` + **Retry payouts** in `RestaurantEarningsPage.tsx`, stabilized `Idempotency-Key` per logical batch-creation attempt in `AdminPayoutsPage.tsx`, and added `min-w-0` / `break-words` / `break-all` wrapping for narrow viewports.
  - Fixed `frontend/src/lib/money.ts` (`MONEY_PATTERN` and `formatPaise`) so negative refund-adjustment amounts (e.g. `"-95.00"`) format cleanly as `"-₹95.00"` instead of throwing.
- **Local Verification:** Backend non-integration (`418 passed`), local PostgreSQL 16 integration (`147 passed` on `bitelane-test-postgres`), frontend Vitest (`122 passed` across `20` files), `oxlint` (`0` errors), `tsc -b` + `vite build`, and headless Chrome CDP viewport checks (`320px`–`430px`, zero horizontal overflow, mocked local auth/API).
- **Production Database (`dzrnmzouodvgwxeqcmzd`, `2026-12-24`):** Migrations `0017` through `0024` have been applied in order and verified (`public.alembic_version = '0024_prevent_paid_batch_item_reassignment'`, `bitelane_realtime_menu_select` active on `realtime.messages`, `0` duplicate owners, RLS enabled and `0023`/`0024` immutability triggers active). Live Render/Vercel deployment and live Razorpay acceptance testing remain **Pending**.
