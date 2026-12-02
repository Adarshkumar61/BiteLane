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

Set `DATABASE_URL` for profile-backed auth and authorization endpoints. The API can still start and serve `/health` without it. Phase 2A adds `0001_phase_2a_database_schema`; Phase 2B adds `0002_auth_profile`. Both migrations are review-only and must not be run against Supabase until explicitly approved.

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

## Phase 2B limits

Authentication and profile provisioning are implemented, but do not implement dashboards, restaurant/menu/order APIs, payment processing, settlements, or refunds until a later phase is approved. Supabase Auth remains the identity provider; FastAPI is the business-logic and authorization authority.
