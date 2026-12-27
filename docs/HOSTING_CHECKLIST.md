# BiteLane Hosting Checklist (Cloudflare Pages + Render Free)

Use this step-by-step checklist when deploying BiteLane to **Cloudflare Pages** (frontend) and **Render Free** (FastAPI backend), using the existing Supabase project and **Razorpay Test Mode** (`LIVE_PAYMENTS=false`).

## 1. Render Free — FastAPI Backend (`bitelane-api`)

1. Create a **Web Service** in Render connected to `Adarshkumar61/BiteLane` with **Root Directory** `backend`.
   - Build command: `pip install -r requirements.txt`
   - Start command: `uvicorn app.main:app --host 0.0.0.0 --port $PORT --proxy-headers --forwarded-allow-ips="*"`
   - Health check path: `/ready`
2. Set environment variables (never commit secrets):
   - `APP_ENV=production`
   - `CORS_ORIGINS=https://<your-pages-project>.pages.dev` *(exact origin, no `*`, no trailing slash)*
   - `DATABASE_URL=<supabase-session-pooler-psycopg-url>`
   - `SUPABASE_URL=https://<project-ref>.supabase.co`
   - `SUPABASE_ANON_KEY=<supabase-anon-or-publishable-key>`
   - `SUPABASE_SERVICE_ROLE_KEY=<supabase-service-role-key>`
   - `LIVE_PAYMENTS=false`
   - `RAZORPAY_KEY_ID=rzp_test_...` *(backend refuses `rzp_live_*` while `LIVE_PAYMENTS=false`)*
   - `RAZORPAY_KEY_SECRET=<test-key-secret>`
   - `RAZORPAY_WEBHOOK_SECRET=<test-webhook-secret>`
   - `PICKUP_CODE_SECRET=<32+-byte-secret>`
   - `PUSH_SUBSCRIPTION_ENCRYPTION_KEY=<distinct-32+-byte-secret>`
   - `VAPID_PUBLIC_KEY`, `VAPID_PRIVATE_KEY`, `VAPID_SUBJECT=mailto:<you@domain>`
   - `PAN_ENCRYPTION_KEY=<fernet-key>`, `PAN_HMAC_KEY=<32+-byte-secret>`
   - `INTERNAL_JOB_SECRET=<32+-byte-random-secret>`
   - `INTERNAL_JOB_MAX_SECONDS=25.0`
   - `ORDER_ACCEPTANCE_TIMEOUT_SECONDS=300`
3. Deploy and verify `GET https://<render-api>/health` and `GET https://<render-api>/ready` return `200 OK`.

## 2. External 1-Minute Cron (Worker Tick)

1. In a free cron scheduler (e.g., cron-job.org or Cloudflare Scheduled Worker), create a **1-minute** (`* * * * *`) job:
   - Method: `POST`
   - URL: `https://<render-api>/internal/jobs/tick`
   - Header: `X-Internal-Job-Secret: <INTERNAL_JOB_SECRET>`
   - Timeout: `30s`
2. Confirm a test run returns `200 OK` with JSON counts only and `timed_out: false`.

## 3. Cloudflare Pages — Frontend (`frontend/`)

1. Create a **Pages** project connected to `Adarshkumar61/BiteLane`:
   - Root directory: `frontend`
   - Build command: `npm run build`
   - Build output directory: `dist`
2. Set environment variables in Cloudflare Pages (Production & Preview):
   - `VITE_API_BASE_URL=https://<render-api>` *(no trailing slash)*
   - `VITE_SUPABASE_URL=https://<project-ref>.supabase.co`
   - `VITE_SUPABASE_PUBLISHABLE_KEY=<supabase-publishable-or-anon-key>`
   - `VITE_VAPID_PUBLIC_KEY=<same-vapid-public-key-as-render>`
3. Verify build output includes `dist/_redirects` (`/* /index.html 200`) and `dist/_headers` (security headers + `no-cache` for `/index.html` and `/sw.js`).
4. After deploy, hard-refresh a deep route (e.g. `/orders`) to confirm SPA routing returns `200` and not `404`.

## 4. Supabase Auth & Realtime Settings

1. **Authentication → URL Configuration**:
   - **Site URL**: `https://<your-pages-project>.pages.dev`
   - **Redirect URLs**:
     - `https://<your-pages-project>.pages.dev/auth/callback`
     - `http://localhost:5173/auth/callback` *(for local dev)*
2. **Realtime → Settings**:
   - Ensure **Allow public access** is **disabled** (private Broadcast channels only).

## 5. Razorpay Test Mode Webhook

1. Open **Razorpay Dashboard (Test Mode)** → **Account & Settings** → **Webhooks** → **Add New Webhook**.
2. **Webhook URL**: `https://<render-api>/webhooks/razorpay`
3. **Secret**: Set the exact `RAZORPAY_WEBHOOK_SECRET` configured on Render.
4. **Active Events**:
   - `payment.authorized`
   - `payment.failed`
   - `payment.captured`
   - `refund.processed`
   - `refund.failed`
5. Trigger a test checkout and confirm webhook delivery returns `200 OK`.
