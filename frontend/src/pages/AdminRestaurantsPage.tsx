import { useState } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { Link } from 'react-router-dom'
import { useOptionalAuth } from '@/auth/AuthContext'
import { AppShell } from '@/components/layout/AppShell'
import { Button, buttonClassName } from '@/components/ui/Button'
import { Container } from '@/components/ui/Container'
import { ApplicationsListSkeleton } from '@/components/ui/Skeleton'
import {
  fetchAdminRestaurants,
  reactivateAdminRestaurant,
  suspendAdminRestaurant,
} from '@/lib/api'
import type { AdminRestaurantSummary, RestaurantStatus } from '@/types'

const PAGE_SIZE = 50
const STATUS_OPTIONS: Array<{ value: 'all' | RestaurantStatus; label: string }> = [
  { value: 'all', label: 'All' },
  { value: 'approved', label: 'Approved' },
  { value: 'pending', label: 'Pending' },
  { value: 'suspended', label: 'Suspended' },
  { value: 'rejected', label: 'Rejected' },
]

export function AdminRestaurantsPage() {
  const auth = useOptionalAuth()
  const userId = auth?.session?.user.id ?? 'anonymous'
  const queryClient = useQueryClient()
  const [statusFilter, setStatusFilter] = useState<'all' | RestaurantStatus>('all')
  const [search, setSearch] = useState('')
  const [pageOffset, setPageOffset] = useState(0)
  const [message, setMessage] = useState<string | null>(null)

  const restaurantsQuery = useQuery({
    queryKey: ['admin', userId, 'restaurants', statusFilter, search, pageOffset],
    queryFn: ({ signal }) =>
      fetchAdminRestaurants({
        status: statusFilter === 'all' ? undefined : statusFilter,
        search,
        limit: PAGE_SIZE,
        offset: pageOffset,
        signal,
      }),
    retry: false,
  })

  const statusMutation = useMutation({
    mutationFn: ({
      restaurantId,
      action,
    }: {
      restaurantId: string
      action: 'suspend' | 'reactivate'
    }) =>
      action === 'suspend'
        ? suspendAdminRestaurant(restaurantId)
        : reactivateAdminRestaurant(restaurantId),
    onSuccess: async (updated) => {
      setMessage(`${updated.name} status updated to ${updated.status}.`)
      await Promise.all([
        queryClient.invalidateQueries({ queryKey: ['admin', userId, 'restaurants'] }),
        queryClient.invalidateQueries({ queryKey: ['admin', userId, 'overview'] }),
        queryClient.invalidateQueries({ queryKey: ['admin', userId, 'audit'] }),
        queryClient.invalidateQueries({ queryKey: ['public-restaurants'] }),
      ])
    },
  })

  function handleTransition(
    restaurant: AdminRestaurantSummary,
    action: 'suspend' | 'reactivate',
  ) {
    if (statusMutation.isPending) {
      return
    }
    const verb = action === 'suspend' ? 'Suspend' : 'Reactivate'
    if (!window.confirm(`${verb} ${restaurant.name}?`)) {
      return
    }
    setMessage(null)
    statusMutation.mutate({ restaurantId: restaurant.id, action })
  }

  const restaurants = restaurantsQuery.data ?? []

  return (
    <AppShell>
      <Container className="max-w-5xl py-12 sm:py-16">
        <div className="flex flex-wrap items-end justify-between gap-4">
          <div>
            <p className="text-xs font-semibold tracking-[0.18em] text-chili uppercase">
              Platform administration
            </p>
            <h1 className="mt-2 font-display text-3xl font-semibold">Restaurants</h1>
            <p className="mt-2 text-ink-muted">
              Inspect marketplace kitchens, staff counts, and operational status.
            </p>
          </div>
          <Button
            variant="ghost"
            disabled={restaurantsQuery.isFetching}
            onClick={() => void restaurantsQuery.refetch()}
          >
            {restaurantsQuery.isFetching ? 'Refreshing…' : 'Refresh'}
          </Button>
        </div>

        <div className="mt-6 flex flex-wrap items-center justify-between gap-3">
          <div className="flex flex-wrap gap-2" role="group" aria-label="Filter restaurants by status">
            {STATUS_OPTIONS.map((option) => (
              <Button
                key={option.value}
                variant={statusFilter === option.value ? 'primary' : 'ghost'}
                className="px-4 py-2 text-xs sm:text-sm"
                onClick={() => {
                  setStatusFilter(option.value)
                  setPageOffset(0)
                }}
              >
                {option.label}
              </Button>
            ))}
          </div>

          <input
            type="search"
            aria-label="Search restaurants"
            value={search}
            onChange={(event) => {
              setSearch(event.target.value)
              setPageOffset(0)
            }}
            placeholder="Search by name or slug…"
            className="min-h-11 w-full rounded-full border border-line bg-card px-4 py-2 text-sm text-ink placeholder:text-ink-muted sm:w-64"
          />
        </div>

        {message ? (
          <p className="mt-5 text-sm text-sage" role="status">
            {message}
          </p>
        ) : null}
        {statusMutation.isError ? (
          <p className="mt-5 text-sm text-red-700" role="alert">
            {statusMutation.error.message}
          </p>
        ) : null}

        {restaurantsQuery.isPending ? (
          <ApplicationsListSkeleton label="Loading restaurants…" />
        ) : restaurantsQuery.isError ? (
          <div className="mt-8 rounded-2xl border border-line bg-card p-6">
            <p className="text-sm text-red-700" role="alert">
              {restaurantsQuery.error.message}
            </p>
            <Button className="mt-4" onClick={() => void restaurantsQuery.refetch()}>
              Retry
            </Button>
          </div>
        ) : restaurants.length === 0 ? (
          <p className="mt-8 rounded-2xl border border-line bg-card p-6 text-ink-muted">
            No matching restaurants found.
          </p>
        ) : (
          <>
            <ul className="mt-8 space-y-4">
              {restaurants.map((restaurant) => (
                <li
                  key={restaurant.id}
                  className="rounded-2xl border border-line bg-card p-6"
                >
                  <div className="flex flex-wrap items-start justify-between gap-4">
                    <div>
                      <div className="flex flex-wrap items-center gap-2">
                        <h2 className="font-display text-xl font-semibold">
                          {restaurant.name}
                        </h2>
                        <span className="rounded-full border border-line bg-paper px-3 py-0.5 text-xs font-semibold capitalize text-ink">
                          {restaurant.status}
                        </span>
                      </div>
                      <p className="mt-1 text-xs text-ink-muted">
                        Slug: {restaurant.slug} · Members: {restaurant.member_count} · Orders:{' '}
                        {restaurant.order_count} · Menu available:{' '}
                        {restaurant.available_menu_items}/{restaurant.total_menu_items}
                      </p>
                      {restaurant.address ? (
                        <p className="mt-2 text-sm text-ink-muted">
                          Address: {restaurant.address}
                        </p>
                      ) : null}
                    </div>

                    <div className="flex flex-wrap gap-2">
                      {restaurant.status === 'approved' ? (
                        <Button
                          variant="ghost"
                          disabled={statusMutation.isPending}
                          onClick={() => handleTransition(restaurant, 'suspend')}
                        >
                          Suspend
                        </Button>
                      ) : restaurant.status === 'suspended' ? (
                        <Button
                          disabled={statusMutation.isPending}
                          onClick={() => handleTransition(restaurant, 'reactivate')}
                        >
                          Reactivate
                        </Button>
                      ) : restaurant.status === 'pending' ? (
                        <Link
                          className={buttonClassName('ghost')}
                          to="/admin/restaurant-applications"
                        >
                          Review application
                        </Link>
                      ) : null}
                    </div>
                  </div>
                </li>
              ))}
            </ul>

            {pageOffset > 0 || restaurants.length >= PAGE_SIZE ? (
              <div className="mt-6 flex flex-wrap items-center justify-between gap-3">
                <Button
                  variant="ghost"
                  disabled={pageOffset === 0 || restaurantsQuery.isFetching}
                  onClick={() => setPageOffset((current) => Math.max(0, current - PAGE_SIZE))}
                >
                  Previous page
                </Button>
                <Button
                  variant="ghost"
                  disabled={restaurants.length < PAGE_SIZE || restaurantsQuery.isFetching}
                  onClick={() => setPageOffset((current) => current + PAGE_SIZE)}
                >
                  Next page
                </Button>
              </div>
            ) : null}
          </>
        )}
      </Container>
    </AppShell>
  )
}
