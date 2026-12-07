import { Link } from 'react-router-dom'
import { useAuth } from '@/auth/AuthContext'
import { AppShell } from '@/components/layout/AppShell'
import { Button, buttonClassName } from '@/components/ui/Button'
import { Container } from '@/components/ui/Container'
import { RestaurantListSkeleton } from '@/components/ui/Skeleton'
import { useQuery } from '@tanstack/react-query'
import { fetchMyRestaurants } from '@/lib/api'

export function RestaurantDashboardPage() {
  const { session } = useAuth()
  const userId = session?.user.id ?? 'anonymous'
  const restaurantsQuery = useQuery({
    queryKey: ['restaurants', userId, 'mine'],
    queryFn: ({ signal }) => fetchMyRestaurants({ signal }),
    enabled: Boolean(session?.user.id),
  })

  return (
    <AppShell>
      <Container className="max-w-4xl py-16">
        <h1 className="font-display text-3xl font-semibold">Your restaurants</h1>
        <p className="mt-2 text-ink-muted">
          Select an approved restaurant to manage its profile and menu.
        </p>
        {restaurantsQuery.isPending ? (
          <RestaurantListSkeleton label="Loading restaurants…" />
        ) : restaurantsQuery.isError ? (
          <div className="mt-8 rounded-2xl border border-line bg-card p-6">
            <p className="text-sm text-red-700" role="alert">
              {restaurantsQuery.error.message}
            </p>
            <Button
              className="mt-4"
              onClick={() => void restaurantsQuery.refetch()}
            >
              Retry
            </Button>
          </div>
        ) : restaurantsQuery.data.length === 0 ? (
          <section className="mt-8 rounded-2xl border border-line bg-card p-6">
            <p className="text-ink-muted">
              You do not have a restaurant membership yet.
            </p>
            <Link
              className={buttonClassName('primary', 'mt-5')}
              to="/restaurants/apply"
            >
              Apply to register a restaurant
            </Link>
          </section>
        ) : (
          <ul className="mt-8 space-y-4">
            {restaurantsQuery.data.map((restaurant) => (
              <li
                className="flex flex-wrap items-center justify-between gap-4 rounded-2xl border border-line bg-card p-6"
                key={restaurant.id}
              >
                <div>
                  <h2 className="font-display text-xl font-semibold">{restaurant.name}</h2>
                  <p className="mt-1 text-sm text-ink-muted">
                    Role: <span className="capitalize">{restaurant.role}</span>
                    {' · '}
                    Status: <span className="capitalize">{restaurant.status}</span>
                  </p>
                  {restaurant.status !== 'approved' ? (
                    <p className="mt-2 text-sm text-ink-muted">
                      Restaurant operations are unavailable until approval.
                    </p>
                  ) : null}
                </div>
                {restaurant.status === 'approved' ? (
                  <div className="flex flex-wrap gap-3">
                    <Link
                      className={buttonClassName('primary')}
                      to={`/restaurants/${encodeURIComponent(restaurant.id)}/orders`}
                    >
                      Manage orders
                    </Link>
                    <Link
                      className={buttonClassName('secondary')}
                      to={`/restaurants/${encodeURIComponent(restaurant.id)}`}
                    >
                      Manage restaurant
                    </Link>
                  </div>
                ) : null}
              </li>
            ))}
          </ul>
        )}
      </Container>
    </AppShell>
  )
}
