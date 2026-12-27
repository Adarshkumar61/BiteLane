# BiteLane Development

## Prerequisites

Verified on the Phase 1 engineering machine:

- Python 3.10.x (`python`)
- Node.js 24.x with npm
- pip

pnpm and yarn are not required. Use npm for the frontend.

PostgreSQL, Supabase, and Razorpay credentials are **not** required to run the landing page or the API health check.

## Repository

```
BiteLane/
  frontend/
  backend/
  docs/
  .env.example
```

Copy placeholders from `.env.example`. Put frontend variables in `frontend/.env` and backend variables in `backend/.env`. Never commit `.env` files.

## Frontend

```powershell
cd frontend
copy .env.example .env
npm install  
npm run dev
```

- Dev server: `http://localhost:5173`
- Production build: `npm run build`
- Preview build: `npm run preview`

`VITE_API_BASE_URL` defaults in `.env.example` to `http://localhost:8000`. Set `VITE_SUPABASE_URL` and `VITE_SUPABASE_PUBLISHABLE_KEY` (or the legacy public `VITE_SUPABASE_ANON_KEY`) for signup/login. Only a public publishable/anon key belongs in frontend variables; never use the service-role key.

### Google OAuth authentication setup

Customer signup and login use **Google OAuth only** via Supabase Auth PKCE (`Continue with Google` -> `/auth/callback` -> `/complete-profile` for first-time customers -> `PUT /auth/me/profile`). No SMS OTP, email OTP, or password flow is used for new customer accounts, eliminating SMS provider costs at launch.

Required **Google Cloud Console** setup before enabling live sign-in:
1. Create or select your Google Cloud project and configure the **OAuth consent screen** (External, App name: BiteLane, User support email, Authorized domains: your production domain and `<project-ref>.supabase.co`, Scopes: `openid`, `email`, `profile`).
2. Under **APIs & Services -> Credentials -> Create Credentials -> OAuth client ID (Web application)**:
   - Add **Authorized JavaScript origins**: `http://localhost:5173` (local dev) and your production HTTPS frontend origin (e.g. `https://bitelane.example`).
   - Add **Authorized redirect URIs**: `https://<project-ref>.supabase.co/auth/v1/callback`.
3. Store the generated Google Client ID and Client Secret in Supabase Dashboard only (never in frontend files or git).

Required **Supabase Dashboard** setup before enabling live sign-in:
1. Under **Authentication -> Providers -> Google**: enable Google and configure the Google Client ID and Client Secret (do **not** enable Skip Nonce unless using native mobile tokens).
2. Under **Authentication -> Providers -> Phone / Email**: keep Phone SMS OTP disabled so no SMS charges occur.
3. Under **Authentication -> URL Configuration**:
   - Set **Site URL** to your production origin (or `http://localhost:5173` for local development).
   - Add **Redirect URLs**: `http://localhost:5173/auth/callback` and your production `https://<domain>/auth/callback`.

**Existing account transition & recovery policy:**
- Application code never silently merges two `auth.users` rows or transfers orders, refunds, restaurant memberships, or admin roles based only on matching email or phone strings.
- **Existing Google users**: Sign in directly with **Continue with Google** using the same Supabase `auth.users.id`.
- **Existing verified-email / password users**: If the account's existing email matches a verified email (`email_confirmed_at` set in Supabase) and Supabase's project identity linking handles verified Google emails, Google OAuth preserves the same `auth.users.id` UUID. Otherwise (for unverified email accounts or **phone-OTP accounts without a matching verified email**), do not create a conflicting profile — operators must verify user ownership out-of-band and attach the Google identity to the existing `auth.users.id` (via Supabase Auth Admin identity linking) before the user switches to Google sign-in, preserving all historical orders and restaurant/admin permissions.
- All user-entered mobile numbers submitted via `/complete-profile` or `/app` (`PUT` / `PATCH /auth/me/profile`) are validated as Indian mobile numbers and stored unverified (`phone_verified=false`) without SMS OTP; historical `verified_phone`/`phone_verified_at` columns from `0007_verified_phone_auth` remain preserved in place.

Migration `0012_google_oauth_profiles` extends `profiles` with nullable `default_location_type`, `default_location`, `profile_completed_at`, and `disabled_at` columns and updates `handle_new_user()` to read Google's `name` / `full_name` claim fallback safely. Subsequent repository migrations add `0013_admin_audit_logs` (`admin_audit_logs`), `0014_vendor_types` (`restaurants.vendor_type`), `0015_revoke_security_definer_exec`, `0016_pickup_completion_bypass` (`pickup_bypass_audit_logs` plus `order.completed` outbox support), `0017_restaurant_schedule_realtime` (restaurant opening/closing schedule columns plus `bitelane_realtime_menu_select`), `0018_catalog_seed_tracking` (`seed_key` tracking + `menu_seed_tombstones`), `0019_public_api_rls_hardening` (public API RLS hardening), `0020_security_ux_lifecycle` (security/UX lifecycle constraints), `0021_single_vendor_owner_lock` (single non-rejected vendor owner constraint), `0022_vendor_earnings_and_payouts` (vendor earnings ledger and manual payout batches), `0023_payout_immutability_triggers` (payout immutability triggers), and `0024_prevent_paid_batch_item_reassignment` (paid batch item reassignment guard). Production Supabase `dzrnmzouodvgwxeqcmzd` is reportedly at `0024_prevent_paid_batch_item_reassignment`. **Apply `alembic upgrade head` through the latest target revision before deploying backend application code referencing new columns**, since SQLAlchemy queries project every column on mapped models. Review and apply pending revisions only through your separately approved Alembic rollout; do not apply migrations automatically from local development tasks.

## Backend

```powershell
cd backend
copy .env.example .env
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
uvicorn app.main:app --reload --host 127.0.0.1 --port 8000
```

- Liveness check: `GET http://127.0.0.1:8000/health`
- Readiness check (verifies DB connectivity): `GET http://127.0.0.1:8000/ready`
- OpenAPI (non-production): `http://127.0.0.1:8000/docs`

Tests:

```powershell
cd backend
.\.venv\Scripts\Activate.ps1
pytest
```

Frontend checks:

```powershell
cd frontend
npm test
npm run lint
npm run build
```

## Database

`DATABASE_URL` uses SQLAlchemy 2 with psycopg 3:

```
postgresql+psycopg://USER:PASSWORD@HOST:5432/postgres
```

Set `DATABASE_URL` for profile-backed auth, restaurant, order, and payment endpoints. The API can still start and serve `/health` without it (while `/ready` returns HTTP `503`). The repository migration head is `0024_prevent_paid_batch_item_reassignment`; production Supabase (`dzrnmzouodvgwxeqcmzd`) has reportedly been upgraded and verified at `0024_prevent_paid_batch_item_reassignment` (`0017`–`0024` applied). Always inspect `alembic current` against target databases, do not assume unverified environments have applied pending migrations, and do not run migrations against Supabase during local documentation or validation tasks.

### Pickup verification configuration (Phase E)

