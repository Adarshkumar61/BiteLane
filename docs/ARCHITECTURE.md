# BiteLane Architecture

Approved technical architecture for implementation. Do not silently change the stack, database, authentication, payments, order workflow, roles, or business model.

The current implementation spans Phases 1 through M: Google OAuth customer authentication with profile completion (`0012_google_oauth_profiles`), vendor onboarding with vendor types (`0014_vendor_types`) and idempotent default catalog seeding (`is_available=False` for pre-seeded products), public discovery and menus, one-restaurant pickup cart/checkout, Razorpay verification and webhooks, four-digit pickup-code fulfilment (`0009`, `0016`), Phase F automatic cancellation and durable refund worker (`0010`), Phase G Realtime private-channel broadcasts with encrypted Web Push notifications (`0011`, `0017`), Phase H caching/code-splitting/mobile UX hardening, Phase I role-aware Customer, Restaurant, and Admin workspaces with persistent admin audit logging (`0013`), Phase J end-to-end order journey verification, Phase K/L Data API RLS lockdown and lifecycle hardening (`0018`–`0021`), and Phase M vendor earnings and manual payout immutability (`0022`–`0024`). Migrations `0001`–`0024` define the current schema chain through `0024_prevent_paid_batch_item_reassignment`, applied and verified on production Supabase (`dzrnmzouodvgwxeqcmzd`), while Render/Vercel hosting deployment remains pending.

## System shape

```
[ React SPA (Vite) ]
        |
        | HTTPS
        v
[ FastAPI business API ]
        |
        +--> PostgreSQL (source of truth)
        +--> Supabase Auth (identity)
        +--> Supabase Storage
        +--> Supabase Realtime
        +--> Razorpay (customer payments; vendor payouts are manual)
```

- **One frontend** with three role-based interfaces (customer, restaurant, admin).
- **One FastAPI application** as the business-logic authority. No microservices.
- **PostgreSQL** is the source of truth for business data.
- **Supabase Auth** manages identity. Privileged operations still go through FastAPI.
- Frontend never holds service-role keys or Razorpay secrets.

## Technology stack

### Frontend

React, TypeScript, Vite, Tailwind CSS, React Router, TanStack Query, React Hook Form, Zod, Zustand, Lucide React, Vite PWA Plugin.

Deployed on Vercel.

### Backend

Python 3.10 compatible, FastAPI, SQLAlchemy 2.x, Pydantic, Alembic, PyJWT, Pytest.

Hosted on managed Python infrastructure.

### Infrastructure

- Supabase Auth
- Supabase PostgreSQL
- Supabase Storage
- Supabase Realtime
- Vercel (frontend)
- Managed Python hosting (backend)
- Razorpay for customer payments; vendor payouts are manual UPI/bank transfers recorded by an admin with a UTR/RRN reference. Razorpay Route and automatic vendor transfers are not part of the approved model.

## Backend layout

```
backend/
  app/
    main.py              # FastAPI factory, CORS, lifespan
    core/                # Settings, logging
    api/                 # HTTP routers
    db/                  # Engine, session, declarative base
    models/              # SQLAlchemy business models
  alembic/               # Migrations
  tests/
```

FastAPI is the only place privileged business rules execute. SQLAlchemy talks to PostgreSQL. Alembic owns schema migrations. Pydantic Settings loads configuration from the environment.

## Frontend layout

```
frontend/src/
  app/                   # Router and providers
  components/            # Reusable UI and layout
  pages/                 # Route-level screens
  lib/                   # Env and API helpers
  stores/                # Zustand
  types/
```

The SPA communicates with FastAPI for all authoritative business operations and reads public Supabase URL/publishable key settings strictly for Supabase Auth and private Realtime channels.

## Configuration

All secrets live in environment variables.

| Concern | Frontend | Backend |
| --- | --- | --- |
| API base URL | `VITE_API_BASE_URL` | n/a |
| Supabase URL / anon key | public placeholders only | yes |
| Supabase service role | **never** | backend only |
| Database URL | never | `DATABASE_URL` |
| Razorpay key secret | **never** | backend only |
| Pickup code secret (`PICKUP_CODE_SECRET`) | **never** | backend only |
| CORS | n/a | `CORS_ORIGINS` |

The API exposes `GET /health` as a liveness check and `GET /ready` as a database-readiness check. Render uses `/ready` so an API instance is not considered healthy until its database connection is ready.

## Data and identity

- PostgreSQL (Supabase) is the system of record.
- Supabase Auth issues identity; FastAPI authorizes business actions against application data.
- Supabase Storage holds uploaded assets in later phases.
- Supabase Realtime may push live updates in later phases; PostgreSQL remains authoritative.

Profiles reference Supabase Auth's `auth.users(id)`; the application does not create a second credential store. FastAPI remains responsible for authorization and business rules. The schema provides relational constraints and is compatible with later Row Level Security policies, but RLS does not replace authorization in FastAPI or make a privileged database connection safe for direct client access.

## Authentication and authorization

