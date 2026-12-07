import { useState } from 'react'
import { useQuery } from '@tanstack/react-query'
import { useOptionalAuth } from '@/auth/AuthContext'
import { AppShell } from '@/components/layout/AppShell'
import { Button } from '@/components/ui/Button'
import { Container } from '@/components/ui/Container'
import { ApplicationsListSkeleton } from '@/components/ui/Skeleton'
import { fetchAdminCustomers } from '@/lib/api'

const PAGE_SIZE = 50
type CustomerFilter = 'all' | 'active' | 'disabled'

export function AdminCustomersPage() {
  const auth = useOptionalAuth()
  const userId = auth?.session?.user.id ?? 'anonymous'
  const [statusFilter, setStatusFilter] = useState<CustomerFilter>('all')
  const [search, setSearch] = useState('')
  const [pageOffset, setPageOffset] = useState(0)

  const customersQuery = useQuery({
    queryKey: ['admin', userId, 'customers', statusFilter, search, pageOffset],
    queryFn: ({ signal }) =>
      fetchAdminCustomers({
        status: statusFilter,
        search,
        limit: PAGE_SIZE,
        offset: pageOffset,
        signal,
      }),
    retry: false,
  })

  const customers = customersQuery.data ?? []

  return (
    <AppShell>
      <Container className="max-w-5xl py-12 sm:py-16">
        <div className="flex flex-wrap items-end justify-between gap-4">
          <div>
            <p className="text-xs font-semibold tracking-[0.18em] text-chili uppercase">
              Platform administration
            </p>
            <h1 className="mt-2 font-display text-3xl font-semibold">Customers</h1>
            <p className="mt-2 text-ink-muted">
              Customer account summaries and order activity. Private phone numbers, street addresses, and auth secrets are never exposed here.
            </p>
          </div>
          <Button
            variant="ghost"
            disabled={customersQuery.isFetching}
            onClick={() => void customersQuery.refetch()}
          >
            {customersQuery.isFetching ? 'Refreshing…' : 'Refresh'}
          </Button>
        </div>

        <div className="mt-6 flex flex-wrap items-center justify-between gap-3">
          <div className="flex flex-wrap gap-2" role="group" aria-label="Filter customers by status">
            {(
              [
                { value: 'all', label: 'All' },
                { value: 'active', label: 'Active' },
                { value: 'disabled', label: 'Disabled' },
              ] as const
            ).map((option) => (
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
            aria-label="Search customers"
            value={search}
            onChange={(event) => {
              setSearch(event.target.value)
              setPageOffset(0)
            }}
            placeholder="Search by name or email…"
            className="min-h-11 w-full rounded-full border border-line bg-card px-4 py-2 text-sm text-ink placeholder:text-ink-muted sm:w-64"
          />
        </div>

        {customersQuery.isPending ? (
          <ApplicationsListSkeleton label="Loading customers…" />
        ) : customersQuery.isError ? (
          <div className="mt-8 rounded-2xl border border-line bg-card p-6">
            <p className="text-sm text-red-700" role="alert">
              {customersQuery.error.message}
            </p>
            <Button className="mt-4" onClick={() => void customersQuery.refetch()}>
              Retry
            </Button>
          </div>
        ) : customers.length === 0 ? (
          <p className="mt-8 rounded-2xl border border-line bg-card p-6 text-ink-muted">
            No matching customer records found.
          </p>
        ) : (
          <>
            <ul className="mt-8 space-y-3">
              {customers.map((customer) => (
                <li
                  key={customer.id}
                  className="flex flex-wrap items-center justify-between gap-4 rounded-2xl border border-line bg-card p-5"
                >
                  <div>
                    <p className="font-semibold text-ink">
                      {customer.full_name || 'Unnamed customer'}{' '}
                      {customer.email ? (
                        <span className="font-normal text-ink-muted">
                          ({customer.email})
                        </span>
                      ) : null}
                    </p>
                    <p className="mt-1 text-xs text-ink-muted">
                      Orders: {customer.order_count} · Profile:{' '}
                      {customer.profile_completed ? 'Complete' : 'Incomplete'}
                      {customer.default_location_type
                        ? ` · Default: ${customer.default_location_type}`
                        : ''}
                    </p>
                  </div>
                  <span
                    className={`rounded-full border px-3 py-1 text-xs font-semibold ${
                      customer.disabled_at
                        ? 'border-red-200 bg-red-50 text-red-900'
                        : 'border-sage/30 bg-sage/10 text-sage'
                    }`}
                  >
                    {customer.disabled_at ? 'Disabled' : 'Active'}
                  </span>
                </li>
              ))}
            </ul>

            {pageOffset > 0 || customers.length >= PAGE_SIZE ? (
              <div className="mt-6 flex flex-wrap items-center justify-between gap-3">
                <Button
                  variant="ghost"
                  disabled={pageOffset === 0 || customersQuery.isFetching}
                  onClick={() => setPageOffset((current) => Math.max(0, current - PAGE_SIZE))}
                >
                  Previous page
                </Button>
                <Button
                  variant="ghost"
                  disabled={customers.length < PAGE_SIZE || customersQuery.isFetching}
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