- `PICKUP_CODE_SECRET` (backend only): secret key used for domain-separated HMAC-SHA256 hashing and Fernet AEAD encryption of customer four-digit pickup codes. Required in `APP_ENV=production` (fails closed if missing); non-production falls back to a process-local derived development key when unset.
- `PICKUP_CODE_EXPIRY_HOURS` (default `24`) and `PICKUP_CODE_MAX_ATTEMPTS` (default `5`) control code expiry and cumulative brute-force disablement on `POST /restaurants/{restaurant_id}/orders/{order_id}/verify-pickup`.
- `PICKUP_CODE_REISSUE_RATE_LIMIT_MAX` (default `3`) and `PICKUP_CODE_REISSUE_RATE_LIMIT_WINDOW_SECONDS` (default `3600`) rate-limit owner/manager reissuances per order on `POST /restaurants/{restaurant_id}/orders/{order_id}/reissue-pickup-code`.
- `PICKUP_BYPASS_RATE_LIMIT_MAX` (default `5`) and `PICKUP_BYPASS_RATE_LIMIT_WINDOW_SECONDS` (default `60`) rate-limit the OTP-bypass exception per actor, restaurant, and client IP. The in-memory limiter is per worker process; production multi-worker deployments must also enforce shared edge/Redis rate limits.
- `PICKUP_VERIFY_RATE_LIMIT_MAX` (default `20` per 60s) and `PICKUP_CODE_READ_RATE_LIMIT_MAX` (default `30` per 60s) apply per-worker in-memory sliding-window throttling alongside PostgreSQL-backed per-order attempt lockouts and reissuance limits; `MAX_REQUEST_BODY_BYTES` defaults to `1048576` (1 MiB). Note that multi-worker production deployments should also enforce shared edge/Redis rate limits across workers.

## Restaurant applications

Phase 3A provides these FastAPI endpoints:

- `POST /restaurant-applications` — authenticated customer creates a pending application and becomes its owner.
- `GET /restaurant-applications/mine` — authenticated user sees only applications where they have owner membership.
- `GET /admin/restaurant-applications?status=pending` — admin-only review list.
- `POST /admin/restaurant-applications/{restaurant_id}/approve`
- `POST /admin/restaurant-applications/{restaurant_id}/reject`

The browser sends the current Supabase access token as a Bearer token. Configure `VITE_API_BASE_URL` to the FastAPI origin (local default: `http://localhost:8000`). Authorization is enforced by FastAPI using profiles and restaurant memberships; frontend route guards are not a security boundary. The application endpoint assigns pending status and owner membership on the server and commits them atomically. No endpoint allows clients to select an owner, role, or status.

## Restaurant operations and menu management

Phase 3B adds these authenticated FastAPI endpoints:

- `GET /restaurants/mine` — list only the current user's restaurant memberships and roles, including non-approved applications.
- `GET /restaurants/{restaurant_id}` and `PATCH /restaurants/{restaurant_id}` — read/update an approved restaurant profile.
- `GET|POST /restaurants/{restaurant_id}/menu/categories`
- `PATCH|DELETE /restaurants/{restaurant_id}/menu/categories/{category_id}`
- `GET|POST /restaurants/{restaurant_id}/menu/items`
- `PATCH|DELETE /restaurants/{restaurant_id}/menu/items/{item_id}`
- `PATCH /restaurants/{restaurant_id}/menu/items/{item_id}/availability`

Set `VITE_API_BASE_URL` to the local FastAPI origin when running the frontend. The existing API helper obtains the current Supabase access token from the SDK and sends it as a Bearer token; do not copy tokens into local storage or add service-role credentials to frontend configuration.

Every operational request validates the authenticated profile's membership for the requested restaurant and requires approved status. Owner permissions include all allowed profile fields and full category/item management. Managers may edit description, address, and phone and fully manage categories/items, but may not change restaurant name or slug. Staff may view the profile and management menu and change item availability only. Customers and admins have no implicit access without explicit membership. Phase 3A application status remains accessible for owners of pending, rejected, or suspended restaurants.

Category and item operations are scoped by restaurant ID and resource ID. Category IDs must belong to that restaurant. Deleting a category with menu items returns HTTP 409; use category deactivation or first reassign/uncategorize its items. Menu-item deletion preserves historical order snapshots. The existing schema supports these features, so Phase 3B creates no migration.

### Restaurant order operations & pickup verification (Phase 3D-3A + Phase E)

Approved restaurant members (owner, manager, and staff) use these authenticated FastAPI endpoints and `/restaurants/{restaurantId}/orders`:

- `GET /restaurants/{restaurant_id}/orders` — list only orders whose order payment status is `success` and which have a matching successful captured Razorpay payment attempt (includes `order_location_type`, `customer_location`, and `pickup_expires_at`/`pickup_redeemed_at`/`pickup_locked_until`; excludes customer phone numbers and pickup codes).
- `GET /restaurants/{restaurant_id}/orders/{order_id}` — retrieve one eligible order belonging to that restaurant.
- `POST /restaurants/{restaurant_id}/orders/{order_id}/accept` — `pending_acceptance` → `accepted`.
- `POST /restaurants/{restaurant_id}/orders/{order_id}/preparing` — `accepted` → `preparing`.
- `POST /restaurants/{restaurant_id}/orders/{order_id}/ready` — `accepted` or `preparing` → `ready_for_pickup`, atomically issuing the four-digit `PickupVerification` row (`code_hash` + `code_ciphertext`).
- `POST /restaurants/{restaurant_id}/orders/{order_id}/verify-pickup` — verify the customer's four-digit code (`{"pickup_code": "1234"}`) and atomically transition `ready_for_pickup` → `completed` with `verified_by`, `OrderStatusHistory`, and `PickupVerificationEvent`. There is **no manual or Force Complete endpoint or button**.
- `POST /restaurants/{restaurant_id}/orders/{order_id}/complete-without-otp` — approved `owner`/`manager`/`staff` exception path. Requires a non-empty `reason` (1–500 characters), is rate-limited per actor/restaurant/client IP (default 5 attempts per 60 seconds per worker), and atomically writes `OrderStatusHistory`, an immutable `PickupBypassAuditLog`, and the customer `order.completed` notification. It does not create or mark a pickup verification as redeemed.
- `POST /restaurants/{restaurant_id}/orders/{order_id}/reissue-pickup-code` — `owner`/`manager` only (`staff` rejected with 403) while unredeemed and `ready_for_pickup`; immediately invalidates the old code, resets attempts for the replacement code only, rate-limits per order, and records an immutable `PickupVerificationEvent` (`reissued`) without modifying `order_status` or `payment_status`.
- `POST /restaurants/{restaurant_id}/orders/{order_id}/reject` — reject a `pending_acceptance` order using the existing full-refund lifecycle; the request accepts a customer-visible `reason` of 1–500 characters.

Each operation checks approved restaurant membership and scopes the order by both restaurant and order ID. State changes lock the order (and `pickup_verifications` row for `verify-pickup` and `reissue-pickup-code`) with `FOR UPDATE` in `orders -> pickup_verifications` order and commit atomically. Repeating an action or using an invalid transition returns HTTP 409; invalid pickup codes cumulatively increment `failed_attempts` and permanently disable that code at `PICKUP_CODE_MAX_ATTEMPTS` (HTTP 429) until an owner or manager reissues a replacement; expired codes return HTTP 409. Payment eligibility is verified server-side; restaurant operations do not change payment or commission-ledger state directly.

Customers track their own orders at `/orders` and `/orders/:orderId` and retrieve their active four-digit code via `GET /orders/{order_id}/pickup-code` (or from `GET /orders/mine` / `GET /orders/{order_id}`) while the order is `ready_for_pickup` and unexpired.