- The browser uses `@supabase/supabase-js` with only the publishable/anon key. The SDK manages the PKCE session, persistence, refresh, signup, login, and local logout. The client-side protected route is only a navigation aid; it is not an API security boundary.
- Customer signup and login use **Supabase Google OAuth only** (`Continue with Google` via PKCE flow redirecting to `/auth/callback`). New and returning customers use the same Google sign-in button; SMS OTP, email OTP, and password sign-in/sign-up are disabled/removed in customer authentication.
- After successful Google authentication, FastAPI (`GET /auth/me`) reports server-authoritative `profile_completed` and `phone_verified` status. First-time customers with incomplete profiles complete their full name (pre-filled from Google metadata), manual Indian mobile number (validated and normalized to `+91XXXXXXXXXX`, stored in `profiles.phone` as **unverified** — `phone_verified=false`, never set via Google email or manual entry), and default Campus or Outside Campus profile location (`PUT /auth/me/profile` / `PATCH /auth/me/profile`). Saved profile locations never replace the explicit per-order Campus/Outside Campus pickup selection required at checkout (`POST /orders`).
- Historical `profiles.verified_phone` and `phone_verified_at` columns from `0007_verified_phone_auth` are retained untouched for grandfathered accounts; editing to a different manual mobile number clears stale verification flags so newly entered numbers are never misrepresented as OTP-verified. Matching an email address or phone string never merges profiles or transfers orders, restaurant memberships, refunds, or admin roles (`auth.users.id` -> `public.profiles.id` remains authoritative).
- Suspended or disabled accounts (`profiles.disabled_at IS NOT NULL`) are rejected (`403`) across all authenticated endpoints inside `get_current_profile`.
- FastAPI verifies Supabase access-token signatures using the project's asymmetric JWKS at `/auth/v1/.well-known/jwks.json`. It checks the signature, issuer, `authenticated` audience, expiry, user subject, and algorithm. The JWKS cache is limited to five minutes and PyJWT refreshes it when a token's key ID is not in the cached set.
- The backend does not verify tokens using the service-role key or legacy JWT secret. Supabase documents that legacy HS256 projects do not publish public JWKS keys and recommends verifying those tokens with the Auth `/user` endpoint using the publishable key, or migrating to an asymmetric signing key. That network fallback is not implemented here: configure an asymmetric signing key before using the FastAPI bearer-authenticated endpoints; an empty JWKS is surfaced as a configuration error.
- Signup provisioning runs in a `SECURITY DEFINER` trigger with an empty `search_path`, fully qualified table names, fixed `customer` role, and `ON CONFLICT DO NOTHING`. User-editable metadata is never used for authorization or role assignment. Existing profile rows are preserved during backfill.
- Customer/admin permissions are read from `public.profiles`; restaurant permissions are queried by both authenticated user ID and requested restaurant ID. Owner/manager-only actions check the stored membership role.
- The provisioning migration enables RLS on `public.profiles` and creates no client policies. The API's current `DATABASE_URL` connection does not automatically carry the caller's Supabase JWT or set `auth.uid()` transaction context; a privileged database role may bypass RLS. Therefore RLS is not an authorization boundary for FastAPI requests, and every API operation must enforce database-backed authorization explicitly.

## Restaurant onboarding and approval

- `POST /restaurant-applications` requires a database-backed customer profile. FastAPI derives the applicant from the verified profile, creates a pending restaurant, derives its slug from the submitted name, and creates the applicant's owner membership in the same SQLAlchemy transaction. The client cannot choose a status, owner, user ID, or membership role.
- `GET /restaurant-applications/mine` returns only restaurants where the authenticated profile has owner membership.
- `GET /admin/restaurant-applications?status=pending`, `POST /admin/restaurant-applications/{restaurant_id}/approve`, and `POST /admin/restaurant-applications/{restaurant_id}/reject` require a database-backed admin profile. Decisions are conditional on the application still being pending; stale or repeated decisions return a conflict.
- Profile roles remain `customer` and `admin`; `owner`, `manager`, and `staff` are restaurant membership roles. Restaurant owners do not receive a new profile role.
- The frontend's role guard is only a navigation aid. FastAPI remains the authorization boundary. Restaurant applications include `vendor_type` (`shop`, `restaurant`, `street_food`) via `0014_vendor_types`, and approving an application runs `seed_vendor_catalog` idempotently within the approval transaction.

### Admin provisioning

There is no public admin signup or role-promotion endpoint. An authorized database operator must verify the intended Supabase Auth user out of band, verify the corresponding profile, and promote only that verified UUID using a controlled, auditable database operation. For example, in the restricted Supabase SQL Editor:

```sql
UPDATE public.profiles
SET role = 'admin'
WHERE id = '<VERIFIED_AUTH_USER_UUID>'::uuid
  AND role = 'customer';
```

Confirm exactly one row was updated. Stop and investigate if no row or more than one row is reported; do not use user-editable metadata to grant roles. Do not run this operation automatically or expose database credentials to the frontend.

## Payments

Razorpay is the customer payment provider. Vendor earnings are tracked in the append-only ledger and paid manually by an admin through UPI or bank transfer; the admin records the UTR/RRN reference. Razorpay Route and automatic vendor transfers are explicitly out of scope.

Phase 3D-1 creates orders with `payment_status=pending` and `order_status=pending_acceptance`; neither means payment succeeded or a restaurant accepted the order. Phase 3D-2B creates Razorpay orders from FastAPI and opens Razorpay Checkout in the browser using only the public key ID. The backend secret is never returned to the frontend. The backend verifies the Checkout signature and independently fetches the payment from Razorpay before updating payment state.

