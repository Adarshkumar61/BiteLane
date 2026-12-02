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

`VITE_API_BASE_URL` defaults in `.env.example` to `http://localhost:8000`. The landing page still renders if the API is not running.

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

Leave it empty until Supabase PostgreSQL is provisioned. Phase 2A adds `0001_phase_2a_database_schema`, but it is intentionally unapplied pending schema review and explicit approval. Do not run migrations against Supabase yet.

```powershell
cd backend
.\.venv\Scripts\Activate.ps1
alembic current
```

That command requires a real `DATABASE_URL`. Run local backend tests without production credentials using `pytest`.

## CORS

`CORS_ORIGINS` is a comma-separated list. Local default:

```
http://localhost:5173,http://127.0.0.1:5173
```

## Secrets

Do not put `SUPABASE_SERVICE_ROLE_KEY`, `RAZORPAY_KEY_SECRET`, or `RAZORPAY_WEBHOOK_SECRET` in any `VITE_` variable or frontend source file.

## Phase 2A limits

The initial business schema is implemented, but do not implement authentication endpoints, frontend features, payment processing, settlements, or refunds until the next phase is approved. Supabase Auth remains the identity provider; FastAPI is the business-logic and authorization authority.