## Public restaurant discovery and menus

The customer browsing endpoints do not require a Supabase session or an `Authorization` header:

- `GET /public/restaurants` — approved vendor cards only (`shop`, `restaurant`, and `street_food`), with optional `?vendor_type=` filtering (`shop` | `restaurant` | `street_food`) and bounded `limit`/`offset` pagination.
- `GET /public/restaurants/{slug}` — approved vendor details (`vendor_type`, metadata) and its public menu. By default (`include_unavailable=false`), detail responses return active categories and **exclude** unavailable (`is_available=false`) items. Passing `?include_unavailable=true` returns unavailable items alongside `is_available=false` so `/r/{slug}` can display `Out of Stock` badges and disabled `Add to cart` controls. Items in inactive categories are always omitted, and uncategorized items are returned separately.

Public responses intentionally omit phone numbers, IDs for restaurants/categories, membership data, moderation details, and internal timestamps. Menu prices remain decimal strings in the JSON representation.

The frontend homepage (`/`) loads the public vendor list with category tabs (`All kitchens`, `Campus Shops`, `Restaurants`, `Street Food`); `/r/{slug}` loads the read-only menu page with `?include_unavailable=true`. These routes use anonymous public API functions, while `/cart` fetches `GET /public/restaurants/{slug}` with `cache: 'no-store'` (default `include_unavailable=false`) so unavailable items are flagged before checkout. Protected vendor-management endpoints (`/partner/apply`, `/restaurants/apply`, `/restaurants/*`) continue to use the authenticated API helper and remain membership-, status-, and role-checked by FastAPI. Newly approved vendors run `seed_vendor_catalog` idempotently (with seeded categories `is_active=True` and pre-seeded items starting with `is_available=False` until activated by an authorized member). No customer discovery or menu call is made directly to Supabase.

## Customer cart and order foundation

The public menu page allows adding items to a persisted, single-restaurant cart (`bitelane-customer-cart`). Cart storage contains only the restaurant slug, menu-item IDs, and quantities; displayed prices are loaded from the public menu and are not authoritative. Replacing a different restaurant's cart requires confirmation. Frontend cart quantity is limited to 1–20 per item (`MAX_ITEM_QUANTITY = 20`), while the backend `POST /orders` API retains its `1–99` validation limit. Removed/unavailable menu items can be removed from the cart, and the cart can be cleared.

`/cart` is available to guests and signed-in customers. Guests receive a sign-in action before order creation. Signed-in customers must select a pickup location type (`campus` or `outside`) and enter a mandatory `customer_location` pickup point before creating an order; both options remain restaurant pickup only (no delivery). Cart items and pickup location always remain editable; modifying the cart or pickup details after an order request or prior unpaid order started detaches the prior order/payment binding (`previousOrder`) so subsequent checkout creates a separate order with a fresh idempotency key without altering the earlier order's server-side snapshot.

Backend order endpoints:

- `POST /orders` — customer-only; accepts `restaurant_slug`, unique menu-item IDs with quantities, required `order_location_type` (`campus` | `outside`), required trimmed `customer_location` (1–500 characters), optional `special_instructions`, and a required `Idempotency-Key` header. FastAPI derives the customer, restaurant ID, prices, totals, statuses, and order number, and includes both location fields in the idempotency payload hash.
- `GET /orders/mine` — returns only the authenticated customer's orders (including `order_location_type` and `customer_location`, which may be `null` for historical pre-`0008` orders).
- `GET /orders/{order_id}` — returns one of the authenticated customer's orders; another customer's order is hidden as 404.

Example creation request:

```http
POST /orders
Authorization: Bearer <SUPABASE_ACCESS_TOKEN>
Idempotency-Key: 7a10a07a-29b6-49af-977c-1d2d17e12e37
Content-Type: application/json

{
  "restaurant_slug": "campus-cafe",
  "items": [
    { "menu_item_id": "00000000-0000-4000-8000-000000000001", "quantity": 2 }
  ],
  "order_location_type": "campus",
  "customer_location": "Hostel 4 Gate",
  "special_instructions": "No onions"
}
```

The server rejects unknown fields such as `customer_id`, `restaurant_id`, `unit_price`, `subtotal`, or status values. A successful response uses HTTP 201; a matching retry uses HTTP 200 and returns the same order ID. Example response:

```json
{
  "id": "00000000-0000-4000-8000-000000000010",
  "order_number": "BL-0123456789ABCDEF0123456789ABCDEF",
  "restaurant": { "name": "Campus Cafe", "slug": "campus-cafe" },
  "subtotal": "160.00",
  "commission_amount": "8.00",
  "restaurant_amount": "152.00",
  "total_amount": "160.00",
  "order_status": "pending_acceptance",
  "payment_status": "pending",
  "order_location_type": "campus",
  "customer_location": "Hostel 4 Gate",
  "special_instructions": "No onions",
  "created_at": "2026-12-02T10:00:00Z",
  "updated_at": "2026-12-02T10:00:00Z",
  "items": [
    {
      "menu_item_id": "00000000-0000-4000-8000-000000000001",
      "item_name": "Veg Bowl",
      "unit_price": "80.00",
      "quantity": 2,
      "line_total": "160.00"
    }
  ]
}
```

Order creation (`POST /orders`) requires an approved restaurant, `is_available=True` items, and `is_active=True` categories where an item is categorized. The API locks and revalidates the restaurant and requested menu rows in PostgreSQL before storing immutable item-name/price snapshots, rejecting any unavailable item or inactive category with **HTTP 409 Conflict**. It atomically writes the order, snapshots, and initial `pending_acceptance` status-history record. New orders use `payment_status=pending`; creation does not mean payment success or restaurant acceptance. The API response omits pickup verification data and idempotency internals. No unpaid-order endpoint is available to restaurant users.

BiteLane charges a fixed 5% commission (`Decimal("0.05")`) on the food subtotal. It is not configurable through environment variables, runtime settings, or administrator controls. Amounts use Decimal and round to two places with `ROUND_HALF_UP`; restaurant share is subtotal minus commission, and customer total equals subtotal. No taxes or gateway fees are added. No commission ledger entry is created before verified payment.

`Idempotency-Key` values are unique per customer at the database level. The API stores a SHA-256 hash of the canonical effective request; item order does not affect the hash, and blank special instructions normalize to null. Repeating the same key and payload returns the original order; changing the payload with a used key returns HTTP 409. The database unique constraint resolves concurrent duplicate submissions. SQLite test fixtures do not implement PostgreSQL `FOR UPDATE`, so production row-lock concurrency has not been integration-tested.

The Phase 3D-1 migration is named `0003_order_idempotency`. It adds nullable key/hash columns (to preserve existing orders), requires the two fields to be paired, and uniquely constrains the customer/key pair. API-created orders always set both values. The project reports this migration applied to development Supabase; confirm that state independently before deployment.

Run the backend and frontend checks locally:

```powershell
cd backend
.\.venv\Scripts\python.exe -m pytest
cd ..\frontend
npm run lint
npm run build
```

### Optional PostgreSQL payment concurrency tests

The real PostgreSQL integration tests are in `tests/integration/test_payment_postgres.py`. Set `BITELANE_TEST_DATABASE_URL` to a direct loopback PostgreSQL connection for a database named exactly `bitelane_test`. The tests never read `DATABASE_URL`; if the dedicated variable is absent, they skip. URLs with non-loopback hosts, another database name, or connection-routing overrides are rejected.