Only a provider-confirmed `captured` payment with a valid Checkout signature, matching Razorpay order ID, amount, and INR currency can mark an order payment successful. A validly signed webhook `payment.captured` event can also confirm payment after validating its provider identifiers, amount, currency, order eligibility, and attempt state. Payment, order payment status, and a fixed 5% commission-ledger entry are committed atomically. A unique ledger reference to the payment prevents duplicate commission posting. Fulfilment status remains separate: the order remains `pending_acceptance` after payment and must not be presented as accepted.

An order is eligible for checkout for ten minutes from its original creation time. Failed attempts can be retried with a new payment-attempt idempotency key before expiry. Ambiguous provider outcomes are persisted and must not trigger an automatic duplicate provider request. Captures that arrive after expiry, with mismatched details, or through an ineligible/competing attempt are marked for reconciliation and are not fulfilled automatically. Razorpay webhooks use the separately configured `RAZORPAY_WEBHOOK_SECRET`, HMAC verification over the raw body, and a unique provider event ID plus payload hash for durable idempotency. Only `payment.authorized`, `payment.failed`, and `payment.captured` affect payment attempts; unsupported events are recorded as ignored. Raw webhook bodies are not persisted.

Automatic capture must be enabled in the Razorpay account dashboard before this flow can mark payments captured. Migrations `0004_payment_attempt_safety` and `0005_razorpay_webhook_events` must be applied on any target environment before deploying checkout and webhook endpoints. Automated verification exercises mocked Razorpay HTTP transport; no real payment or settlement payout has been initiated.

## Observability

The API uses structured application logging configured at process start. `GET /health` is a liveness check and does not imply database connectivity.

## Restaurant operations and menu management

- `GET /restaurants/mine` returns the authenticated profile's restaurant ID, name, status, and membership role. A selected restaurant ID is only a resource selector; each operation independently checks membership against the verified profile.
- Operational profile and menu endpoints require a database-backed profile, a matching restaurant membership, and `approved` restaurant status. Pending, rejected, and suspended restaurant members can still use the Phase 3A application-status endpoint but cannot access operational data.
- Owners can update restaurant name, description, address, and phone. Managers can update description, address, and phone but not name or slug. Staff cannot update the profile. The slug is stable if the owner changes the display name. Logo upload and logo URL updates are not implemented.
- Owners and managers can fully manage categories and menu items. Staff can list the management menu and change availability only. Customers and admins receive no implicit management access; an admin must also have explicit restaurant membership.
- `GET /restaurants/{restaurant_id}` and `PATCH /restaurants/{restaurant_id}` provide profile access and updates.
- `GET|POST /restaurants/{restaurant_id}/menu/categories`, `PATCH|DELETE /restaurants/{restaurant_id}/menu/categories/{category_id}` provide category management. Inactive categories remain visible to members. Deleting a category with referenced items returns a conflict; deactivate it or reassign/uncategorize items first.
- `GET|POST /restaurants/{restaurant_id}/menu/items`, `PATCH|DELETE /restaurants/{restaurant_id}/menu/items/{item_id}`, and `PATCH /restaurants/{restaurant_id}/menu/items/{item_id}/availability` provide menu management. Items use Decimal/Numeric prices and the database composite foreign key remains the final category ownership check. Deleting an item preserves order-item snapshots through the existing `SET NULL` relationship.
- `GET /restaurants/{restaurant_id}/orders` and `GET /restaurants/{restaurant_id}/orders/{order_id}` expose only orders with successful order payment state and a matching successful captured payment attempt, including `order_location_type`, `customer_location`, and non-secret pickup verification timestamps (`pickup_expires_at`, `pickup_redeemed_at`, `pickup_locked_until`), without customer phone numbers or pickup codes.
- `POST /restaurants/{restaurant_id}/orders/{order_id}/accept`, `POST /restaurants/{restaurant_id}/orders/{order_id}/preparing`, `POST /restaurants/{restaurant_id}/orders/{order_id}/ready`, `POST /restaurants/{restaurant_id}/orders/{order_id}/reject`, and `POST /restaurants/{restaurant_id}/orders/{order_id}/verify-pickup` provide the order fulfilment and pickup-verification actions to approved `owner`, `manager`, and `staff` members. Ready accepts either `accepted` or `preparing` as its previous state and atomically creates the order's `PickupVerification` record; rejection is limited to `pending_acceptance` and uses the existing full-refund lifecycle.
- `POST /restaurants/{restaurant_id}/orders/{order_id}/reissue-pickup-code` is restricted to approved `owner` and `manager` roles (`staff` receives `403`) while the order remains unredeemed and `ready_for_pickup`. Reissuance replaces `code_hash` and `code_ciphertext` with a distinct CSPRNG four-digit code (immediately invalidating the prior code), resets `failed_attempts`/`disabled_at` for the replacement code only, enforces per-order rate limits, and appends an immutable `PickupVerificationEvent` (`pickup_verification_events`) audit row without changing `order_status` or `payment_status`.
- Restaurant roles are enforced by FastAPI dependencies and route-specific permission checks. Frontend permission checks only shape the interface and do not authorize API access. Phase E extends the existing `pickup_verifications` table and adds `pickup_verification_events` audit logging through migration `0009_pickup_verification_security` (no duplicate `PickupVerification` model is created).

