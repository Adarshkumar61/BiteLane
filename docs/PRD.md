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
- **Google OAuth is the only initial customer login and signup method** via the single **Continue with Google** action; both new and returning customers use **Continue with Google**.
- Google handles authentication; customers never manually enter passwords, and SMS OTP / email OTP flows are disabled/not used so no SMS provider is required at launch.
- First-time customers complete their profile after signing in by manually entering their full name, Indian mobile number, and required default profile location/address (`campus` or `outside`). Saved default profile location details do not replace the mandatory per-order Campus / Outside Campus pickup location snapshot (`order_location_type`, `customer_location`) required at checkout.
- Manually entered mobile numbers remain **unverified** (`phone_verified = false`). Phone verification is never fabricated from a Google email address, user metadata, or manual mobile number entry; updating a mobile number clears stale verification state, and verified phone status may only come from Supabase Auth itself.
- **Existing-account continuity and recovery:** BiteLane never silently merges separate `auth.users` accounts or transfers historical orders, refunds, restaurant memberships, or admin permissions based on matching email addresses or phone strings. Existing Google OAuth users (and accounts whose Supabase-verified email auto-links under Supabase Auth) keep their existing `auth.users.id`; disconnected **phone-OTP-only** accounts (customer, restaurant owner, manager, staff, or admin) without a linked Google identity or matching verified email cannot self-authenticate through **Continue with Google** out-of-the-box and require operator-verified, out-of-band identity linking via Supabase Auth Admin onto the existing `auth.users.id` before switching to Google sign-in.
- FastAPI is the business-logic authority for account-gated and other privileged business operations (`GET /auth/me` and backend membership/status/role enforcement), and PostgreSQL is the source of truth for business data.

## Payments and settlements

- Payment provider: **Razorpay** (order creation, checkout verification, signed webhooks, and full refunds are implemented against Razorpay APIs and verified with mocked/Test Mode integrations).
- Marketplace settlement model: **Razorpay Route**, subject to provider eligibility and approval. Recorded commission and commission-reversal entries are persisted in PostgreSQL (`commission_ledger`); automated Razorpay Route payouts/transfers remain unconfigured until provider approval and staging setup.
- There is no fake payment processing, fake settlement payout, or mock production payment flow.

## Order workflow

- Customer orders support online payment followed by restaurant review (`pending_acceptance` -> `accepted` -> `preparing` -> `ready_for_pickup`, or `rejected` with refund initiation from `pending_acceptance`).
- Moving a paid order to `ready_for_pickup` generates a cryptographically random four-digit pickup code shown exclusively to the owning customer while active. Five incorrect verification attempts cumulatively disable that code until a replacement code is reissued by an approved restaurant owner or manager (waiting out a timer never resets the attempt budget).
- Approved restaurant owners and managers can reissue a replacement four-digit code while an unredeemed order remains `ready_for_pickup`, immediately invalidating the previous code, resetting attempts for the new code only, and recording an auditable history without changing order or payment status.
- Normal pickup completion requires the restaurant (`owner`, `manager`, or `staff`) to verify the customer's active four-digit pickup code (`POST /restaurants/{restaurant_id}/orders/{order_id}/verify-pickup`). An explicit **Complete Without OTP** exception is also available to approved restaurant owners, managers, and staff when the customer cannot provide the code; it requires a non-empty operational reason, enforces rate limits, and writes an immutable actor/role/reason audit record in the same transaction as completion. The exception never fabricates an OTP redemption and is visible as an OTP-bypassed completion in the restaurant order view.
- Restaurant order views display order items, pricing, order status, `campus`/`outside` pickup location type, and `customer_location` snapshot, and never expose customer phone numbers or customer pickup codes.
- Phase G adds live private-channel order updates (new paid orders pushed to approved restaurant staff/managers/owners with repeating in-app sound alerts while open and unmuted, plus `ready_for_pickup` updates pushed to the owning customer) alongside optional opt-in browser Web Push notifications with iOS Home Screen installation guidance and click-safe routing.

## Architecture constraints (product-facing)

- One frontend, three role-based interfaces.
- No microservices.
- No secrets in frontend code.
- No mock production functionality presented as live.
- FastAPI owns privileged business operations.

## Role workspaces and product status (Phases I–J)

- **Customer journey:** Public vendor discovery (`/`, `/#restaurants`) separated into **Campus Shops**, **Restaurants**, and **Street Food** with search, public menus (`/r/:slug`) with category filters and **Out of Stock** disabled states, single-restaurant pickup cart & checkout (`/cart`) with mandatory Campus / Outside Campus pickup snapshots and optional special instructions, and live order tracking & four-digit pickup codes (`/orders`, `/orders/:orderId`).
- **Restaurant / Vendor workspace:** Partner application (`/partner/apply`, `/restaurants/apply`), membership overview with live queue and menu counts (`/restaurants`), paid order operations (`/restaurants/:restaurantId/orders`) covering Pending, Accepted, Preparing, Ready for pickup, Completed, Rejected, and Cancelled states plus four-digit pickup-code verification (no Force Complete override), and profile/category/menu/one-click availability management (`/restaurants/:restaurantId`).
- **Admin workspace:** Multi-section operator console (`/admin` overview, `/admin/restaurant-applications` review queue, `/admin/restaurants` status & suspension controls, `/admin/orders` order/payment oversight with backend-enforced manual refund eligibility & pending refund retry, `/admin/refunds` refund retry & commission ledger view, `/admin/customers` privacy-safe customer list, and `/admin/audit` persisted history combining immutable `admin_audit_logs` records with order/pickup/webhook events).
- **Known platform gaps & pending provider configuration:** Automated Razorpay Route payouts are not configured (ledger tracking only); dedicated `admin_audit_logs` records persist privileged admin decisions from migration `0013_admin_audit_logs` onward (older pre-`0013` admin decisions were not captured separately); staging PostgreSQL has been verified at migration `0014_vendor_types`, while production migration rollout plus live payment, signed webhook, Realtime Broadcast, and external Web Push relay validation remain pending.

## Deployment targets

- Frontend: Vercel.
- Backend: managed Python hosting.
- Data and identity: Supabase Auth, Supabase PostgreSQL, Supabase Storage, Supabase Realtime.