Each test creates one uniquely named `bl_test_<uuid>` schema inside `bitelane_test`, then creates tables from current SQLAlchemy metadata there. The external `auth.users` reference is mapped into that schema. Test records use unique identifiers. Concurrent requests each get a separate SQLAlchemy session and PostgreSQL connection. Fixture teardown drops only that generated schema with `CASCADE`; it does not create or drop the database, run Alembic, or touch other schemas. Razorpay calls use an HTTPX mock transport.

Run just this optional suite from `backend` with:

```powershell
.\.venv\Scripts\python.exe -m pytest tests\integration\test_payment_postgres.py -q
```

### Provisioning the first admin

Create and verify the intended user through Supabase Auth. An authorized database operator must independently verify that user's Auth UUID and corresponding `public.profiles` row, then perform a controlled, auditable role update in the restricted Supabase SQL Editor. For example:

```sql
UPDATE public.profiles
SET role = 'admin'
WHERE id = '<VERIFIED_AUTH_USER_UUID>'::uuid
  AND role = 'customer';
```

Confirm exactly one row was updated. If the profile is absent or the result is not exactly one row, stop and investigate. Do not create public admin signup or promotion endpoints, trust user metadata for role assignment, or place database/service-role credentials in frontend configuration. This procedure is documented only and was not executed.

The backend needs `SUPABASE_URL` to retrieve the project's asymmetric JWKS. Configure an ES256 or RS256 signing key in Supabase. Projects that only use legacy HS256 have no JWKS keys; this implementation rejects that configuration instead of using a shared secret or silently making an insecure fallback. Supabase's documented alternative is to verify the token through its Auth `/user` endpoint with the publishable key, but that fallback is not implemented.

```powershell
cd backend
.\.venv\Scripts\Activate.ps1
alembic current
```

That command requires a real `DATABASE_URL`. Run local backend tests without production credentials using `pytest`.

Run frontend checks from `frontend`:

```powershell
npm run lint
npm run build
```

## CORS

`CORS_ORIGINS` is a comma-separated list. Local default:

```
http://localhost:5173,http://127.0.0.1:5173
```

## Secrets

Do not put `SUPABASE_SERVICE_ROLE_KEY`, `RAZORPAY_KEY_SECRET`, or `RAZORPAY_WEBHOOK_SECRET` in any `VITE_` variable or frontend source file.

## Phase 3D-2B/2C Razorpay Test Mode payments and webhooks

The cart checkout creates an unpaid customer order, then asks FastAPI to create a Razorpay payment attempt. The browser loads Razorpay's hosted Checkout script and receives only the public key ID, provider order ID, amount in paise, and currency. `RAZORPAY_KEY_SECRET` stays in the backend environment and is never sent to or stored by the frontend. Never place Razorpay secret or webhook values in a `VITE_` variable.

Set `RAZORPAY_KEY_ID`, `RAZORPAY_KEY_SECRET`, and `RAZORPAY_WEBHOOK_SECRET` in the local `backend/.env` using Razorpay **Test Mode** credentials and the webhook secret configured with Razorpay. Automatic capture must be enabled in the Razorpay account dashboard; a merely authorized payment will not be treated as paid. Do not copy real credentials into source code, examples, documentation, logs, or issue reports. No payment is started by the backend tests: the provider client is exercised through HTTPX `MockTransport`.

The relevant endpoints are:

- `POST /orders/{order_id}/payments` — customer-owned order; requires an `Idempotency-Key` header. The API creates and persists a payment attempt, then creates the provider order. A replay with the same key returns the existing attempt; a pending attempt with an unknown provider result is not automatically repeated.
- `GET /orders/{order_id}/payments/{payment_id}` — returns the authenticated customer's attempt state.
- `POST /orders/{order_id}/payments/{payment_id}/verify` — verifies the Checkout callback and checks the payment against Razorpay's authenticated API.

Example payment-attempt request:

```http
POST /orders/00000000-0000-4000-8000-000000000010/payments
Authorization: Bearer <SUPABASE_ACCESS_TOKEN>
Idempotency-Key: 2f7398a5-c447-4024-aeb4-21d4556d588d
```

The API derives amount from the stored order; clients cannot provide or change it. An initial response resembles:

```json
{
  "id": "00000000-0000-4000-8000-000000000020",
  "order_id": "00000000-0000-4000-8000-000000000010",
  "attempt_status": "pending",
  "order_status": "pending_acceptance",
  "order_payment_status": "pending",
  "amount": "160.00",
  "currency": "INR",
  "expires_at": "2026-12-02T10:10:00Z",
  "checkout": {
    "key": "rzp_test_public_key_id",
    "order_id": "order_test_provider_id",
    "amount": 16000,
    "currency": "INR"
  },
  "requires_reconciliation": false,
  "message": null
}
```

After Checkout, send `razorpay_order_id`, `razorpay_payment_id`, and `razorpay_signature` to the verify endpoint. A browser callback alone is not proof of payment. FastAPI checks the signature, fetches the payment from Razorpay, and only accepts a captured INR payment with matching order and amount. It atomically marks payment/order payment status successful and posts the fixed 5% commission once. The food subtotal remains the customer's total; the order stays `pending_acceptance` until a later restaurant-operations phase.

An order expires ten minutes after its original creation time; retries do not reset this window. A definitive failed payment can be retried with a new payment-attempt key. Reusing the key for the same order returns its existing attempt; using it for another order conflicts. The database permits only one pending or successful attempt per order. Ambiguous provider timeouts are retained as pending and require reconciliation rather than an automatic duplicate call. A capture after expiry, with mismatched amount/currency/order, or without a valid signature is recorded for reconciliation and never triggers fulfilment or commission.

`POST /webhooks/razorpay` accepts Razorpay's signed raw-body webhook with `X-Razorpay-Signature` and `x-razorpay-event-id` headers. The backend verifies HMAC using `RAZORPAY_WEBHOOK_SECRET`; event IDs and SHA-256 payload hashes provide durable replay handling. Supported payment events are `payment.authorized`, `payment.failed`, and `payment.captured`. Authorization never marks an order paid. Captures are checked against the stored payment attempt and order; expired, competing, or mismatched captures are retained for reconciliation without fulfilment or commission. Identical event replays are acknowledged without reprocessing; conflicting bodies for a previously seen event ID are flagged for reconciliation. The endpoint does not store raw payloads or log provider response bodies.

