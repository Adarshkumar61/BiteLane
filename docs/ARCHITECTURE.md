# BiteLane Architecture

Approved technical architecture for implementation. Do not silently change the stack, database, authentication, payments, order workflow, roles, or business model.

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
        +--> Razorpay / Razorpay Route (payments & settlements)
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

Python 3.10 compatible, FastAPI, SQLAlchemy 2.x, Pydantic, Alembic, Pytest.

Hosted on managed Python infrastructure.

### Infrastructure

- Supabase Auth
- Supabase PostgreSQL
- Supabase Storage
- Supabase Realtime
- Vercel (frontend)
- Managed Python hosting (backend)
- Razorpay, with Razorpay Route for the approved marketplace settlement model (subject to provider eligibility and approval)

## Backend layout

```
backend/
  app/
    main.py              # FastAPI factory, CORS, lifespan
    core/                # Settings, logging
    api/                 # HTTP routers (health in Phase 1)
    db/                  # Engine, session, declarative base
    models/              # ORM models (empty in Phase 1)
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

The SPA talks to FastAPI for business operations. Public Supabase values (project URL and anon key) may be used later for Auth; they are not required to render the Phase 1 landing page.

## Configuration

All secrets live in environment variables.

| Concern | Frontend | Backend |
| --- | --- | --- |
| API base URL | `VITE_API_BASE_URL` | n/a |
| Supabase URL / anon key | public placeholders only | yes |
| Supabase service role | **never** | backend only |
| Database URL | never | `DATABASE_URL` |
| Razorpay key secret | **never** | backend only |
| CORS | n/a | `CORS_ORIGINS` |

Phase 1 starts without production credentials. The landing page and `GET /health` do not require a live database.

## Data and identity

- PostgreSQL (Supabase) is the system of record.
- Supabase Auth issues identity; FastAPI authorizes business actions against application data.
- Supabase Storage holds uploaded assets in later phases.
- Supabase Realtime may push live updates in later phases; PostgreSQL remains authoritative.

Phase 1 does not create business tables.

## Payments

Razorpay is the payment provider. Razorpay Route is the approved marketplace settlement approach, pending provider eligibility and account approval.

The backend will own order payment, refund, commission, and settlement flows in later phases. The frontend will never process payments with secret keys and will never fake a successful charge.

## Observability

The API uses structured application logging configured at process start. `GET /health` is a liveness check and does not imply database connectivity.

## What Phase 1 deliberately does not include

Auth flows, role dashboards, business schema, cart, checkout, orders, payments, commissions, settlements, and refunds.