Restaurant order transitions lock and update the order and record the acting member in `order_status_history` atomically. Transitioning to `ready_for_pickup` generates a CSPRNG four-digit code, hashes it with domain-separated HMAC-SHA256 (`code_hash`) and encrypts it with Fernet AEAD (`code_ciphertext`) derived from `PICKUP_CODE_SECRET` (failing closed in production when unset; non-production development fallback only when `APP_ENV != "production"`). Codes default to a 24-hour expiry (`PICKUP_CODE_EXPIRY_HOURS`), enforce a cumulative 5-attempt failure limit (`PICKUP_CODE_MAX_ATTEMPTS`) that permanently disables that code (`disabled_at`) until an owner or manager reissues a replacement code (elapsed time never resets `failed_attempts`), and require row-level `FOR UPDATE` locking on `orders` then `pickup_verifications` during `verify-pickup` and `reissue-pickup-code`. Normal completion uses `verify-pickup`. The approved `complete-without-otp` exception is available to owner/manager/staff members only, requires a reason, applies a per-actor/restaurant/IP rate limit, and records an immutable audit row; it does not fabricate OTP redemption. Payment state remains separate, and restaurant endpoints do not modify payment or commission-ledger state directly.

- Database concurrency & performance: Order transition and pickup-verification transactions acquire row locks in strict `orders` -> `pickup_verifications` order, retry only transient PostgreSQL SQLSTATE `40P01` (deadlock) and `40001` (serialization failure) errors up to 3 times after full `db.rollback()`, avoid external network I/O while holding DB locks, eager-load order relations (`selectinload`) without N+1 queries, enforce bounded list pagination (`limit` default 50, max 100), and index `orders(restaurant_id, payment_status, created_at)` and `payments(order_id, status)`.
- Security & caching controls: Sensitive customer/restaurant order, pickup-code, `/auth/me`, and payment responses return `Cache-Control: no-store, private` and `Pragma: no-cache`; the PWA service worker excludes `/api/` from navigation fallback and disables runtime API caching; API middleware enforces baseline security headers and a `1 MiB` default `MAX_REQUEST_BODY_BYTES` limit; in-memory sliding-window rate limits guard pickup-code reads and `verify-pickup` per worker process alongside durable PostgreSQL per-order attempt lockouts.

## Public restaurant discovery and menu browsing

- `GET /public/restaurants` is anonymous and returns only approved vendors, supporting optional `?vendor_type=` filtering (`shop`, `restaurant`, `street_food`) and deterministic case-insensitive name/slug ordering. Its allowlisted response (`name`, `slug`, `vendor_type`, `description`, `address`, `logo_url`) omits IDs, phone numbers, status, timestamps, memberships, and moderation data.
- `GET /public/restaurants/{slug}` is anonymous and returns 404 for unknown or non-approved vendors. By default (`include_unavailable=false`), it returns only active categories and available (`is_available=True`) items; passing `?include_unavailable=true` retains unavailable items with `is_available=false` while still omitting items assigned to inactive categories.
- Public endpoints query PostgreSQL through FastAPI and have no dependency on Supabase Auth or restaurant membership. Public response schemas are separate from management schemas, and menu prices remain Decimal values.
- `/` provides public approved-vendor discovery with vendor-type tabs and `/r/{slug}` provides read-only public menu browsing. These routes do not expose management controls. Vendor management remains behind `/restaurants` and FastAPI membership/status/role checks.

### Public Menu & Checkout Inventory Validation

- **Menu visibility vs. purchase gating**: `/r/{slug}` queries `GET /public/restaurants/{slug}?include_unavailable=true` so customers immediately see unavailable items badged as **Out of Stock** with disabled **Add to cart** buttons. Unactivated auto-seeded vendor products start with `is_available=False` (within active categories `is_active=True`) until explicitly activated by an authorized `owner`, `manager`, or `staff` member.
- **UX-only frontend guards**: Disabled `Add to cart` controls on `/r/{slug}` and the `staleTime: 0`, `cache: 'no-store'` menu re-fetch on `/cart` prevent accidental stale additions in the browser, but frontend state is **never** trusted as an inventory or pricing security boundary.
- **Authoritative FastAPI validation**: During `POST /orders`, FastAPI resolves the approved restaurant, acquires PostgreSQL row locks on the restaurant and requested `MenuItem` / `MenuCategory` rows, verifies ownership, `is_active=True` category status, and `is_available=True`, recomputes Decimal prices/totals/5% commission server-side, and rejects any unavailable item or inactive category with **HTTP 409 Conflict**.

## Customer cart and order foundation

