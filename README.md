# BiteLane

Campus food marketplace. One web app, three roles — customer, restaurant, and admin — with FastAPI as the business-logic authority and PostgreSQL as the source of truth.

Implemented through Phase M: Google OAuth customer authentication, vendor onboarding and catalog seeding, public discovery, one-restaurant pickup checkout, verified Razorpay payments and webhooks, pickup verification and timeout/refund workflows, private Realtime + Web Push, role-aware customer/restaurant/admin workspaces, RLS and vendor lifecycle hardening, and vendor earnings with immutable manual payout batches.

> **Deployment status (2026-12-25):** Repository migrations run through `0024_prevent_paid_batch_item_reassignment`; production Supabase migrations `0017`–`0024` were reported applied and verified. Render API/worker and Vercel hosting deployment, hosted environment configuration, and live acceptance checks remain pending. Vendor payouts are manual UPI/bank transfers recorded with UTR/RRN; Razorpay Route/automatic transfers are not part of the current policy.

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

Infrastructure: Supabase (Auth, PostgreSQL, Storage, Realtime), Vercel (frontend), managed Python hosting (backend), and Razorpay (customer payments). Vendor payouts are handled manually outside Razorpay Route.