Phase 3D-2B adds Alembic migration `0004_payment_attempt_safety`, Phase 3D-2C adds `0005_razorpay_webhook_events`, Phase 3D-2D adds `0006_refund_lifecycle`, Phase 2E adds `0007_verified_phone_auth`, Phase D adds `0008_order_location`, Phase E adds `0009_pickup_verification_security`, Phase F adds `0010_phase_f_auto_cancel_refunds`, Phase G adds `0011_phase_g_notifications`, the Google OAuth redesign adds `0012_google_oauth_profiles`, Phase I finalization adds `0013_admin_audit_logs`, vendor-type onboarding adds `0014_vendor_types`, security privilege hardening adds `0015_revoke_security_definer_exec`, reason-required pickup-bypass audit adds `0016_pickup_completion_bypass`, restaurant schedule + menu Broadcast adds `0017_restaurant_schedule_realtime`, seeded catalog tracking + deletion tombstones adds `0018_catalog_seed_tracking`, public API RLS hardening adds `0019_public_api_rls_hardening`, security/UX lifecycle constraints add `0020_security_ux_lifecycle`, single vendor owner lock adds `0021_single_vendor_owner_lock`, vendor earnings & manual payouts add `0022_vendor_earnings_and_payouts`, payout immutability triggers add `0023_payout_immutability_triggers`, and paid batch item reassignment protection adds `0024_prevent_paid_batch_item_reassignment`. Production Supabase (`dzrnmzouodvgwxeqcmzd`) is reportedly at `0024_prevent_paid_batch_item_reassignment`. Any future revisions on a target database must be verified with `alembic current` and executed only through controlled rollout.

### Historical Migration Rollout Reference (`0016` -> `0018` / Fresh DB `0001` -> `0018` — Non-Current)

> **Historical / Non-Current Note:** Supabase project `dzrnmzouodvgwxeqcmzd` is **production** (not staging), and migrations `0017`–`0024` have reportedly already been applied and verified (`0024_prevent_paid_batch_item_reassignment`). The `0016 -> 0018` sequence below is preserved solely for historical context — **none of the SQL or commands below are current deployment instructions**. In particular, these examples are **not** a complete fresh-database bootstrap procedure; a fresh database must follow the complete current migration history (`0001` through `0024_prevent_paid_batch_item_reassignment`) and current setup prerequisites.

In managed Supabase, `realtime.messages` is owned by `supabase_realtime_admin`, while the Alembic migration role (`postgres`) is not a member of `supabase_realtime_admin` (`postgres_is_member = false`) and cannot execute `CREATE POLICY` or `DROP POLICY` on `realtime.messages`. Additionally, `0011_phase_g_notifications` rejects any unexpected policy on `realtime.messages` outside the two `0011` policies, so on a brand-new database a pause was historically required between `0016` and `0017` to create `bitelane_realtime_menu_select` as owner.

Historical reference sequence from the pre-`0019` rollout (for archival context only):

1. **Historical pre-flight checks**:
   - Confirm `pickup_verifications` was empty (or plan encrypted code migration if rows existed, because `0009_pickup_verification_security` refuses upgrade when unencrypted legacy rows exist).
   - Confirm RLS was enabled on `realtime.messages` (`relrowsecurity = true`) and that `realtime.topic()` and `auth.uid()` existed.
   - Verify the Realtime dashboard setting **Allow public access** is disabled so private Broadcast channels cannot be bypassed via public channels.

2. **Historical `realtime.messages` `SELECT` policies (pre-`0011` owner SQL Editor step)**:
   Because migration `0011` executes before `0012_google_oauth_profiles` adds `profiles.disabled_at`, both policies used `(to_jsonb(p) ->> 'disabled_at') IS NULL`. That expression compiles and succeeds before `0012` (evaluating to `NULL IS NULL -> true` when the column is absent) and dynamically blocks disabled profiles (`disabled_at IS NOT NULL`) immediately once `0012` adds the column — without re-creating policies after `0012`:

**HISTORICAL EXAMPLE ONLY — DO NOT EXECUTE AGAINST CURRENT PRODUCTION.**

```sql
CREATE POLICY bitelane_realtime_customer_select
    ON realtime.messages
    AS PERMISSIVE
    FOR SELECT
    TO authenticated
    USING (
        realtime.messages.extension = 'broadcast'
        AND (SELECT auth.uid()) IS NOT NULL
        AND realtime.topic() = ('customer:' || (SELECT auth.uid())::text)
        AND EXISTS (
            SELECT 1
            FROM public.profiles AS p
            WHERE p.id = (SELECT auth.uid())
              AND (to_jsonb(p) ->> 'disabled_at') IS NULL
        )
    );

CREATE POLICY bitelane_realtime_restaurant_select
    ON realtime.messages
    AS PERMISSIVE
    FOR SELECT
    TO authenticated
    USING (
        realtime.messages.extension = 'broadcast'
        AND (SELECT auth.uid()) IS NOT NULL
        AND EXISTS (
            SELECT 1
            FROM public.restaurant_members AS rm
            INNER JOIN public.restaurants AS r
                ON r.id = rm.restaurant_id
            INNER JOIN public.profiles AS p
                ON p.id = rm.user_id
            WHERE rm.user_id = (SELECT auth.uid())
              AND (to_jsonb(p) ->> 'disabled_at') IS NULL
              AND r.status = 'approved'
              AND rm.role IN ('owner', 'manager', 'staff')
              AND realtime.topic() = ('restaurant:' || rm.restaurant_id::text)
        )
    );
```

3. **Historical policy verification query before running Alembic**:
   Historically confirmed that **only** `bitelane_realtime_customer_select` and `bitelane_realtime_restaurant_select` existed on `realtime.messages`, both `PERMISSIVE` `SELECT` policies targeting `{authenticated}` with no `INSERT`/`UPDATE`/`DELETE`/`ALL` client policies:

**HISTORICAL EXAMPLE ONLY — DO NOT EXECUTE AGAINST CURRENT PRODUCTION.**

```sql
SELECT policyname, permissive, roles, cmd, qual, with_check
FROM pg_policies
WHERE schemaname = 'realtime' AND tablename = 'messages'
ORDER BY policyname;
```

   Migration `0011` inspects `realtime.messages` before modifying any policies or creating tables: it rejects unexpected or write policies for **both** owner and non-owner roles without deleting unrelated policies, and requires a non-owner migrator (`postgres`) to pass strict semantic validation verifying target table, command, role (`authenticated`), Broadcast-only `extension`, topic binding, approved restaurant membership, and `(to_jsonb(p) ->> 'disabled_at') IS NULL`.

4. **Historical `bitelane_realtime_menu_select` policy prerequisite (`0017_restaurant_schedule_realtime`)**:
   This historical prerequisite was part of the old `0016 -> 0018` rollout and **must not be recreated, modified, or reapplied** as part of current production setup (production `dzrnmzouodvgwxeqcmzd` is already reported at `0024_prevent_paid_batch_item_reassignment` with this policy active). On a pre-`0017` database, it had to be created as owner **before** upgrading `0017 -> 0018` (and **not** before `0011` on an empty database because `0011` rejects policies outside the two `0011` policies):

**HISTORICAL EXAMPLE ONLY — DO NOT EXECUTE AGAINST CURRENT PRODUCTION.**

```sql
CREATE POLICY bitelane_realtime_menu_select
    ON realtime.messages
    AS PERMISSIVE
    FOR SELECT
    TO anon, authenticated
    USING (
        extension = 'broadcast'
        AND EXISTS (
            SELECT 1
            FROM public.restaurants AS r
            WHERE (r.status)::text = 'approved'
              AND realtime.topic() = ('menu:' || (r.slug)::text)
        )
    );
```

   Historically kept `FROM public.restaurants AS r`, `(r.status)::text = 'approved'`, and `('menu:' || (r.slug)::text)` verbatim so `0017`'s strict `pg_policies.qual` validation passed cleanly for `postgres`.