- The frontend provides `/cart` and interactive menu quantity controls on public menus (`ADD` button transitioning to a centered `− qty +` stepper, `1–20` frontend per-item cap on `frontend/src/stores/cart-store.ts` while backend `POST /orders` retains its `1–99` validation limit, `StickyCartBar` bottom summary bar displaying an estimated subtotal only when every cart item resolves to an available live TanStack Query price and otherwise showing a clear unverified price notice, and `ItemThumbnail` 80×80 square skeleton + 6-category SVG fallbacks). Zustand (`bitelane-customer-cart`, persist `version: 6` with persisted entry sanitization) stores only the restaurant slug, menu-item UUIDs, integer quantities, editable pickup draft, and checkout/previous-order references (`orderLocationType`, `customerLocation`, `specialInstructions`, idempotency keys/IDs). It does not persist or trust prices. Cart items are limited to one restaurant; replacing a cart requires confirmation. Displayed prices come from the public menu and are estimates until server validation. Async checkout steps re-check operation ID, bound order/payment keys, and cart snapshot fingerprints across every `await` (`createOrder`, `fetchPaymentAttempt`, `startPaymentAttempt`, `loadRazorpayCheckout`) so cart/location edits never attach stale IDs or open Razorpay for an old order.
- Database & API privacy boundary (verified read-only against production PostgreSQL `dzrnmzouodvgwxeqcmzd`): Public business tables have `relrowsecurity = true` (`0019_public_api_rls_hardening`, `0022_vendor_earnings_and_payouts`) with `PUBLIC`/`anon`/`authenticated` Data API privileges revoked and only the minimal three `public` `SELECT` policies (`profiles` self-read, `restaurants` approved metadata, `restaurant_members` own-membership read) with zero `INSERT`/`UPDATE`/`DELETE`/`ALL` client policies. Separately, private Realtime Broadcast `SELECT` policies on `realtime.messages` (`bitelane_realtime_customer_select`, `bitelane_realtime_restaurant_select`, `bitelane_realtime_menu_select`) govern Broadcast channel subscriptions only and do **not** grant broad PostgREST Data API access to `public.*` business tables. FastAPI connects via `DATABASE_URL` as the table owner/pooler role (bypassing RLS), making FastAPI JWT authentication, `get_customer_profile`, and explicit SQL filters (`Order.customer_id == customer_id`) the authoritative tenant-isolation boundary across `/orders/mine`, `/orders/{order_id}`, `/orders/{order_id}/pickup-code`, and `/orders/{order_id}/payments/*`.
- Guests may browse and build a cart; `/cart` requires signing in with Google OAuth and a completed customer profile before creating an order (`POST /orders`), confirming mandatory per-order `campus` or `outside` pickup location details, and opening Razorpay Checkout. Cart items, pickup location, and special instructions remain freely editable even after an order/payment attempt starts: any edit detaches prior order/payment bindings (`previousOrder`) so the already-created order's server snapshot stays immutable and the edited cart uses a fresh order & idempotency key, while unmodified retries reuse the existing order and payment recovery state.
- `POST /orders` requires `get_customer_profile`. The request accepts only `restaurant_slug`, a non-empty list of `{menu_item_id, quantity}`, required `order_location_type` (`campus` or `outside`), required trimmed `customer_location` (1–500 characters), optional `special_instructions`, and a required `Idempotency-Key` header. Quantity is 1–99 per item, duplicate item IDs are rejected, and instructions are limited to 1,000 characters. Client-supplied identity, restaurant ID, prices, totals, status, and payment status are forbidden. Both `order_location_type` and `customer_location` store an order snapshot and are pickup-only (BiteLane introduces no delivery service); historical orders created prior to `0008_order_location` may have `NULL` location fields.
- The API resolves only approved restaurants, locks the restaurant and requested menu rows while validating them, and checks restaurant ownership, item availability, and active category status. It recalculates item snapshots and amounts with `Decimal`, then commits the order, order items, and initial status-history record atomically. Approved status is the existing operational-state signal; there is no separate restaurant operating flag.
- BiteLane charges a fixed 5% commission (`Decimal("0.05")`) on the food subtotal. It is rounded to two decimals using `ROUND_HALF_UP`; restaurant share is subtotal minus commission, and customer total remains the subtotal. The rate is a code constant, not an environment or administrator setting. No tax or gateway fee is introduced. No commission ledger entry is created before verified payment.
- Order idempotency is scoped to the customer through a database unique constraint on `(customer_id, idempotency_key)`. The request's canonical effective payload is stored as a SHA-256 hash: item order is ignored, `order_location_type` and trimmed `customer_location` are included in the hash, and blank instructions normalize to null. A retry with the same key and payload returns the existing order; changing items, location type, location, or instructions with a used key returns HTTP 409. PostgreSQL row locks also serialize menu/restaurant revalidation. Existing pre-migration orders may have null idempotency or location fields; new API-created orders always have both.
- `GET /orders/mine`, `GET /orders/{order_id}`, `GET /restaurants/{restaurant_id}/orders`, and `GET /restaurants/{restaurant_id}/orders/{order_id}` return `order_location_type` and `customer_location` alongside order details without exposing customer mobile numbers. Customer order responses and `GET /orders/{order_id}/pickup-code` expose the active decrypted four-digit `pickup_code` only to the owning customer while the order is `ready_for_pickup` and unexpired; other customers' orders return 404. Restaurant responses never return `pickup_code`, `code_hash`, or `code_ciphertext`.
- Phase E adds customer order tracking (`/orders`, `/orders/:orderId`), restaurant order operations and pickup verification (`/restaurants/:restaurantId/orders`), and the four-digit pickup-code lifecycle.

## Phase F automatic cancellation and durable refund worker

