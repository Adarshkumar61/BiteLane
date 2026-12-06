# BiteLane Product Requirements

This document preserves the approved BiteLane business and product rules for implementation. It does not add unapproved commercial terms, order-state machines, commission rates, or campus-specific policies.

BiteLane is a real campus food marketplace, not a demo.

## Product

BiteLane connects campus customers with campus restaurants through a single web application.

The product is a marketplace: customers place food orders with participating restaurants, restaurants fulfill those orders, and the platform operates payments, operations, and administration.

## Marketplace rules

- Customers may browse participating restaurants without a campus-email restriction.
- Customers must have an account before they can place an order.
- Orders use online payment only.
- Customers pick up orders directly from the restaurant; BiteLane does not offer a delivery service.
- New customer orders require a pickup location type (`campus` or `outside`) and a customer-entered pickup location/address snapshot (`order_location_type`, `customer_location`) so the restaurant knows where the customer will meet for pickup; historical orders may have null location fields.
- Each checkout contains items from one restaurant only.
- BiteLane earns platform revenue through a commission-based model.
- FastAPI is the business-logic authority for privileged marketplace operations.

## Roles

One frontend serves three role-based interfaces:

1. **Customer** — browse participating restaurants and place orders.
2. **Restaurant** — manage restaurant operations on the platform.
3. **Admin** — operate and supervise the marketplace.

Privileged business operations for every role run through the FastAPI backend. The frontend is not the authority for payments, orders, commissions, or settlements.

## Authentication

- Supabase Auth manages identity.
- Customer signup and sign-in use a verified mobile number and six-digit SMS OTP, with India (+91) as the default.
- Email is optional profile information and is not required as the customer login identifier.
- Existing email/password accounts remain usable; customers verify/link a phone only after signing into that existing account.
- Phone verification is derived from Supabase Auth, never from client-supplied profile metadata.
- FastAPI is the business-logic authority for account-gated and other privileged business operations.
- PostgreSQL is the source of truth for business data.

Authentication, session-gated dashboards, and role enforcement are out of scope for Phase 1.

## Payments and settlements

- Payment provider: **Razorpay**.
- Marketplace settlement model: **Razorpay Route**, subject to provider eligibility and approval.
- There is no fake payment processing and no mock production payment flow.

Payment capture, refunds, commission processing, and restaurant settlements are out of scope for Phase 1.

## Order workflow

- Customer orders support online payment followed by restaurant review (`pending_acceptance` -> `accepted` -> `preparing` -> `ready_for_pickup`, or `rejected` with refund initiation from `pending_acceptance`).
- Moving a paid order to `ready_for_pickup` generates a cryptographically random four-digit pickup code shown exclusively to the owning customer while active. Five incorrect verification attempts cumulatively disable that code until a replacement code is reissued by an approved restaurant owner or manager (waiting out a timer never resets the attempt budget).
- Approved restaurant owners and managers can reissue a replacement four-digit code while an unredeemed order remains `ready_for_pickup`, immediately invalidating the previous code, resetting attempts for the new code only, and recording an auditable history without changing order or payment status.
- Completing pickup requires the restaurant (`owner`, `manager`, or `staff`) to verify the customer's active four-digit pickup code (`POST /restaurants/{restaurant_id}/orders/{order_id}/verify-pickup`). There is **no manual or "Force Complete" override** in backend APIs or frontend controls.
- Restaurant order views display order items, pricing, order status, `campus`/`outside` pickup location type, and `customer_location` snapshot, and never expose customer phone numbers or customer pickup codes.
- Phase G adds live private-channel order updates (new paid orders pushed to approved restaurant staff/managers/owners with repeating in-app sound alerts while open and unmuted, plus `ready_for_pickup` updates pushed to the owning customer) alongside optional opt-in browser Web Push notifications with iOS Home Screen installation guidance and click-safe routing.

## Architecture constraints (product-facing)

- One frontend, three role-based interfaces.
- No microservices.
- No secrets in frontend code.
- No mock production functionality presented as live.
- FastAPI owns privileged business operations.

## Phase 1 in-scope

- Repository foundation.
- Frontend application shell, design system, and public landing page.
- Backend application shell, configuration, database wiring, Alembic, logging, CORS, and health check.
- Documentation of the approved product and architecture.

## Explicitly out of scope until a later approved phase

- Authentication.
- Customer dashboard.
- Restaurant dashboard.
- Admin dashboard.
- Database business tables.
- Order processing.
- Cart and checkout.
- Payment processing.
- Commission processing.
- Restaurant settlements.
- Refund processing.

## Deployment targets

- Frontend: Vercel.
- Backend: managed Python hosting.
- Data and identity: Supabase Auth, Supabase PostgreSQL, Supabase Storage, Supabase Realtime.
