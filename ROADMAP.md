# BiteLane Roadmap

This roadmap reflects the verified repository implementation and deployment verification status as of **2026-12-24**. It distinguishes code implemented in the repository and applied production migrations (`dzrnmzouodvgwxeqcmzd`) from pending Render/Vercel deployment and live acceptance gates.

## Implemented Engineering Phases (Phases A–J)

Subject to existing project records and prior phase audits, the following capabilities are implemented in the repository:

| Phase / Area | Scope | Repository Status | Notes / Verification Boundary |
| --- | --- | --- | --- |
| **Phases A–C** (Core Auth, Onboarding & Catalog) | Google OAuth customer authentication (`0012_google_oauth_profiles`), manual unverified Indian mobile & Campus/Outside profile locations, vendor applications (`/partner/apply`, `/restaurants/apply`), admin moderation, menu & availability controls | Implemented | FastAPI authorization and server-side role/membership checks in place; live account linking policy documented in `docs/DEVELOPMENT.md` |
| **Phase D** (Pickup Locations & Checkout Foundation) | Mandatory per-order `campus` / `outside` pickup snapshots (`0008_order_location`), idempotent `POST /orders`, fixed 5% commission calculation | Implemented | Automated tests cover server price calculation, HTTP 409 unavailable rejection, and Campus/Outside snapshots |
| **Phase E** (Pickup Verification Security) | Cryptographically generated 4-digit pickup codes, HMAC/Fernet storage (`0009_pickup_verification_security`), cumulative brute-force lockout, owner/manager reissue, verified completion plus audited OTP-bypass exception for owner/manager/staff | Implemented | OTP bypass requires a reason, is rate-limited, and writes immutable audit history; migration `0016` remains staging-pending |
| **Phase F** (Auto-Cancel & Refund Worker) | Configurable acceptance deadline (`0010_phase_f_auto_cancel_refunds`), `app.worker` timeout cancellation, durable Razorpay full-refund lifecycle & commission reversals | Implemented | Verified against mocked Razorpay transport and SQLite/PostgreSQL concurrency suites when `BITELANE_TEST_DATABASE_URL` is configured | 
| **Phase G** (Realtime & Web Push) | Transactional notification outbox (`0011_phase_g_notifications`), private Supabase Realtime Broadcast RLS, encrypted Web Push subscriptions & DNS-pinned delivery, repeating kitchen alert | Implemented | Realtime policies implemented and production database migrations applied; hosted Realtime and Web Push acceptance verification remains pending Render/Vercel deployment. |
| **Phase H** (Performance, Caching & PWA UX) | Scoped TanStack Query `staleTime` (`no-store` cart revalidation), `NetworkOnly` service worker API exclusions, route code splitting, mobile skeletons, safe optimistic rollbacks | Implemented | Verified in Vitest and `vite build` PWA bundle |
| **Phase I** (Role Workspaces & Admin Audit) | Role-aware Customer, Restaurant, and 7-section Admin workspaces plus persisted `admin_audit_logs` (`0013_admin_audit_logs`) | Implemented | Verified in API and UI test suites |
| **Vendor Types & Safe Seeding** (`0014_vendor_types`) | `shop`, `restaurant`, `street_food` classification, idempotent `seed_vendor_catalog` (categories `is_active=True`, pre-seeded items `is_available=False`), `include_unavailable` menu visibility | Implemented & applied to production (`dzrnmzouodvgwxeqcmzd`) | Applied as part of `0014`–`0024` production schema; Render/Vercel deployment pending |
| **Phase J** (End-to-End Order Journey) | Discovery → menu → cart (`special_instructions`) → order creation → mocked Razorpay verification → kitchen flow → pickup verification → completion | Implemented & tested locally | Covered by isolated SQLite + mocked Razorpay E2E tests and Vitest E2E tests |
| **Customer UI/UX, Performance & Privacy Upgrade** | `ADD` → centered `[ − qty + ]` stepper (`1–20`), `StickyCartBar`, 80×80 `ItemThumbnail` skeleton + 6-category SVG fallbacks, memoized menu rows, customer order privacy tests & RLS bypass audit | Implemented & tested locally | Verified in Vitest (`92` tests across `17` files), `vite build`, and isolated SQLite privacy suite; production RLS confirmed (`dzrnmzouodvgwxeqcmzd`) |
| **Security Hardening (`0015_revoke_security_definer_exec`)** | Revoke unnecessary `PUBLIC`, `anon`, and `authenticated` `EXECUTE` privileges on trigger functions while preserving required trigger execution | Applied on production (`dzrnmzouodvgwxeqcmzd`) | Applied and verified on production (now at `0024_prevent_paid_batch_item_reassignment`) |

