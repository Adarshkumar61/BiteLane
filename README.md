# BiteLane

Campus food marketplace. One web app, three roles — customer, restaurant, and admin — with FastAPI as the business-logic authority and PostgreSQL as the source of truth.

Phase 1 established the engineering foundation: repository layout, frontend shell and landing page, backend shell and health check. Phase 2A adds the SQLAlchemy business schema and a review-only Alembic migration; authentication endpoints and payment processing are not implemented.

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

Health check: `http://127.0.0.1:8000/health`

## Documentation

- [Product requirements](docs/PRD.md)
- [Architecture](docs/ARCHITECTURE.md)
- [Local development](docs/DEVELOPMENT.md)

## Stack

Frontend: React, TypeScript, Vite, Tailwind CSS, React Router, TanStack Query, React Hook Form, Zod, Zustand, Lucide React, Vite PWA.

Backend: Python 3.10, FastAPI, SQLAlchemy 2, Pydantic, Alembic, PostgreSQL, Pytest.

Infrastructure targets: Supabase (Auth, PostgreSQL, Storage, Realtime), Vercel (frontend), managed Python hosting (backend), Razorpay / Razorpay Route (payments, later phase).
