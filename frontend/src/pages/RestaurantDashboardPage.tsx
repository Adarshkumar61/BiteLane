import { Link } from 'react-router-dom'
import { useQuery } from '@tanstack/react-query'
import { useAuth } from '@/auth/AuthContext'
import { AppShell } from '@/components/layout/AppShell'
import { Button, buttonClassName } from '@/components/ui/Button'
import { Container } from '@/components/ui/Container'
import { RestaurantListSkeleton } from '@/components/ui/Skeleton'
import { fetchMyRestaurantSummaries } from '@/lib/api'
import { formatRupees } from '@/lib/money'

export function RestaurantDashboardPage() {
  const { session } = useAuth()
  const userId = session?.user.id ?? 'anonymous'
  const summariesQuery = useQuery({
    queryKey: ['restaurants', userId, 'summary'],
    queryFn: ({ signal }) => fetchMyRestaurantSummaries({ signal }),
    enabled: Boolean(session?.user.id),
  })

  return (
    <AppShell>
      <Container className="max-w-5xl py-12 sm:py-16">
        <div className="flex flex-wrap items-end justify-between gap-4">
          <div>
            <p className="text-xs font-semibold tracking-[0.18em] text-chili uppercase">
              Restaurant workspace
            </p>
            <h1 className="mt-2 font-display text-3xl font-semibold">
              Your restaurants
            </h1>
            <p className="mt-2 text-ink-muted">
              Track live order queues, menu availability, and jump directly into kitchen operations.
            </p>
          </div>
          <Button
            variant="ghost"
            disabled={summariesQuery.isFetching}
            onClick={() => void summariesQuery.refetch()}
          >
            {summariesQuery.isFetching ? 'Refreshing…' : 'Refresh'}
          </Button>
        </div>

        {summariesQuery.isPending ? (
          <RestaurantListSkeleton label="Loading restaurants…" />
        ) : summariesQuery.isError ? (
          <div className="mt-8 rounded-2xl border border-line bg-card p-6">
            <p className="text-sm text-red-700" role="alert">
              {summariesQuery.error.message}
            </p>
            <Button
              className="mt-4"
              onClick={() => void summariesQuery.refetch()}
            >
              Retry
            </Button>
          </div>
        ) : summariesQuery.data.length === 0 ? (
          <section className="mt-8 rounded-2xl border border-line bg-card p-6">
            <p className="text-ink-muted">
              You do not have a restaurant membership yet.
            </p>
            <Link
              className={buttonClassName('primary', 'mt-5')}
              to="/partner/apply"
            >
              Partner with us
            </Link>
          </section>
        ) : (
          <ul className="mt-8 space-y-5">
            {summariesQuery.data.map((restaurant) => (
              <li
                className="rounded-3xl border border-line bg-card p-6"
                key={restaurant.id}
              >
                <div className="flex flex-wrap items-start justify-between gap-4">
                  <div>
                    <div className="flex flex-wrap items-center gap-2">
                      <h2 className="font-display text-2xl font-semibold">
                        {restaurant.name}
                      </h2>
                      <span className="rounded-full border border-line bg-paper px-3 py-0.5 text-xs font-medium capitalize text-ink">
                        {restaurant.role}
                      </span>
                      <span
                        className={`rounded-full border px-3 py-0.5 text-xs font-semibold capitalize ${
                          restaurant.status === 'approved'
                            ? 'border-sage/30 bg-sage/10 text-sage'
                            : 'border-amber-300 bg-amber-50 text-amber-950'
                        }`}
                      >
                        {restaurant.status}
                      </span>
                    </div>
                    {restaurant.status !== 'approved' ? (
                      <p className="mt-2 text-sm text-ink-muted">
                        Order acceptance and menu operations unlock only after admin approval.
                      </p>
                    ) : null}
                  </div>

                  {restaurant.status === 'approved' ? (
                    <div className="flex flex-wrap gap-2.5">
                      <Link
                        className={buttonClassName('primary')}
                        to={`/restaurants/${encodeURIComponent(restaurant.id)}/orders`}
                      >
                        Incoming orders
                      </Link>
                      {restaurant.role !== 'staff' ? (
                        <Link
                          className={buttonClassName('secondary')}
                          to={`/restaurants/${encodeURIComponent(restaurant.id)}/earnings`}
                        >
                          Earnings &amp; payouts
                        </Link>
                      ) : null}
                      <Link
                        className={buttonClassName('secondary')}
                        to={`/restaurants/${encodeURIComponent(restaurant.id)}`}
                      >
                        Menu &amp; settings
                      </Link>
                      <Link
                        className={buttonClassName('ghost')}
                        to={`/restaurants/${encodeURIComponent(restaurant.id)}#availability`}
                      >
                        Availability controls
                      </Link>
                    </div>
                  ) : null}
                </div>

                {restaurant.status === 'approved' ? (
                  <>
                    {restaurant.today_net_income != null &&
                    restaurant.lifetime_net_income != null ? (
                      <dl className="mt-6 grid grid-cols-1 gap-3 sm:grid-cols-2">
                        <div className="rounded-2xl border border-sage/35 bg-sage/10 p-4">
                          <dt className="text-xs font-medium text-ink-muted">
                            Today&apos;s net income (after platform fee)
                          </dt>
                          <dd className="mt-1 font-display text-2xl font-semibold text-ink">
                            {formatRupees(restaurant.today_net_income)}
                          </dd>
                        </div>
                        <div className="rounded-2xl border border-line bg-paper p-4">
                          <dt className="text-xs font-medium text-ink-muted">
                            Lifetime net income (after platform fee)
                          </dt>
                          <dd className="mt-1 font-display text-2xl font-semibold text-ink">
                            {formatRupees(restaurant.lifetime_net_income)}
                          </dd>
                        </div>
                      </dl>
                    ) : null}
                    <dl className="mt-3 grid grid-cols-2 gap-3 sm:grid-cols-5">
                    <div
                      className={`rounded-2xl border p-3.5 ${
                        restaurant.pending_acceptance_count > 0
                          ? 'border-chili/40 bg-chili/10'
                          : 'border-line bg-paper'
                      }`}
                    >
                      <dt className="text-xs font-medium text-ink-muted">
                        Pending acceptance
                      </dt>
                      <dd className="mt-1 font-display text-2xl font-semibold text-ink">
                        {restaurant.pending_acceptance_count}
                      </dd>
                    </div>
                    <div className="rounded-2xl border border-line bg-paper p-3.5">
                      <dt className="text-xs font-medium text-ink-muted">
                        Accepted / Preparing
                      </dt>
                      <dd className="mt-1 font-display text-2xl font-semibold text-ink">
                        {restaurant.accepted_count + restaurant.preparing_count}
                      </dd>
                    </div>
                    <div className="rounded-2xl border border-line bg-paper p-3.5">
                      <dt className="text-xs font-medium text-ink-muted">
                        Ready for pickup
                      </dt>
                      <dd className="mt-1 font-display text-2xl font-semibold text-ink">
                        {restaurant.ready_for_pickup_count}
                      </dd>
                    </div>
                    <div className="rounded-2xl border border-line bg-paper p-3.5">
                      <dt className="text-xs font-medium text-ink-muted">
                        Completed
                      </dt>
                      <dd className="mt-1 font-display text-2xl font-semibold text-ink">
                        {restaurant.completed_count}
                      </dd>
                    </div>
                    <div className="rounded-2xl border border-line bg-paper p-3.5">
                      <dt className="text-xs font-medium text-ink-muted">
                        Menu available
                      </dt>
                      <dd className="mt-1 font-display text-2xl font-semibold text-ink">
                        {restaurant.available_menu_items}/{restaurant.total_menu_items}
                      </dd>
                    </div>
                    </dl>
                  </>
                ) : null}
              </li>
            ))}
          </ul>
        )}
      </Container>
    </AppShell>
  )
}
