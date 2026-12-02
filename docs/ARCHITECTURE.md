# BiteLane Architecture

Approved technical architecture for implementation. Do not silently change the stack, database, authentication, payments, order workflow, roles, or business model.

The current implementation phase is Phase 2B: Supabase Auth integration and FastAPI authorization are implemented. The Phase 2A and 2B Alembic migrations are review-only and must not be applied to Supabase until approved.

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

Python 3.10 compatible, FastAPI, SQLAlchemy 2.x, Pydantic, Alembic, PyJWT, Pytest.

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

Profiles reference Supabase Auth's `auth.users(id)`; the application does not create a second credential store. FastAPI remains responsible for authorization and business rules. The schema provides relational constraints and is compatible with later Row Level Security policies, but RLS does not replace authorization in FastAPI or make a privileged database connection safe for direct client access.

## Authentication and authorization

- The browser uses `@supabase/supabase-js` with only the publishable/anon key. The SDK manages the PKCE session, persistence, refresh, signup, login, and local logout. The client-side protected route is only a navigation aid; it is not an API security boundary.
- FastAPI verifies Supabase access-token signatures using the project's asymmetric JWKS at `/auth/v1/.well-known/jwks.json`. It checks the signature, issuer, `authenticated` audience, expiry, user subject, and algorithm. The JWKS cache is limited to five minutes and PyJWT refreshes it when a token's key ID is not in the cached set.
- The backend does not verify tokens using the service-role key or legacy JWT secret. Supabase documents that legacy HS256 projects do not publish public JWKS keys and recommends verifying those tokens with the Auth `/user` endpoint using the publishable key, or migrating to an asymmetric signing key. That network fallback is not implemented here: configure an asymmetric signing key before using the FastAPI bearer-authenticated endpoints; an empty JWKS is surfaced as a configuration error.
- Signup provisioning runs in a `SECURITY DEFINER` trigger with an empty `search_path`, fully qualified table names, fixed `customer` role, and `ON CONFLICT DO NOTHING`. User-editable metadata is never used for authorization or role assignment. Existing profile rows are preserved during backfill.
- Customer/admin permissions are read from `public.profiles`; restaurant permissions are queried by both authenticated user ID and requested restaurant ID. Owner/manager-only actions check the stored membership role.
- The provisioning migration enables RLS on `public.profiles` and creates no client policies. The API's current `DATABASE_URL` connection does not automatically carry the caller's Supabase JWT or set `auth.uid()` transaction context; a privileged database role may bypass RLS. Therefore RLS is not an authorization boundary for FastAPI requests, and every API operation must enforce database-backed authorization explicitly.

## Payments

Razorpay is the payment provider. Razorpay Route is the approved marketplace settlement approach, pending provider eligibility and account approval.

The Phase 2A schema includes payment records, commission ledger entries, and order status history. Payment processing, refunds, and settlement flows are not implemented yet. The frontend will never process payments with secret keys and will never fake a successful charge.

## Observability

The API uses structured application logging configured at process start. `GET /health` is a liveness check and does not imply database connectivity.

## Phase 2B boundaries

This phase adds signup/login/logout, a small account page, protected-route handling, backend identity and authorization dependencies, `/auth/me`, and profile provisioning. It does not implement dashboards, restaurant/menu/order APIs, cart, checkout, payment processing, settlements, or refunds.