| **Phase K** (Pickup Bypass Hardening, Schedules & Full Catalogs, `0016`–`0018`) | Rate-limited audited OTP bypass (`0016`), vendor daily schedules & `menu:<slug>` Broadcast RLS (`0017`), 56 local `.webp` assets + Shop (`56`) / Restaurant & Cafe (`45`) / Street Food (`12`) catalogs + `seed_key` tombstones (`0018`), `GET /ready`, `render.yaml` & `frontend/vercel.json` | Implemented & applied to production (`dzrnmzouodvgwxeqcmzd`) | Applied on `dzrnmzouodvgwxeqcmzd` (`2026-12-24`); Render/Vercel deployment remains pending |

---

## Execution Ledger

| Phase / Workstream | Status | Evidence & Commit SHA | Blocker / Next Step |
| --- | --- | --- | --- |
| **Phase 1: Catalog Completion & Feature Branch Sync** | **Completed (code)** | `feature/phase-k-pickup-bypass-hardening` (`a21cd00` + hosting/concurrency polish); local backend `396 passed`, PG integration `125+ passed`, frontend `108 passed`, lint/build clean | Fast-forward push verified to `origin/feature/phase-k-pickup-bypass-hardening` |
| **Phase 2: Hosted Production Deployment (Render & Vercel)** | **Pending Render & Vercel setup** | `render.yaml`, `frontend/vercel.json`, `/ready`, PG pool tuning; production DB `dzrnmzouodvgwxeqcmzd` migrated through `0024` | Configure Render (`bitelane-api`, `bitelane-worker`) & Vercel secrets/hosts -> verify `/health`, `/ready`, CORS, OAuth redirects, Realtime & Storage |
| **Phase 3: Realtime & Web Push Live Verification** | **Not started (live)** | Mocked suites & local PG RLS policy tests passing | Unblocked once Render/Vercel production deployment (Phase 2) and live `SUPABASE_SERVICE_ROLE_KEY` / VAPID keys are configured |
| **Phase 4: Razorpay Test Mode & Live Acceptance Verification** | **Not started (live)** | Isolated SQLite/PG concurrency + mocked `RazorpayClient` tests passing | Unblocked once Render production has Razorpay keys + signed HTTPS webhook configured (keep Test Mode verification distinct from separately authorized live Razorpay acceptance testing) |
| **Phase 5: Hosted E2E, Security & Mobile Acceptance** | **Not started (live)** | Local Phase J E2E & mobile responsiveness tests passing | Unblocked after Phases 2–4 pass on hosted production |
| **Phase 6: Production Release Candidate** | **Not started** | Pre-release checklist documented in `docs/DEVELOPMENT.md` | Requires Phases 1–5 gates + explicit user authorization to merge PR into `main` and deploy |

---

## Phase K — Pickup Bypass Hardening & Catalog Readiness

- Dedicated per-actor/restaurant/client-IP rate limit on the OTP-bypass exception (default 5 attempts per 60 seconds per worker).
- PostgreSQL audit immutability now covers UPDATE, DELETE, and TRUNCATE; trigger function uses an empty `search_path`.
- API, PostgreSQL migration, and documentation tests cover the security contract (`0016`–`0024` applied on production `dzrnmzouodvgwxeqcmzd`; Render/Vercel deployment pending).
- Next gate: merge PR #1 when authorized, deploy Render (`bitelane-api`, `bitelane-worker`) and Vercel, then execute live hosted acceptance checks.