5. **Historical Alembic upgrade reference (`0016` -> `0018`)**:
   This `0016 -> 0018` command is **not** a current deployment instruction (production `dzrnmzouodvgwxeqcmzd` is reported at `0024_prevent_paid_batch_item_reassignment`, and a fresh database must run the complete current migration chain through `0024_prevent_paid_batch_item_reassignment` with all prerequisites):

**HISTORICAL EXAMPLE ONLY — DO NOT EXECUTE AGAINST CURRENT PRODUCTION.**

```powershell
# Historical reference only — NOT a current deployment command
cd backend
.\.venv\Scripts\python.exe -m alembic upgrade 0018_catalog_seed_tracking
```

   `0009_pickup_verification_security` automatically widens `public.alembic_version.version_num` to `VARCHAR(64)` on PostgreSQL. To roll back `0017 -> 0016` on managed Supabase later, first run `alembic downgrade 0017_restaurant_schedule_realtime`, have an owner role run `DROP POLICY IF EXISTS bitelane_realtime_menu_select ON realtime.messages;`, and then run `alembic downgrade 0016_pickup_completion_bypass`. Deploy application code referencing `0017`/`0018` only after the target database reaches `0018_catalog_seed_tracking`.

### Hosted Deployment Config (`render.yaml` & `frontend/vercel.json`)

- **Render (`render.yaml`)**: Deploys `bitelane-api` (`uvicorn app.main:app --host 0.0.0.0 --port $PORT --proxy-headers --forwarded-allow-ips="*"`, health check `/ready` (database readiness)) and `bitelane-worker` (`python -m app.worker` as a separate persistent worker service). Keep all secret env vars (`sync: false`) configured per environment.
- **Vercel (`frontend/vercel.json`)**: Configures SPA `/index.html` fallback rewrites for React Router deep links and OAuth `/auth/callback` while excluding static assets (`/assets/*`, `/catalog/*`, `/images/*`, `/sw.js`, `/manifest.webmanifest`) and keeping `/sw.js` uncached (`no-cache, no-store, must-revalidate`).

No live migration was executed, no live Supabase Realtime settings were altered, and no live push/Razorpay request was sent during local Phase G implementation. Validate webhook delivery over HTTPS and configure Supabase Realtime / VAPID keys only after migrations have been reviewed and applied.

## Phase F & Phase G worker (`app.worker`)

Run the durable background worker as a separate process alongside the FastAPI server:

```powershell
cd backend
.\.venv\Scripts\python.exe -m app.worker
```

Pass `--once` (`python -m app.worker --once`) to execute a single tick and exit cleanly.

Worker & notification configuration variables:

- **Phase F auto-cancel & refunds (backend only)**: `ORDER_ACCEPTANCE_TIMEOUT_SECONDS` (default `300`), `WORKER_POLL_INTERVAL_SECONDS` (default `1.0`), `WORKER_BATCH_SIZE` (default `25`), `WORKER_LEASE_SECONDS` (default `60`), `REFUND_RETRY_MAX_ATTEMPTS` (default `5`), `REFUND_RETRY_BASE_DELAY_SECONDS` (default `5`), and `REFUND_RETRY_MAX_DELAY_SECONDS` (default `300`).
- **Phase G notifications & Web Push (backend only)**: `PUSH_SUBSCRIPTION_ENCRYPTION_KEY` (dedicated AEAD secret; fails closed in production and must differ from `PICKUP_CODE_SECRET`), `VAPID_PUBLIC_KEY`, `VAPID_PRIVATE_KEY`, `VAPID_SUBJECT` (`mailto:` or `https://`), `PUSH_ALLOWED_HOST_PATTERNS` (strict exact/dot-suffix push relay allowlist; set `*` to disable), `SUPABASE_URL`, `SUPABASE_SERVICE_ROLE_KEY`, `NOTIFICATION_BATCH_SIZE` (default `50`), `NOTIFICATION_LEASE_SECONDS` (default `30`), `NOTIFICATION_RETRY_MAX_ATTEMPTS` (default `6`), `NOTIFICATION_RETRY_BASE_DELAY_SECONDS` (default `5`), `NOTIFICATION_RETRY_MAX_DELAY_SECONDS` (default `300`), `NOTIFICATION_RETENTION_DAYS` (default `30`), `PUSH_REVOKED_RETENTION_DAYS` (default `90`), `PUSH_SUBSCRIPTIONS_PER_USER_LIMIT` (default `10`), `PUSH_SUBSCRIBE_RATE_LIMIT_MAX` (default `20`), `PUSH_UNSUBSCRIBE_RATE_LIMIT_MAX` (default `20`), `PUSH_HTTP_TIMEOUT_SECONDS` (default `10.0`), and `REALTIME_HTTP_TIMEOUT_SECONDS` (default `5.0`).
- **Frontend public VAPID key (`frontend/.env`)**: `VITE_VAPID_PUBLIC_KEY` (optional fallback if not reading exclusively from `GET /push/status`; never expose `VAPID_PRIVATE_KEY` or `SUPABASE_SERVICE_ROLE_KEY` in frontend env).

Production requirements & test boundaries:

- Deploy `python -m app.worker` as a dedicated always-on process/service separate from the FastAPI web process; multiple worker instances coordinate via PostgreSQL `FOR UPDATE SKIP LOCKED` and lease tokens/expiries. Phase F financial steps always execute before Phase G notification dispatch on every tick.
- Local tests mock Supabase Realtime Broadcast HTTP, `pywebpush` push delivery, browser `Notification` / `PushManager`, and `AudioContext`, and verify PostgreSQL RLS policy logic and `SKIP LOCKED` concurrency in an isolated `bitelane_test` schema. End-to-end delivery over real FCM/Apple/Mozilla push relays and Supabase's managed Realtime cluster is covered locally by mocked unit/integration suites; hosted live acceptance checks remain pending after Render/Vercel production deployment.
- Browser PWA notes: Vite uses `vite-plugin-pwa` (`injectManifest` with `frontend/src/sw.ts`); service worker push alerts require HTTPS in production and require Add to Home Screen installation on iOS/iPadOS Safari.

## Phase H performance, caching, and mobile UX

- **Bundle & code splitting**: Route-level lazy loading (`frontend/src/app/router.tsx`) and vendor `manualChunks` (`frontend/vite.config.ts`) reduced the initial Vite entry bundle from `661.34 kB` (`184.45 kB` gzip) to `54.93 kB` (`16.07 kB` gzip) with zero oversized chunk warnings.
- **Caching rules & verification**: Public discovery uses 4-minute `staleTime` + `Cache-Control: public, max-age=30, stale-while-revalidate=180`; checkout availability (`CartPage`) enforces `staleTime: 0` + `cache: 'no-store'`; all private APIs emit `Cache-Control: no-store, private` and are matched by `NetworkOnly` in `frontend/src/sw.ts`.
- **Pagination defaults**: `/public/restaurants` supports `limit` (`1..200`, default `100`) and `offset`, `/admin/restaurant-applications` supports `limit` (`1..100`, default `50`) and `offset`, and both `CustomerOrdersPage` (`25` per increment) and `RestaurantOrdersPage` (`50` per increment + status tabs) paginate cleanly.

## Phase I role-based workspaces and routes

