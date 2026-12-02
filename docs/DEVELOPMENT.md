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

## Backend

```powershell
cd backend
copy .env.example .env
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
uvicorn app.main:app --reload --host 127.0.0.1 --port 8000
```

- Health check: `GET http://127.0.0.1:8000/health`
- OpenAPI (non-production): `http://127.0.0.1:8000/docs`

Tests:

```powershell
cd backend
.\.venv\Scripts\Activate.ps1
pytest
```

## Database

`DATABASE_URL` uses SQLAlchemy 2 with psycopg 3:

```
postgresql+psycopg://USER:PASSWORD@HOST:5432/postgres
```

Set `DATABASE_URL` for profile-backed auth, restaurant application, and authorization endpoints. The API can still start and serve `/health` without it. `0001_phase_2a_database_schema` and `0002_auth_profile` define the existing schema; the project reports these migrations applied to the development Supabase database. Phase 3A required no migration. This implementation did not connect to or independently verify the live database. Check the target database revision with `alembic current` before any database operation; do not reapply migrations that are already recorded.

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

## Public restaurant discovery and menus

The customer browsing endpoints do not require a Supabase session or an `Authorization` header:

- `GET /public/restaurants` — approved restaurant cards only.
- `GET /public/restaurants/{slug}` — approved restaurant details and its public menu.

The API filters restaurant status in SQL. Detail responses include active categories and only available items. Items in inactive categories are omitted, and available uncategorized items are returned separately. Public responses intentionally omit phone numbers, IDs for restaurants/categories, membership data, moderation details, and internal timestamps. Menu prices remain decimal strings in the JSON representation.

The frontend homepage (`/`) loads the public restaurant list; `/r/{slug}` is a read-only menu page. These routes use anonymous public API functions. Protected restaurant-management endpoints continue to use the authenticated API helper and remain membership-, status-, and role-checked by FastAPI. No customer discovery or menu call is made directly to Supabase.

No schema or migration change is required. The browsing phase does not include cart, orders, checkout, payment processing, or delivery.

Run the backend and frontend checks locally:

```powershell
cd backend
.\.venv\Scripts\python.exe -m pytest
cd ..\frontend
npm run lint
npm run build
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

## Phase 3C limits

Restaurant application submission, owner status viewing, admin approval/rejection, restaurant profile operations, menu management, and anonymous approved-restaurant browsing are implemented. Cart, orders, checkout, payments, settlements, refunds, suspension, and delivery remain out of scope. Supabase Auth remains the identity provider; FastAPI is the business-logic and authorization authority.