## Current Verification & Rollout Gates

### Passed (Local Development, Historical Preflight & Automated Suites)
- **Local API & Menu Validation (`2026-12-17`, Historical)**:
  - `GET /health` (`development`), `GET /public/restaurants`, `vendor_type` filters (`shop`, `restaurant`, `street_food`), and default vs. `?include_unavailable=true` menu endpoints all **Passed**.
  - Frontend visual verification confirmed available products show **Add to cart** (`Add to Cart`) and unavailable products show **Out of Stock**.
- **Checkout Inventory Rejection & Order Journey Automated Test**:
  - `pytest tests/test_phase_j_e2e_journey.py -k "full_end_to_end_customer_order_journey" -v` **Passed** (`2 passed, 1 deselected`), covering unavailable-item **HTTP 409** rejection plus **Campus** and **Outside Campus** end-to-end flows (isolated SQLite, mocked Razorpay).
- **Historical Production Preflight & Local `.env` Worker Dry Tick (`dzrnmzouodvgwxeqcmzd`, `2026-12-17`)**:
  - **Database revision**: `0014_vendor_types` confirmed at that time (subsequently migrated through `0024_prevent_paid_batch_item_reassignment` on `2026-12-24`); `realtime.messages` (`relrowsecurity = true`, `owner = supabase_realtime_admin`) contained `bitelane_realtime_customer_select` and `bitelane_realtime_restaurant_select` (`SELECT`, `authenticated`).
  - **Supabase Auth public config**: `GET /auth/v1/.well-known/jwks.json` returned `200` (`ES256`), and `GET /auth/v1/settings` confirmed `external.google = true`, `external.phone = false`.
  - **Historical local `.env` worker & push check**: Generated dedicated distinct `PICKUP_CODE_SECRET`, `PUSH_SUBSCRIPTION_ENCRYPTION_KEY`, and matching ECDSA P-256 `VAPID_PUBLIC_KEY` / `VAPID_PRIVATE_KEY` into local `backend/.env`; `python -m app.worker --once` completed a clean non-mutating tick against the target PostgreSQL database (`orders = 0`) with zero VAPID/encryption warnings.

### Pending (Render, Vercel & Live Production Launch)
- **Production Database (`dzrnmzouodvgwxeqcmzd`)**: Migrations `0017` through `0024` (`0024_prevent_paid_batch_item_reassignment`) are applied and verified (`2026-12-24`), including `bitelane_realtime_menu_select` and `0021` single active-owner enforcement (`0` duplicates).
- **Render & Vercel Deployment**: **Pending** — merge PR #1 into `main` after review, deploy `render.yaml` (`bitelane-api` + `bitelane-worker`) and Vercel (`frontend/vercel.json`) with production secrets for `dzrnmzouodvgwxeqcmzd`, configure CORS and Supabase Auth redirect URLs, then run live acceptance tests.
- **Live Razorpay Verification**: **Pending** — live payment/webhook acceptance testing remains pending until Render/Vercel production deployment is live and separately authorized.

### Phase M — Vendor Earnings & Manual Payouts (`0022`–`0024`)
- **Implemented & Production-Migrated (`2026-12-24`)**: Append-only `vendor_ledger_entries`, manual `payout_batches` / `payout_batch_items` reservations, immutable `payout_audit_logs`, PostgreSQL immutability triggers (`0023`, `0024`), verified Razorpay payment & server-side reconciliation guards (`payouts.py`), 5-minute `paid_at` future tolerance, negative refund-adjustment formatting (`money.ts`), stable admin `Idempotency-Key` retries, and `320px`–`430px` headless Chrome viewport checks (mocked local auth/API). Manual payouts only (no Razorpay Route / automatic transfers).
- **Remaining Launch Gate**: **Pending** — Render backend deployment, Vercel frontend deployment, and live acceptance verification.
