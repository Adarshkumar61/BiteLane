# BiteLane Roadmap

This roadmap reflects the verified repository implementation and deployment verification status as of **2026-12-17**. It distinguishes code implemented in the repository from staging and production verification gates.

## Implemented Engineering Phases (Phases A–J)

Subject to existing project records and prior phase audits, the following capabilities are implemented in the repository:

| Phase / Area | Scope | Repository Status | Notes / Verification Boundary |
| --- | --- | --- | --- |
| **Phases A–C** (Core Auth, Onboarding & Catalog) | Google OAuth customer authentication (`0012_google_oauth_profiles`), manual unverified Indian mobile & Campus/Outside profile locations, vendor applications (`/partner/apply`, `/restaurants/apply`), admin moderation, menu & availability controls | Implemented | FastAPI authorization and server-side role/membership checks in place; live account linking policy documented in `docs/DEVELOPMENT.md` |
| **Phase D** (Pickup Locations & Checkout Foundation) | Mandatory per-order `campus` / `outside` pickup snapshots (`0008_order_location`), idempotent `POST /orders`, fixed 5% commission calculation | Implemented | Automated tests cover server price calculation, HTTP 409 unavailable rejection, and Campus/Outside snapshots |
| **Phase E** (Pickup Verification Security) | Cryptographically generated 4-digit pickup codes, HMAC/Fernet storage (`0009_pickup_verification_security`), cumulative brute-force lockout, owner/manager reissue, pickup-only completion | Implemented | Verified via API tests; zero Force Complete / manual completion override |
| **Phase F** (Auto-Cancel & Refund Worker) | Configurable acceptance deadline (`0010_phase_f_auto_cancel_refunds`), `app.worker` timeout cancellation, durable Razorpay full-refund lifecycle & commission reversals | Implemented | Verified against mocked Razorpay transport and SQLite/PostgreSQL concurrency suites when `BITELANE_TEST_DATABASE_URL` is configured |
| **Phase G** (Realtime & Web Push) | Transactional notification outbox (`0011_phase_g_notifications`), private Supabase Realtime Broadcast RLS, encrypted Web Push subscriptions & DNS-pinned delivery, repeating kitchen alert | Implemented | Requires pre-applied `realtime.messages` policies (`0011`) and live VAPID/Realtime configuration in staging |
| **Phase H** (Performance, Caching & PWA UX) | Scoped TanStack Query `staleTime` (`no-store` cart revalidation), `NetworkOnly` service worker API exclusions, route code splitting, mobile skeletons, safe optimistic rollbacks | Implemented | Verified in Vitest and `vite build` PWA bundle |
| **Phase I** (Role Workspaces & Admin Audit) | Role-aware Customer, Restaurant, and 7-section Admin workspaces plus persisted `admin_audit_logs` (`0013_admin_audit_logs`) | Implemented | Verified in API and UI test suites |
| **Vendor Types & Safe Seeding** (`0014_vendor_types`) | `shop`, `restaurant`, `street_food` classification, idempotent `seed_vendor_catalog` (categories `is_active=True`, pre-seeded items `is_available=False`), `include_unavailable` menu visibility | Implemented & staged | Migration `0014_vendor_types` is verified on staging; production rollout **Pending** |
| **Phase J** (End-to-End Order Journey) | Discovery → menu → cart (`special_instructions`) → order creation → mocked Razorpay verification → kitchen flow → pickup verification → completion | Implemented & tested locally | Covered by isolated SQLite + mocked Razorpay E2E tests and Vitest E2E tests |
| **Customer UI/UX, Performance & Privacy Upgrade** | `ADD` → centered `[ − qty + ]` stepper (`1–20`), `StickyCartBar`, 80×80 `ItemThumbnail` skeleton + 6-category SVG fallbacks, memoized menu rows, customer order privacy tests & RLS bypass audit | Implemented & tested locally | Verified in Vitest (`88` tests across `17` files), `vite build`, and isolated SQLite privacy suite; staging RLS confirmed (`relrowsecurity = true`, `0` client policies) |

---

## Current Verification & Rollout Gates

### Passed (Local Development & Automated Suites)
- **Local API & Menu Validation (`2026-12-17`)**:
  - `GET /health` (`development`), `GET /public/restaurants`, `vendor_type` filters (`shop`, `restaurant`, `street_food`), and default vs. `?include_unavailable=true` menu endpoints all **Passed**.
  - Frontend visual verification confirmed available products show **Add to cart** (`Add to Cart`) and unavailable products show **Out of Stock**.
- **Checkout Inventory Rejection & Order Journey Automated Test**:
  - `pytest tests/test_phase_j_e2e_journey.py -k "full_end_to_end_customer_order_journey" -v` **Passed** (`2 passed, 1 deselected`), covering unavailable-item **HTTP 409** rejection plus **Campus** and **Outside Campus** end-to-end flows (isolated SQLite, mocked Razorpay).

### Pending (Staging & Production Readiness)
- **Migration `0014_vendor_types` Rollout**: **Verified on staging / Pending on production** — staging PostgreSQL is verified at `0014_vendor_types`; production rollout remains pending controlled Alembic upgrade (after verifying `alembic current` and pre-applied `0011` Realtime policies where applicable) before deploying application code that queries `restaurants.vendor_type`.
- **Staging Validation**: **Pending** — run staging end-to-end verification for live Razorpay Test Mode payments, signed webhooks, Supabase Realtime private Broadcast, and external Web Push notifications.
- **Live Razorpay & Real Payment Verification**: **Pending** — validate Razorpay Test Mode Checkout UI, live API verification, and signed webhooks in staging, followed by live payment verification and Razorpay Route eligibility/settlement configuration before production launch.
- **Production Deployment**: **Pending** — Vercel frontend, managed Python backend + `app.worker`, production environment secrets, and post-deploy smoke checks.
