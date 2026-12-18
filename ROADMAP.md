# BiteLane Roadmap

This roadmap reflects the verified repository implementation and deployment verification status as of **2026-12-17**. It distinguishes code implemented in the repository from staging and production verification gates.

## Implemented Engineering Phases (Phases A–J)

Subject to existing project records and prior phase audits, the following capabilities are implemented in the repository:

| Phase / Area | Scope | Repository Status | Notes / Verification Boundary |
| --- | --- | --- | --- |
| **Phases A–C** (Core Auth, Onboarding & Catalog) | Google OAuth customer authentication (`0012_google_oauth_profiles`), manual unverified Indian mobile & Campus/Outside profile locations, vendor applications (`/partner/apply`, `/restaurants/apply`), admin moderation, menu & availability controls | Implemented | FastAPI authorization and server-side role/membership checks in place; live account linking policy documented in `docs/DEVELOPMENT.md` |
| **Phase D** (Pickup Locations & Checkout Foundation) | Mandatory per-order `campus` / `outside` pickup snapshots (`0008_order_location`), idempotent `POST /orders`, fixed 5% commission calculation | Implemented | Automated tests cover server price calculation, HTTP 409 unavailable rejection, and Campus/Outside snapshots |
| **Phase E** (Pickup Verification Security) | Cryptographically generated 4-digit pickup codes, HMAC/Fernet storage (`0009_pickup_verification_security`), cumulative brute-force lockout, owner/manager reissue, verified completion plus audited OTP-bypass exception for owner/manager/staff | Implemented | OTP bypass requires a reason, is rate-limited, and writes immutable audit history; migration `0016` remains staging-pending |
| **Phase F** (Auto-Cancel & Refund Worker) | Configurable acceptance deadline (`0010_phase_f_auto_cancel_refunds`), `app.worker` timeout cancellation, durable Razorpay full-refund lifecycle & commission reversals | Implemented | Verified against mocked Razorpay transport and SQLite/PostgreSQL concurrency suites when `BITELANE_TEST_DATABASE_URL` is configured |
| **Phase G** (Realtime & Web Push) | Transactional notification outbox (`0011_phase_g_notifications`), private Supabase Realtime Broadcast RLS, encrypted Web Push subscriptions & DNS-pinned delivery, repeating kitchen alert | Implemented | Requires pre-applied `realtime.messages` policies (`0011`) and live VAPID/Realtime configuration in staging |
| **Phase H** (Performance, Caching & PWA UX) | Scoped TanStack Query `staleTime` (`no-store` cart revalidation), `NetworkOnly` service worker API exclusions, route code splitting, mobile skeletons, safe optimistic rollbacks | Implemented | Verified in Vitest and `vite build` PWA bundle |
| **Phase I** (Role Workspaces & Admin Audit) | Role-aware Customer, Restaurant, and 7-section Admin workspaces plus persisted `admin_audit_logs` (`0013_admin_audit_logs`) | Implemented | Verified in API and UI test suites |
| **Vendor Types & Safe Seeding** (`0014_vendor_types`) | `shop`, `restaurant`, `street_food` classification, idempotent `seed_vendor_catalog` (categories `is_active=True`, pre-seeded items `is_available=False`), `include_unavailable` menu visibility | Implemented & staged | Migration `0014_vendor_types` is verified on staging; production rollout **Pending** |
| **Phase J** (End-to-End Order Journey) | Discovery → menu → cart (`special_instructions`) → order creation → mocked Razorpay verification → kitchen flow → pickup verification → completion | Implemented & tested locally | Covered by isolated SQLite + mocked Razorpay E2E tests and Vitest E2E tests |
| **Customer UI/UX, Performance & Privacy Upgrade** | `ADD` → centered `[ − qty + ]` stepper (`1–20`), `StickyCartBar`, 80×80 `ItemThumbnail` skeleton + 6-category SVG fallbacks, memoized menu rows, customer order privacy tests & RLS bypass audit | Implemented & tested locally | Verified in Vitest (`92` tests across `17` files), `vite build`, and isolated SQLite privacy suite; staging RLS confirmed (`relrowsecurity = true`, `0` client policies) |
| **Security Hardening (`0015_revoke_security_definer_exec`)** | Revoke `PUBLIC`, `anon`, and `authenticated` `EXECUTE` privileges on `handle_new_user()`, `handle_auth_user_email_updated()`, and `rls_auto_enable()` while preserving `postgres` / `supabase_auth_admin` trigger execution | Prepared locally | Migration `0015_revoke_security_definer_exec` added and tested locally; staging & production apply **Pending approval** |