- **Verified payment timestamp (`orders.paid_at`)**: Both checkout verification (`POST /orders/{order_id}/payments/{payment_id}/verify`) and signed `payment.captured` webhooks set `Order.paid_at` once in UTC inside the same atomic transaction that sets `PaymentStatus.SUCCESS`, `Order.payment_status=success`, and the `CommissionLedger` commission row. Duplicate verification calls, duplicate webhooks, authorized/failed/expired/mismatched/late captures never set or overwrite `paid_at`. Historical pre-`0010` orders keep `paid_at=NULL` (no fabricated timestamp) and are excluded from automated timeout cancellation.
- **Configurable acceptance window (`ORDER_ACCEPTANCE_TIMEOUT_SECONDS`, default `300`)**: `acceptance_deadline_at = paid_at + ORDER_ACCEPTANCE_TIMEOUT_SECONDS` is derived server-side and exposed on customer and restaurant order APIs. `POST /restaurants/{restaurant_id}/orders/{order_id}/accept` enforces `now < acceptance_deadline_at` under the `Order` `FOR UPDATE` lock and rejects late acceptance with HTTP 409 even if the worker has not yet polled the order.
- **Standalone worker (`python -m app.worker`)**: Runs independently of the FastAPI web process with PostgreSQL-backed due polling (`ix_orders_auto_cancel_due`, `ix_refunds_pending_due`), `FOR UPDATE SKIP LOCKED`, short transactions, and consistent lock ordering (`Order -> Payment (by id) -> Refund -> CommissionLedger`). Multiple worker instances are safe to run concurrently because `SKIP LOCKED`, `uq_refunds_payment_id`, lease tokens/expiries (`lease_token`, `lease_expires_at`), and `uq_commission_ledger_refund_id` coordinate work across workers without double-cancelling orders or duplicating commission reversals.
- **Durable refund state machine & crash recovery**: Overdue `pending_acceptance` orders transition atomically to `OrderStatus.CANCELLED` and enqueue a system-initiated `Refund` (`source='auto_cancel_timeout'`, `initiated_by=NULL`) before any Razorpay network request. Invalid financial states (missing commission or captured-payment mismatch) set `Order.payment_status='reconciliation_required'` with `reconciliation_reason` and omit fake refunds. Refund workers claim a lease before calling Razorpay outside DB locks, reuse the persisted `provider_idempotency_key` across retries (`attempt_count`, bounded exponential backoff + jitter via `next_attempt_at`), move exhausted retries (`REFUND_RETRY_MAX_ATTEMPTS`) to `reconciliation_required`, mark definite rejections `failed` without blind retries, and yield cleanly to `refund.processed` webhooks so late worker responses cannot overwrite finalized refunds.
- **Webhook & late capture guarantees**: Captures arriving after order cancellation (`cancelled`) or expiry (`expired`) stay in `late_captured` / `reconciliation_required` and never restore fulfilment. `finalize_processed_refund` supports both `rejected` and `cancelled` orders and reverses commission once only after provider-confirmed `processed` status.

## Phase G realtime updates and push notifications

- **Transactional notification outbox (`notification_outbox`, `notification_deliveries`)**: `order.paid` is recorded inside the atomic verified-payment transactions in `POST /orders/{order_id}/payments/{payment_id}/verify` and signed `payment.captured` webhooks (never for `payment.authorized`, `payment.failed`, expired, or late-captured orders). `order.ready_for_pickup` is recorded inside the atomic transition to `ready_for_pickup` in `POST /restaurants/{restaurant_id}/orders/{order_id}/ready`. Stable `dedup_key` uniqueness prevents duplicate event creation when verification and webhooks race. Payloads contain only minimal non-sensitive identifiers (`event_id`, `event_type`, `order_id`, `order_number`, `restaurant_id`, `order_status`, timestamps) and never expose pickup codes, phone numbers, or customer addresses.
- **Private Realtime channels & RLS authorization (`0011_phase_g_notifications`)**: Clients subscribe only with `private: true` on `restaurant:<restaurant_id>` (single active approved restaurant on `RestaurantOrdersPage`) and `customer:<user_id>` (`CustomerOrdersPage`), keeping Supabase Realtime JWT auth synchronized via `setAuth`. Migration `0011_phase_g_notifications` conditionally configures `SELECT`-only RLS policies on `realtime.messages` when Supabase's `realtime.messages`, `realtime.topic()`, and `auth.uid()` exist (matching approved `owner`/`manager`/`staff` memberships or matching customer ownership), with zero client `INSERT` policies so clients cannot broadcast spoofed events. Tables `push_subscriptions`, `notification_outbox`, and `notification_deliveries` also enable PostgreSQL RLS with no permissive client policies.
- **Encrypted push subscriptions (`push_subscriptions` & `/push/*`)**: Authenticated endpoints (`GET /push/status`, `POST /push/subscriptions`, `DELETE /push/subscriptions`, all returning `Cache-Control: no-store, private` and `Pragma: no-cache`) store browser push endpoints and ECDH keys (`p256dh`, `auth`) encrypted with Fernet AEAD and hashed with HMAC-SHA256 derived solely from the dedicated `PUSH_SUBSCRIPTION_ENCRYPTION_KEY` (never `PICKUP_CODE_SECRET`; fails closed in production when unset or reused). Registration enforces strict HTTPS public-domain SSRF validation, single-resolution DNS public-IP connection pinning (blocking DNS rebinding, redirects, ambient proxy env vars, IP literals, loopback/link-local/private/CGNAT ranges, embedded credentials, non-443 ports, and non-allowlisted push relays via `PUSH_ALLOWED_HOST_PATTERNS`), enforces per-user limits and sliding-window rate limits, and reassigns shared-browser endpoints away from prior users (`reassigned_to_user`). Sign-out best-effort revokes the current device subscription before clearing the local auth session.
- **Isolated worker dispatch (`app.worker`)**: After executing Phase F auto-cancellations and refunds first in every tick, `app.worker` claims due configured `notification_deliveries` using `FOR UPDATE SKIP LOCKED` and short-lived lease tokens (`notification_lease_seconds`), rechecks current order status and approved restaurant membership to suppress stale events as `obsolete` before any network call, commits leases before dispatching outside DB locks via Supabase Realtime Broadcast HTTP (`private: true`, `trust_env=False`) and `pywebpush` over pinned-IP TLS connections with zero redirects, enforces lease-token checks on outcome writes, deactivates `404`/`410` push endpoints (`subscription_gone`), retries transient `429`/`5xx`/network failures with bounded exponential backoff and jitter up to `notification_retry_max_attempts`, moves permanent failures to `dead_letter`, and prunes old terminal outbox/delivery/revoked-subscription rows (`NOTIFICATION_RETENTION_DAYS`, `PUSH_REVOKED_RETENTION_DAYS`).
- **PWA service worker, repeating restaurant alert & opt-in UX**: `vite-plugin-pwa` uses `injectManifest` with `frontend/src/sw.ts`, retaining Workbox app-shell precaching, excluding `/api/` from navigation fallback, disabling runtime API caching, handling `push` notifications with `tag` deduplication, and sanitizing `notificationclick` targets strictly to same-origin internal BiteLane routes. `RestaurantOrdersPage` pairs Realtime invalidation with a repeating Web Audio kitchen chime while `pending_acceptance` orders remain (respecting autoplay gesture unlocking, persisted `Mute sound` toggle, `prefers-reduced-motion`, and an honest notice that background audio stops when a tab is closed unless push notifications are enabled), while `PushNotificationSettings` provides explicit click-only permission opt-in and iOS Home Screen installation instructions.