- **Role workspaces**:
  - **Customer**: `/`, `/r/:slug`, `/cart`, `/orders`, `/orders/:orderId`, `/partner/apply` (and `/restaurants/apply` alias), `/app`
  - **Restaurant operator**: `/restaurants` (`GET /restaurants/mine/summary`), `/restaurants/:restaurantId/orders` (Pending, Accepted, Preparing, Ready for pickup, Completed, Rejected, Cancelled filters + pickup verification), `/restaurants/:restaurantId` (profile, categories, menu items, availability controls with `Mark Out of Stock` / `Mark Available`)
  - **Admin**: `/admin` (`GET /admin/overview`), `/admin/restaurant-applications` (with persisted audit records + `no-store` headers), `/admin/restaurants` (suspend/reactivate with audit trail), `/admin/orders` (searchable redacted orders/payments, server-computed `refund_eligibility`, separate manual refund trigger & pending refund retry), `/admin/refunds` (refund retry eligibility, reconciliation flags, `CommissionLedger` entries), `/admin/customers`, `/admin/audit` (filtered `AdminAuditLog`, `OrderStatusHistory`, `PickupVerificationEvent`, and `RazorpayWebhookEvent` with pagination & pre-`0013` coverage notice)
- **Important caveats / pending external configuration**:
  - Current payout policy is **manual vendor payouts** (UPI/bank transfer with recorded UTR/RRN reference, `0022`–`0024`, `razorpay_route_configured: false`); automated Razorpay Route transfers are not part of the current policy.
  - Persistent `admin_audit_logs` records begin at migration `0013_admin_audit_logs`; earlier pre-`0013` admin decisions were not captured separately and are not fabricated.
  - Production Supabase (`dzrnmzouodvgwxeqcmzd`) is migrated and verified at `0024_prevent_paid_batch_item_reassignment` (`2026-12-24`). Render production backend (`bitelane-api` + `bitelane-worker`), Vercel frontend deployment, and live Razorpay acceptance testing remain pending.

## Local Development vs. Production Validation

Do **not** treat local API/UI checks or mocked automated tests as live production verification:

- **Local development validation (isolated / mocked)**: Exercises local Vite + FastAPI endpoints and automated `pytest` / `vitest` runs using isolated SQLite, local Docker PostgreSQL 16 (`bitelane_test`), and mocked Razorpay HTTP transport (`httpx.MockTransport`) / mocked Checkout callbacks.
- **Production database & runtime validation (`dzrnmzouodvgwxeqcmzd`)**: Production PostgreSQL schema is verified at `0024_prevent_paid_batch_item_reassignment` (`0017`–`0024` applied and verified `2026-12-24`). Live Render backend, `app.worker`, Vercel frontend, live Razorpay keys/webhooks, Supabase Realtime private Broadcast delivery, and external Web Push notifications remain pending deployment and live acceptance verification.

### Recorded Local Validation (`2026-12-17`)

- `GET /health`: passed; environment reported `development`.
- `GET /public/restaurants`: passed; one approved restaurant returned.
- Vendor filters (`shop`, `restaurant`, `street_food`): passed.
- Public menu default (`include_unavailable=false`) and `?include_unavailable=true`: passed.
- Frontend screenshot verification: confirmed an available product shows **Add to cart** (`Add to Cart`) and an unavailable product displays **Out of Stock**.
- Backend E2E command:
  ```powershell
  pytest tests/test_phase_j_e2e_journey.py -k "full_end_to_end_customer_order_journey" -v
  ```
  - Result: **`2 passed, 1 deselected`**.
  - Coverage: confirms unavailable-item checkout rejection with **HTTP 409** alongside valid **Campus** and **Outside Campus** end-to-end order journeys.
- Recorded limitations for this validation pass:
  - The automated test uses an isolated SQLite database and mocked Razorpay responses.
  - The local API's exact connected Supabase project has not yet been independently identified.
  - No live payment or production checkout has been verified.

### Customer UI/UX, Performance & Privacy Upgrade (`2026-12-17`)

- **Interactive Menu Stepper & Persistent Cart Limits (`frontend/src/stores/cart-store.ts`)**: Public menu cards render a clear `ADD` button that transitions immediately into a centered `[ − qty + ]` stepper capped at `MAX_ITEM_QUANTITY = 20` per item (`1–20` integers). Decrementing from `1` removes the item and clears temporary checkout selection when empty. Persisted Zustand storage key `bitelane-customer-cart` (`version: 6`) sanitizes malformed or out-of-range persisted quantities during hydration while retaining valid guest cart items across refreshes, while backend `POST /orders` retains its `1–99` validation limit unchanged.
- **Sticky Floating Cart Bar (`frontend/src/components/cart/StickyCartBar.tsx`, `frontend/src/lib/cart-ui.ts`)**: Displays item count, live TanStack Query food subtotal only when every cart item resolves to an available menu item (never showing partial subtotals or persisted prices), a clear `Price unverified` / review notice when any cart item is unavailable or missing, and a `View Cart` CTA while browsing discovery/menu pages; stays hidden on `/cart`, authentication, restaurant, and admin routes.
- **Product Thumbnails & Smart Category Fallbacks (`frontend/src/components/menu/ItemThumbnail.tsx`)**: Fixed `80×80` (`h-20 w-20`) `object-cover` square frames with `loading="lazy"`, `decoding="async"`, loading skeleton overlays cleared on `onLoad`, and `onError` SVG fallbacks mapped by item/category across Maggi & instant snacks, chai & coffee, beverages, biscuits & chips, street food, and soaps & daily essentials.
- **Production PostgreSQL RLS & Authorization Verification (`dzrnmzouodvgwxeqcmzd`, Historical `2026-12-17` -> Migrated `2026-12-24`)**: Read-only verified on production project `dzrnmzouodvgwxeqcmzd` (`alembic_version = 0024_prevent_paid_batch_item_reassignment`, `relrowsecurity = true`, Data API grants revoked under `0019` and `0022`, `Order.customer_id` isolation enforced by FastAPI).

### Recorded Production Preflight (`dzrnmzouodvgwxeqcmzd`, Historical `2026-12-17`)

- **Database schema & Realtime policies**: Confirmed `alembic_version = 0014_vendor_types`; confirmed `realtime.messages` has `relrowsecurity = true` (`owner = supabase_realtime_admin`) with only `bitelane_realtime_customer_select` and `bitelane_realtime_restaurant_select` (`PERMISSIVE`, `SELECT`, `authenticated`).
- **Supabase Auth public verification**: `GET /auth/v1/.well-known/jwks.json` returned HTTP `200` (`algs: ['ES256']`), and `GET /auth/v1/settings` returned HTTP `200` with `external.google = true` and `external.phone = false`.
- **Background worker & Web Push readiness**: Configured dedicated distinct `PICKUP_CODE_SECRET`, `PUSH_SUBSCRIPTION_ENCRYPTION_KEY`, and matching ECDSA P-256 `VAPID_PUBLIC_KEY` / `VAPID_PRIVATE_KEY` in gitignored local `backend/.env`; `validate_notification_settings()` returned `[]` and `python -m app.worker --once` completed a clean non-mutating tick against staging DB (while external `SUPABASE_SERVICE_ROLE_KEY`, `RAZORPAY_KEY_ID`, `RAZORPAY_KEY_SECRET`, and `RAZORPAY_WEBHOOK_SECRET` remain unset locally).
- **Security advisors & migration `0015_revoke_security_definer_exec`**: Migration `0015` has been applied and read-only verified on staging, revoking `PUBLIC`/`anon`/`authenticated` `EXECUTE` on the reviewed trigger functions while preserving required trigger execution. Auth Leaked Password Protection remains a separate dashboard setting to verify.

