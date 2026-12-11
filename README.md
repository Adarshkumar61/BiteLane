# BiteLane

Campus food marketplace. One web app, three roles — customer, restaurant, and admin — with FastAPI as the business-logic authority and PostgreSQL as the source of truth.

Implemented through Phase I: Google OAuth customer authentication, restaurant onboarding and admin moderation, public discovery, one-kitchen cart and checkout, Razorpay payment verification and webhooks, four-digit pickup verification, automatic 5-minute timeout cancellation/refunds, private Realtime + Web Push updates, Phase H performance/caching hardening, and role-aware customer, restaurant, and admin workspaces.

> **Staging / external setup note:** Live Razorpay Route settlements/payouts are not yet configured (recorded commission/reversal ledgers only), and live Supabase migrations `0007`–`0013` + staging push/webhook delivery must be applied and verified before production traffic.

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

## Stack

Frontend: React, TypeScript, Vite, Tailwind CSS, React Router, TanStack Query, React Hook Form, Zod, Zustand, Lucide React, Vite PWA.

Backend: Python 3.10, FastAPI, SQLAlchemy 2, Pydantic, Alembic, PostgreSQL, Pytest.

Infrastructure targets: Supabase (Auth, PostgreSQL, Storage, Realtime), Vercel (frontend), managed Python hosting (backend), Razorpay / Razorpay Route (payments, later phase).