## Phase H performance, caching, and mobile UX

- **Scoped TanStack Query caching & request hygiene (`frontend/src/app/query-client.ts`, `frontend/src/lib/api.ts`)**: Public restaurant discovery (`LandingPage`, `PublicRestaurantPage`) uses a 4-minute `staleTime` (`PUBLIC_DISCOVERY_STALE_TIME_MS`) paired with short server headers (`Cache-Control: public, max-age=30, stale-while-revalidate=180`), while `CartPage` menu verification, active order tracking (`CustomerOrdersPage`), payment attempts, and kitchen queues (`RestaurantOrdersPage`) preserve `staleTime: 0` with explicit `cache: 'no-store'` fetch behavior on cart menu checks and `Cache-Control: no-store, private` headers on all authenticated reads (`restaurants`, `restaurant_applications`, `admin_restaurant_applications`, `restaurant_menu`, `orders`, `payments`, `push_subscriptions`). All active GET queries forward `AbortSignal` into `fetch`, authenticated query keys are scoped by `session?.user.id`, and `AuthProvider` calls `queryClient.clear()` whenever the signed-in user changes or signs out.
- **Safe Service Worker caching boundaries (`frontend/src/sw.ts`, `frontend/src/lib/sw-logic.ts`)**: `frontend/src/sw.ts` retains Workbox app-shell precaching (`NavigationRoute` excluding `/api/`), enforces explicit `NetworkOnly` for sensitive endpoints (`/api`, `/auth`, `/orders`, `/payments`, `/refunds`, `/webhooks`, `/push`, `/restaurants`, `/restaurant-applications`, `/admin`, `/rest/v1`, `/realtime/v1`), non-GET methods, and any `Authorization`-bearing request, and applies `StaleWhileRevalidate` (`bitelane-public-images-v1`, 60-entry / 7-day cap) strictly to public unauthenticated images (`logo_url`, menu `image_url`).
- **Route code splitting, mobile UX & safe optimistic mutations**: `frontend/src/app/router.tsx` splits secondary and role dashboards via `React.lazy` + `Suspense` and `frontend/vite.config.ts` separates vendor chunks (`vendor-react`, `vendor-supabase`, `vendor-query`, `vendor-forms`), shrinking the initial entry script from `661.34 kB` (`184.45 kB` gzip) to `54.93 kB` (`16.07 kB` gzip). `AppShell` renders a live online/offline banner (`useOnlineStatus`), pages use layout-matched reduced-motion skeletons (`Skeleton.tsx`), `SiteHeader` and `Button` enforce mobile-friendly 44 px minimum touch targets, `AccountPage` and `AdminRestaurantApplicationsPage` run on TanStack Query with retry/status filtering, and safe optimistic updates with error rollback & server reconciliation are restricted strictly to menu item availability (`RestaurantManagementPage`) and kitchen `accept` / `preparing` transitions (`RestaurantOrdersPage`).
- **Backend query efficiency & bounded pagination (`backend/app/api/`)**: `orders.py` loads `Order.restaurant` via `joinedload` inside the main `SELECT` instead of an extra `selectinload` round-trip, and `/public/restaurants` (`limit` default `100`, max `200`) and `/admin/restaurant-applications` (`limit` default `50`, max `100`) expose deterministic bounded `limit`/`offset` pagination.