---

## Phase K — Pickup Bypass Hardening & Staging Readiness

- Dedicated per-actor/restaurant/client-IP rate limit on the OTP-bypass exception (default 5 attempts per 60 seconds per worker).
- PostgreSQL audit immutability now covers UPDATE, DELETE, and TRUNCATE; trigger function uses an empty `search_path`.
- API, PostgreSQL migration, and documentation tests cover the security contract. These changes are branch-only until tests pass and the migration is separately approved for staging.
- Next gate after local verification: review the complete diff, verify worker credentials/process on hosted staging, then request explicit approval for the staging migration and integration pilot.

## Current Verification & Rollout Gates

### Passed (Local Development, Read-Only Staging Preflight & Automated Suites)
- **Local API & Menu Validation (`2026-12-17`)**:
  - `GET /health` (`development`), `GET /public/restaurants`, `vendor_type` filters (`shop`, `restaurant`, `street_food`), and default vs. `?include_unavailable=true` menu endpoints all **Passed**.
  - Frontend visual verification confirmed available products show **Add to cart** (`Add to Cart`) and unavailable products show **Out of Stock**.
- **Checkout Inventory Rejection & Order Journey Automated Test**:
  - `pytest tests/test_phase_j_e2e_journey.py -k "full_end_to_end_customer_order_journey" -v` **Passed** (`2 passed, 1 deselected`), covering unavailable-item **HTTP 409** rejection plus **Campus** and **Outside Campus** end-to-end flows (isolated SQLite, mocked Razorpay).
- **Staging Read-Only Preflight (`dzrnmzouodvgwxeqcmzd`, `2026-12-17`)**:
  - **Database revision**: `0014_vendor_types` confirmed; `realtime.messages` (`relrowsecurity = true`, `owner = supabase_realtime_admin`) contains only `bitelane_realtime_customer_select` and `bitelane_realtime_restaurant_select` (`SELECT`, `authenticated`).
  - **Supabase Auth public config**: `GET /auth/v1/.well-known/jwks.json` returned `200` (`ES256`), and `GET /auth/v1/settings` confirmed `external.google = true`, `external.phone = false`.
  - **Worker & Push config check**: Generated dedicated distinct `PICKUP_CODE_SECRET`, `PUSH_SUBSCRIPTION_ENCRYPTION_KEY`, and matching ECDSA P-256 `VAPID_PUBLIC_KEY` / `VAPID_PRIVATE_KEY` into local `backend/.env`; `python -m app.worker --once` completed a clean non-mutating tick against staging PostgreSQL (`orders = 0`) with zero VAPID/encryption warnings.

### Pending (Staging & Production Readiness)
- **Migration `0015_revoke_security_definer_exec` & Security Settings**: **Pending approval** — apply `0015_revoke_security_definer_exec` to staging after SQL/rollback review to resolve Supabase lints `0028` / `0029`, and enable Supabase Auth Leaked Password Protection in dashboard.
- **Migration `0014_vendor_types` Rollout**: **Verified on staging / Pending on production** — staging PostgreSQL is verified at `0014_vendor_types`; production rollout remains pending controlled Alembic upgrade through repository `head` (`0015_revoke_security_definer_exec`).
- **Staging Integration Verification**: **Pending** — configure external `SUPABASE_SERVICE_ROLE_KEY`, Razorpay Test Mode (`RAZORPAY_KEY_ID`, `RAZORPAY_KEY_SECRET`, `RAZORPAY_WEBHOOK_SECRET`), and mirror Web Push secrets onto the hosted staging backend + separate persistent `app.worker` service; verify Supabase Realtime `Allow public access` is disabled and Google Cloud/Supabase Redirect URLs include staging HTTPS origins; execute live 11-step user-confirmed OAuth, Razorpay Test Mode, signed webhook, 2-account Realtime, and real browser Web Push verification.
- **Live Razorpay & Production Deployment**: **Pending** — Vercel frontend, managed Python backend + `app.worker`, production environment secrets, live payment verification, Razorpay Route eligibility/settlement configuration, and post-deploy smoke checks.