Restaurant application submission, owner status viewing, admin approval/rejection and workspace oversight, vendor-type onboarding & catalog auto-seeding, restaurant profile/menu/availability operations, anonymous approved-vendor browsing with search & category tabs, customer cart/order APIs, Test Mode payment verification, signed Razorpay webhook processing, Phase 3D-3A/E pickup verification, Phase F automatic 5-minute timeout cancellation with durable full-refund processing, Phase G Realtime private-channel broadcasts with Web Push & repeating restaurant alerts, Phase H caching/code splitting/mobile UX hardening, Phase I role-aware Customer, Restaurant, and Admin workspaces, and Phase J end-to-end order journey coverage are implemented. Supabase Auth remains the identity provider; FastAPI and PostgreSQL remain the business-logic and concurrency authority.


## Migration 0019 — Supabase public Data API RLS lockdown

Migration `0019_public_api_rls_hardening` closes the broad `anon` / `authenticated` grants found during the Mumbai staging security audit. It is intentionally designed around the existing architecture: browser business-data requests go through FastAPI; Supabase JS is used for Auth/session handling and private Realtime subscriptions.

### What the migration changes

- Enables RLS on the 14 previously unprotected public tables, including `alembic_version`, orders, payments, refunds, pickup verification, restaurant, and menu tables. It keeps RLS enabled on `profiles`.
- Revokes all table and sequence privileges in `public` from `PUBLIC`, `anon`, and `authenticated`. It also removes those roles from the default table/sequence privileges for objects subsequently created by the Alembic `postgres` role.
- Adds only three read-only policies needed by the existing private Realtime authorization rules:
  - `profiles`: authenticated users can read only their own non-disabled profile.
  - `restaurants`: anon/authenticated can read only approved restaurant `id`, `slug`, and `status` columns (needed by the public-menu Realtime topic check).
  - `restaurant_members`: authenticated users can read only their own `restaurant_id`, `user_id`, and `role` fields (needed by the restaurant Realtime topic check).
- Creates no client INSERT, UPDATE, DELETE, or ALL policies. It does not change `service_role` grants.
- The FastAPI database connection must continue to use the trusted `postgres` / BYPASSRLS role (or another explicitly trusted server role). Do not configure the browser with a database credential or move business-data access to direct Supabase table queries.

### Migration 0019 Historical Rollout Note

Migration `0019_public_api_rls_hardening` (along with `0017`–`0024`) has been applied and verified on production Supabase `dzrnmzouodvgwxeqcmzd`.

Migration `0019` is deliberately forward-only: its downgrade raises an explicit error rather than restoring the old grants that exposed business tables through the Data API. Use a separately reviewed forward migration for any recovery.

## Phase M — Vendor Earnings, Manual Payouts & Immutability Triggers (`0021`–`0024`)

- **Alembic Head:** `0024_prevent_paid_batch_item_reassignment (head)` (`0021_single_vendor_owner_lock` -> `0022_vendor_earnings_and_payouts` -> `0023_payout_immutability_triggers` -> `0024_prevent_paid_batch_item_reassignment`).
- **Immutability & Concurrency:** PostgreSQL triggers enforce append-only `vendor_ledger_entries` and `payout_audit_logs`, immutable `paid` `payout_batches`, and `BEFORE INSERT OR UPDATE OR DELETE` protection on `payout_batch_items` against paid-batch insertion/reassignment/modification (`SET search_path = ''`, `EXECUTE` revoked from `PUBLIC`, `anon`, and `authenticated`). Superuser/table-owner DBAs remain outside trigger scope.
- **Payment & Reconciliation Guards (`payouts.py`):** Vendor `order_earning` crediting and `sync_vendor_financial_ledger` require exactly one captured Razorpay payment matching order total, `provider_amount`, `provider_payment_id`, `provider_order_id`, and `INR` currency; `create_payout_batch` independently enforces `reconciliation_ok == True` (`reconciliation_discrepancy == 0.00`) under lock before reserving entries.
- **Production Database Status (`dzrnmzouodvgwxeqcmzd`, `2026-12-24`):** Migrations `0017` through `0024` have been applied in order and verified (`public.alembic_version = '0024_prevent_paid_batch_item_reassignment'`, `bitelane_realtime_menu_select` active on `realtime.messages`, `0` duplicate owners, RLS enabled and `0023`/`0024` triggers active). Render production backend, Vercel frontend deployment, and live Razorpay acceptance testing remain **Pending**.

## Phase B — Vendor Onboarding, FSSAI Verification & PAN Encryption (`0026`)

- **Migration `0026_vendor_onboarding_fssai`**: Adds `vendor_invites`, onboarding/FSSAI/agreement columns, and `pan_ciphertext` / `pan_masked` / `pan_hmac` on `restaurants`, backfilling existing `pan_number` rows (failing loudly if `PAN_ENCRYPTION_KEY` or `PAN_HMAC_KEY` is missing) while preserving `pan_number` until a separate later cleanup migration.
- **Production Downgrade Warning:** **Do NOT downgrade `0026_vendor_onboarding_fssai` in production once PANs have been saved.** Phase B onboarding stores PANs only in `pan_ciphertext` / `pan_masked` / `pan_hmac` (`pan_number` is `NULL`); downgrading drops those columns and permanently destroys encrypted PAN data.

## Phase 1 — Free-Hosting Worker Tick (`POST /internal/jobs/tick`)

Render Free web services do not support a separate background worker (`bitelane-worker` is commented out in `render.yaml` for paid plans only). Instead, trigger the existing worker logic via an external 1-minute cron calling `POST /internal/jobs/tick`.

### Configuration

- `INTERNAL_JOB_SECRET`: Long random secret set on the Render API service (and stored in your external cron provider). Validated with `hmac.compare_digest` against the `X-Internal-Job-Secret` request header and never logged. Returns `503` if unset, `401` if invalid.
- `INTERNAL_JOB_RATE_LIMIT_MAX` (default `10`) / `INTERNAL_JOB_RATE_LIMIT_WINDOW_SECONDS` (default `60`): Per-IP sliding-window rate limit (`429` with `Retry-After`).
- `INTERNAL_JOB_MAX_SECONDS` (default `25.0`): Hard time budget per HTTP call via `threading.Timer` + `stop_event` passed to `run_worker_tick`.
- `ORDER_ACCEPTANCE_TIMEOUT_SECONDS` (default `300`, i.e. 5 minutes): Paid orders unaccepted after 5 minutes are auto-cancelled and refunded on the next 1-minute tick.

### External Cron Setup (1-Minute Interval)

Configure a free external scheduler (e.g. cron-job.org or Cloudflare Scheduled Worker) to run every **1 minute** (`* * * * *`):

- **Method & URL**: `POST https://<your-render-api-host>/internal/jobs/tick`
- **Header**: `X-Internal-Job-Secret: <INTERNAL_JOB_SECRET>`
- **Timeout**: `30s`
- **Overlap safety**: Concurrent or overlapping calls are safe because `auto_cancel`, `process_due_refunds`, and `process_due_notifications` use database row locks and lease timestamps. The response returns counts only (`scanned_orders`, `cancelled_orders`, `reconciliation_orders`, `processed_refunds`, `notifications_*`, `pruned_*`, `timed_out`).