## Phase I role-based workspaces and routes

- **Role-aware navigation (`frontend/src/components/layout/SiteHeader.tsx`, `frontend/src/hooks/useCurrentProfile.ts`)**: Navigation is driven solely by FastAPI `GET /auth/me` (`role`, `has_restaurant_access`), never Supabase user metadata. While the authoritative profile is pending, navigation renders safe skeletons without flashing privileged controls. Multi-role `customer` + approved `RestaurantMember` users receive both customer discovery/orders links and a dedicated Restaurant Workspace bar; `admin` users receive the 7-section Admin Workspace navigation without customer cart clutter.
- **Route authorization (`frontend/src/app/router.tsx`, `frontend/src/auth/ProtectedRoute.tsx`)**:
  - Public: `/`, `/r/:slug`, `/cart`, `/login`, `/signup`, `/auth/callback`
  - Customer (`allowedRole="customer"`): `/complete-profile` (`requireCompleteProfile={false}`), `/orders`, `/orders/:orderId`, `/partner/apply`, `/restaurants/apply`, `/restaurants`
  - Restaurant operator (`allowedRole="customer"`, `requireRestaurantAccess`): `/restaurants/:restaurantId`, `/restaurants/:restaurantId/orders`
  - Admin (`allowedRole="admin"`): `/admin`, `/admin/restaurant-applications`, `/admin/restaurants`, `/admin/orders`, `/admin/refunds`, `/admin/customers`, `/admin/audit`
  - Shared authenticated profile: `/app`
- **Restaurant dashboard API (`GET /restaurants/mine/summary`)**: Returns per-membership status/role alongside SQL `GROUP BY` order counts (filtered by `paid_restaurant_order_clause` in `backend/app/api/order_filters.py` so unpaid orders never appear) and available/total menu item counts in O(1) bounded queries without N+1 calls.
- **Admin workspace APIs (`backend/app/api/admin.py`)**: All routes require `get_admin_profile`, emit `Cache-Control: no-store, private`, enforce bounded pagination (`limit <= 100`), and redact customer street addresses, phone numbers, raw webhook payloads, and pickup codes/ciphertexts:
  - `GET /admin/overview` — aggregated restaurant, customer, order, payment, refund, and `CommissionLedger` totals plus honest settlement/audit capability flags (`razorpay_route_configured: false`).
  - `GET /admin/restaurants`, `POST /admin/restaurants/{restaurant_id}/suspend`, `POST /admin/restaurants/{restaurant_id}/reactivate` — searchable kitchen directory with member/order/menu counts and atomic conditional status transitions (`approved` <-> `suspended`).
  - `GET /admin/orders` — searchable, filterable orders paired with latest redacted payment/refund records and server-evaluated `refund_eligibility` (`initiate`, `retry`, or `none` with an explicit reason); manual refund initiation (`POST /admin/orders/{order_id}/refund`) and retry (`POST /admin/refunds/{refund_id}/retry`, `GET /admin/refunds/{refund_id}`) emit `Cache-Control: no-store, private` and preserve full payment/commission invariants.
  - `GET /admin/refunds-and-commissions` — refunds queue with `updated_at`, `retry_eligible`, `retry_ineligible_reason`, and `reconciliation_required` flags alongside `CommissionLedger` entries.
  - `GET /admin/customers` — privacy-safe customer profile list with completion/disabled status and order counts.
  - `GET /admin/audit` — persisted audit stream combining immutable `AdminAuditLog` records (written transactionally for application approvals/rejections, restaurant suspensions/reactivations, manual refund initiations, and refund retries from migration `0013_admin_audit_logs` onward) with `OrderStatusHistory`, `PickupVerificationEvent`, and `RazorpayWebhookEvent`, filtered by category, action type, target type, actor, date range, and search with bounded offset pagination and an explicit pre-`0013` historical coverage notice.

## Implementation History Summary (Phases 3A–M)

Phases 3A–3D established restaurant onboarding and admin moderation (`3A`), member-scoped menu/profile operations (`3B`), public discovery (`3C`), one-kitchen pickup order creation with 5% commission (`3D-1`), Razorpay verification and signed webhooks (`3D-2B`/`3D-2C`), refund lifecycle (`3D-2D`), and paid restaurant order acceptance/preparation/ready transitions (`3D-3A`). Subsequent phases delivered verified phone columns (`0007`), per-order pickup location snapshots (`0008`), four-digit pickup verification (`0009` / Phase E, `0016` / Phase K), automatic 5-minute timeout cancellation and durable refund worker (`0010` / Phase F), private Realtime + Web Push (`0011` / Phase G, `0017`), Google OAuth-only onboarding (`0012`), caching/PWA/mobile UX (Phase H), role-aware workspaces and admin audit logging (`0013` / Phase I), vendor-type catalog seeding (`0014`, `0018`), end-to-end order journey verification (Phase J), security/lifecycle hardening (`0015`, `0019`–`0021`), and Phase M vendor earnings ledger & manual payouts (`0022`–`0024`). Automated Razorpay Route payouts and live delivery services remain outside current implemented scope.
