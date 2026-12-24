import { useQuery } from '@tanstack/react-query'
import { Link } from 'react-router-dom'
import { useOptionalAuth } from '@/auth/AuthContext'
import { AppShell } from '@/components/layout/AppShell'
import { Button, buttonClassName } from '@/components/ui/Button'
import { Container } from '@/components/ui/Container'
import { AccountProfileSkeleton } from '@/components/ui/Skeleton'
import { fetchAdminOverview } from '@/lib/api'
import { formatRupees } from '@/lib/money'

export function AdminDashboardPage() {
  const auth = useOptionalAuth()
  const userId = auth?.session?.user.id ?? 'anonymous'

  const overviewQuery = useQuery({
    queryKey: ['admin', userId, 'overview'],
    queryFn: ({ signal }) => fetchAdminOverview({ signal }),
    retry: false,
  })

  const data = overviewQuery.data
  const activeOrders = data
    ? (data.orders_by_status.pending_acceptance ?? 0) +
      (data.orders_by_status.accepted ?? 0) +
      (data.orders_by_status.preparing ?? 0) +
      (data.orders_by_status.ready_for_pickup ?? 0)
    : 0
  const terminalIssueOrders = data
    ? (data.orders_by_status.rejected ?? 0) +
      (data.orders_by_status.cancelled ?? 0) +
      (data.orders_by_status.expired ?? 0)
    : 0

  return (
    <AppShell>
      <Container className="max-w-6xl py-12 sm:py-16">
        <div className="flex flex-wrap items-end justify-between gap-4">
          <div>
            <p className="text-xs font-semibold tracking-[0.18em] text-chili uppercase">
              Platform administration
            </p>
            <h1 className="mt-2 font-display text-3xl font-semibold sm:text-4xl">
              Admin dashboard
            </h1>
            <p className="mt-2 max-w-2xl text-ink-muted">
              Live operational view backed by PostgreSQL marketplace records, payment ledgers, and event logs.
            </p>
          </div>
          <Button
            variant="ghost"
            disabled={overviewQuery.isFetching}
            onClick={() => void overviewQuery.refetch()}
          >
            {overviewQuery.isFetching ? 'Refreshing…' : 'Refresh'}
          </Button>
        </div>

        {overviewQuery.isPending ? (
          <AccountProfileSkeleton label="Loading admin overview…" />
        ) : overviewQuery.isError ? (
          <div className="mt-8 rounded-2xl border border-line bg-card p-6">
            <p className="text-sm text-red-700" role="alert">
              {overviewQuery.error.message || 'Could not load admin overview.'}
            </p>
            <Button
              className="mt-4"
              disabled={overviewQuery.isFetching}
              onClick={() => void overviewQuery.refetch()}
            >
              Retry
            </Button>
          </div>
        ) : data ? (
          <div className="mt-8 space-y-8">
            <section aria-label="Marketplace metrics" className="grid gap-4 sm:grid-cols-2 lg:grid-cols-4">
              <div className="rounded-2xl border border-line bg-card p-5">
                <p className="text-xs font-semibold tracking-wide text-ink-muted uppercase">
                  Approved restaurants
                </p>
                <p className="mt-2 font-display text-3xl font-semibold text-ink">
                  {data.restaurants_by_status.approved ?? 0}
                </p>
                <p className="mt-2 text-xs text-ink-muted">
                  Pending: {data.restaurants_by_status.pending ?? 0} · Suspended:{' '}
                  {data.restaurants_by_status.suspended ?? 0}
                </p>
              </div>

              <div className="rounded-2xl border border-line bg-card p-5">
                <p className="text-xs font-semibold tracking-wide text-ink-muted uppercase">
                  Customers
                </p>
                <p className="mt-2 font-display text-3xl font-semibold text-ink">
                  {data.customers.total ?? 0}
                </p>
                <p className="mt-2 text-xs text-ink-muted">
                  Profile complete: {data.customers.profile_completed ?? 0} · Disabled:{' '}
                  {data.customers.disabled ?? 0}
                </p>
              </div>

              <div className="rounded-2xl border border-line bg-card p-5">
                <p className="text-xs font-semibold tracking-wide text-ink-muted uppercase">
                  Active / completed orders
                </p>
                <p className="mt-2 font-display text-3xl font-semibold text-ink">
                  {activeOrders} / {data.orders_by_status.completed ?? 0}
                </p>
                <p className="mt-2 text-xs text-ink-muted">
                  Rejected/Cancelled/Expired: {terminalIssueOrders}
                </p>
              </div>

              <div className="rounded-2xl border border-line bg-card p-5">
                <p className="text-xs font-semibold tracking-wide text-ink-muted uppercase">
                  Net recorded commission
                </p>
                <p className="mt-2 font-display text-3xl font-semibold text-ink">
                  {formatRupees(data.commission_summary.net_commission)}
                </p>
                <p className="mt-2 text-xs text-ink-muted">
                  Gross: {formatRupees(data.commission_summary.gross_commission)} · Reversed:{' '}
                  {formatRupees(data.commission_summary.reversed_commission)}
                </p>
              </div>
            </section>

            <section className="grid gap-4 lg:grid-cols-2">
              <div className="rounded-2xl border border-line bg-card p-6">
                <h2 className="font-display text-xl font-semibold">
                  Payments &amp; refunds status
                </h2>
                <dl className="mt-4 grid grid-cols-2 gap-3 text-sm">
                  <div className="rounded-xl border border-line bg-paper p-3">
                    <dt className="text-xs text-ink-muted">Payments captured</dt>
                    <dd className="mt-1 font-semibold">{data.payments_by_status.success ?? 0}</dd>
                  </div>
                  <div className="rounded-xl border border-line bg-paper p-3">
                    <dt className="text-xs text-ink-muted">Payments reconciliation</dt>
                    <dd className="mt-1 font-semibold text-red-700">
                      {data.payments_by_status.reconciliation_required ?? 0}
                    </dd>
                  </div>
                  <div className="rounded-xl border border-line bg-paper p-3">
                    <dt className="text-xs text-ink-muted">Refunds processed</dt>
                    <dd className="mt-1 font-semibold">{data.refunds_by_status.processed ?? 0}</dd>
                  </div>
                  <div className="rounded-xl border border-line bg-paper p-3">
                    <dt className="text-xs text-ink-muted">Refunds pending / failed</dt>
                    <dd className="mt-1 font-semibold">
                      {(data.refunds_by_status.pending ?? 0) +
                        (data.refunds_by_status.failed ?? 0) +
                        (data.refunds_by_status.reconciliation_required ?? 0)}
                    </dd>
                  </div>
                </dl>
              </div>

              <div className="rounded-2xl border border-amber-300 bg-amber-50 p-6 text-amber-950">
                <h2 className="font-display text-xl font-semibold">
                  Settlements &amp; audit scope
                </h2>
                <p className="mt-2 text-sm leading-relaxed">
                  {data.settlement_status.message}
                </p>
                <p className="mt-3 text-xs font-medium">
                  Active audit sources: {data.audit_capabilities.supported_sources.join(', ')}
                </p>
                {data.audit_capabilities.missing_sources.map((gap) => (
                  <p key={gap} className="mt-1 text-xs text-amber-900">
                    Gap: {gap}
                  </p>
                ))}
              </div>
            </section>

            <section aria-label="Admin sections">
              <h2 className="font-display text-2xl font-semibold">
                Workspace areas
              </h2>
              <div className="mt-4 grid gap-4 sm:grid-cols-2 lg:grid-cols-3">
                <Link
                  to="/admin/restaurant-applications"
                  className="rounded-2xl border border-line bg-card p-5 transition hover:border-ink/40"
                >
                  <h3 className="font-display text-lg font-semibold">
                    Restaurant applications
                  </h3>
                  <p className="mt-1 text-sm text-ink-muted">
                    Review {data.restaurants_by_status.pending ?? 0} pending onboarding requests.
                  </p>
                </Link>
                <Link
                  to="/admin/restaurants"
                  className="rounded-2xl border border-line bg-card p-5 transition hover:border-ink/40"
                >
                  <h3 className="font-display text-lg font-semibold">Restaurants</h3>
                  <p className="mt-1 text-sm text-ink-muted">
                    Inspect kitchens, memberships, and suspend or reactivate approved restaurants.
                  </p>
                </Link>
                <Link
                  to="/admin/orders"
                  className="rounded-2xl border border-line bg-card p-5 transition hover:border-ink/40"
                >
                  <h3 className="font-display text-lg font-semibold">
                    Orders and payments
                  </h3>
                  <p className="mt-1 text-sm text-ink-muted">
                    Monitor order states, payment attempts, reconciliation flags, and initiate manual refunds.
                  </p>
                </Link>
                <Link
                  to="/admin/payouts"
                  className="rounded-2xl border border-line bg-card p-5 transition hover:border-ink/40"
                >
                  <h3 className="font-display text-lg font-semibold">
                    Vendor payouts
                  </h3>
                  <p className="mt-1 text-sm text-ink-muted">
                    Review eligible vendor balances, create payout batches, and confirm UPI/bank transfers.
                  </p>
                </Link>
                <Link
                  to="/admin/refunds"
                  className="rounded-2xl border border-line bg-card p-5 transition hover:border-ink/40"
                >
                  <h3 className="font-display text-lg font-semibold">
                    Refunds and settlements
                  </h3>
                  <p className="mt-1 text-sm text-ink-muted">
                    Retry pending refunds and inspect recorded commission ledger entries.
                  </p>
                </Link>
                <Link
                  to="/admin/customers"
                  className="rounded-2xl border border-line bg-card p-5 transition hover:border-ink/40"
                >
                  <h3 className="font-display text-lg font-semibold">Customers</h3>
                  <p className="mt-1 text-sm text-ink-muted">
                    Browse customer profiles, completion status, and order activity safely.
                  </p>
                </Link>
                <Link
                  to="/admin/audit"
                  className="rounded-2xl border border-line bg-card p-5 transition hover:border-ink/40"
                >
                  <h3 className="font-display text-lg font-semibold">Audit history</h3>
                  <p className="mt-1 text-sm text-ink-muted">
                    Inspect persisted order transitions, pickup verification events, and webhook logs.
                  </p>
                </Link>
              </div>
            </section>

            <div>
              <Link to="/admin/orders" className={buttonClassName('primary')}>
                Open orders &amp; payments
              </Link>
            </div>
          </div>
        ) : null}
      </Container>
    </AppShell>
  )
}
