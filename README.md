# BiteLane

Campus food marketplace. One web app, three roles — customer, restaurant, and admin — with FastAPI as the business-logic authority and PostgreSQL as the source of truth.

Implemented through Phase J: Google OAuth customer authentication, vendor-type onboarding (`shop`, `restaurant`, `street_food`) with idempotent catalog auto-seeding, admin moderation, public discovery, one-kitchen cart and checkout, Razorpay payment verification and webhooks, four-digit pickup verification, automatic 5-minute timeout cancellation/refunds, private Realtime + Web Push updates, Phase H performance/caching hardening, and role-aware customer, restaurant, and admin workspaces.

> **Staging / external setup note:** Live Razorpay Route settlements/payouts are not yet configured (recorded commission/reversal ledgers only). Pending Supabase/PostgreSQL Alembic migrations through `0014_vendor_types` plus staging Razorpay Test Mode checkout, push, and webhook verification must be completed before production traffic.

## Quick start

Frontend:

```powershell
cd frontend
copy .env.example .env
npm install
npm run dev
```

Backend:

```powershell
cd backend
copy .env.example .env
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
uvicorn app.main:app --reload --host 127.0.0.1 --port 8000
```

Background cancellation and refund worker (separate process):

```powershell
cd backend
.\.venv\Scripts\Activate.ps1
python -m app.worker
```

Health check: `http://127.0.0.1:8000/health`

## Documentation

- [Product requirements](docs/PRD.md)
- [Architecture](docs/ARCHITECTURE.md)
- [Local development](docs/DEVELOPMENT.md)
- [Changelog](CHANGELOG.md)
- [Roadmap](ROADMAP.md)

## Stack

Frontend: React, TypeScript, Vite, Tailwind CSS, React Router, TanStack Query, React Hook Form, Zod, Zustand, Lucide React, Vite PWA.

Backend: Python 3.10, FastAPI, SQLAlchemy 2, Pydantic, Alembic, PostgreSQL, Pytest.

Infrastructure targets: Supabase (Auth, PostgreSQL, Storage, Realtime), Vercel (frontend), managed Python hosting (backend), Razorpay / Razorpay Route (payments, later phase).
