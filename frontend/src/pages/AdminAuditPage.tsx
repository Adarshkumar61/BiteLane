import { useState } from 'react'
import { useQuery } from '@tanstack/react-query'
import { useOptionalAuth } from '@/auth/AuthContext'
import { AppShell } from '@/components/layout/AppShell'
import { Button } from '@/components/ui/Button'
import { Container } from '@/components/ui/Container'
import { ApplicationsListSkeleton } from '@/components/ui/Skeleton'
import { fetchAdminAudit } from '@/lib/api'
import type { AdminAuditCategory, AdminAuditTargetType } from '@/types'

const PAGE_SIZE = 50
const CATEGORY_OPTIONS: Array<{ value: AdminAuditCategory; label: string }> = [
  { value: 'all', label: 'All events' },
  { value: 'admin_action', label: 'Admin actions' },
  { value: 'order_status', label: 'Order status history' },
  { value: 'pickup_verification', label: 'Pickup verification events' },
  { value: 'webhook', label: 'Razorpay webhooks' },
]

const ADMIN_ACTION_OPTIONS: Array<{ value: string; label: string }> = [
  { value: '', label: 'All action types' },
  { value: 'restaurant_application.approve', label: 'Application approved' },
  { value: 'restaurant_application.reject', label: 'Application rejected' },
  { value: 'restaurant.suspend', label: 'Restaurant suspended' },
  { value: 'restaurant.reactivate', label: 'Restaurant reactivated' },
  { value: 'refund.initiate', label: 'Manual refund initiated' },
  { value: 'refund.retry', label: 'Pending refund retried' },
]

const TARGET_TYPE_OPTIONS: Array<{ value: '' | AdminAuditTargetType; label: string }> = [
  { value: '', label: 'All target types' },
  { value: 'restaurant', label: 'Restaurant' },
  { value: 'order', label: 'Order' },
  { value: 'refund', label: 'Refund' },
]

export function AdminAuditPage() {
  const auth = useOptionalAuth()
  const userId = auth?.session?.user.id ?? 'anonymous'
  const [category, setCategory] = useState<AdminAuditCategory>('all')
  const [actionType, setActionType] = useState('')
  const [targetType, setTargetType] = useState<'' | AdminAuditTargetType>('')
  const [search, setSearch] = useState('')
  const [dateFrom, setDateFrom] = useState('')
  const [dateTo, setDateTo] = useState('')
  const [pageOffset, setPageOffset] = useState(0)

  const auditQuery = useQuery({
    queryKey: [
      'admin',
      userId,
      'audit',
      category,
      actionType,
      targetType,
      search,
      dateFrom,
      dateTo,
      pageOffset,
    ],
    queryFn: ({ signal }) =>
      fetchAdminAudit({
        category,
        actionType: actionType || undefined,
        targetType: targetType || undefined,
        search: search || undefined,
        dateFrom: dateFrom || undefined,
        dateTo: dateTo || undefined,
        limit: PAGE_SIZE,
        offset: pageOffset,
        signal,
      }),
    retry: false,
  })

  const data = auditQuery.data
  const hasActiveFilters = Boolean(actionType || targetType || search || dateFrom || dateTo)

  return (
    <AppShell>
      <Container className="max-w-5xl py-12 sm:py-16">
        <div className="flex flex-wrap items-end justify-between gap-4">
          <div>
            <p className="text-xs font-semibold tracking-[0.18em] text-chili uppercase">
              Platform administration
            </p>
            <h1 className="mt-2 font-display text-3xl font-semibold">
              Audit history
            </h1>
            <p className="mt-2 text-ink-muted">
              Immutable admin action logs alongside persisted order transitions, pickup verifications, and Razorpay webhooks.
            </p>
          </div>
          <Button
            variant="ghost"
            disabled={auditQuery.isFetching}
            onClick={() => void auditQuery.refetch()}
          >
            {auditQuery.isFetching ? 'Refreshing…' : 'Refresh'}
          </Button>
        </div>

        <div className="mt-6 flex flex-wrap gap-2" role="group" aria-label="Filter audit events by category">
          {CATEGORY_OPTIONS.map((option) => (
            <Button
              key={option.value}
              variant={category === option.value ? 'primary' : 'ghost'}
              className="px-4 py-2 text-xs sm:text-sm"
              onClick={() => {
                setCategory(option.value)
                setPageOffset(0)
              }}
            >
              {option.label}
            </Button>
          ))}
        </div>

        <div className="mt-4 grid gap-3 sm:grid-cols-2 lg:grid-cols-4">
          <label className="block text-xs font-medium text-ink-muted">
            <span className="sr-only">Filter by action type</span>
            <select
              aria-label="Action type filter"
              value={actionType}
              onChange={(event) => {
                setActionType(event.target.value)
                setPageOffset(0)
              }}
              className="min-h-11 w-full rounded-full border border-line bg-card px-4 py-2 text-sm text-ink"
            >
              {ADMIN_ACTION_OPTIONS.map((option) => (
                <option key={option.value} value={option.value}>
                  {option.label}
                </option>
              ))}
            </select>
          </label>

          <label className="block text-xs font-medium text-ink-muted">
            <span className="sr-only">Filter by target type</span>
            <select
              aria-label="Target type filter"
              value={targetType}
              onChange={(event) => {
                setTargetType(event.target.value as '' | AdminAuditTargetType)
                setPageOffset(0)
              }}
              className="min-h-11 w-full rounded-full border border-line bg-card px-4 py-2 text-sm text-ink"
            >
              {TARGET_TYPE_OPTIONS.map((option) => (
                <option key={option.value} value={option.value}>
                  {option.label}
                </option>
              ))}
            </select>
          </label>

          <label className="block text-xs font-medium text-ink-muted">
            <span className="sr-only">Date from</span>
            <input
              type="date"
              aria-label="Date from"
              value={dateFrom}
              onChange={(event) => {
                setDateFrom(event.target.value)
                setPageOffset(0)
              }}
              className="min-h-11 w-full rounded-full border border-line bg-card px-4 py-2 text-sm text-ink"
            />
          </label>

          <label className="block text-xs font-medium text-ink-muted">
            <span className="sr-only">Date to</span>
            <input
              type="date"
              aria-label="Date to"
              value={dateTo}
              onChange={(event) => {
                setDateTo(event.target.value)
                setPageOffset(0)
              }}
              className="min-h-11 w-full rounded-full border border-line bg-card px-4 py-2 text-sm text-ink"
            />
          </label>
        </div>

        <div className="mt-3 flex flex-wrap items-center gap-3">
          <input
            type="search"
            aria-label="Search audit events"
            value={search}
            onChange={(event) => {
              setSearch(event.target.value)
              setPageOffset(0)
            }}
            placeholder="Search subject, reason, actor, or action…"
            className="min-h-11 w-full rounded-full border border-line bg-card px-4 py-2 text-sm text-ink placeholder:text-ink-muted sm:max-w-sm"
          />
          {hasActiveFilters ? (
            <Button
              variant="ghost"
              className="text-xs"
              onClick={() => {
                setActionType('')
                setTargetType('')
                setSearch('')
                setDateFrom('')
                setDateTo('')
                setPageOffset(0)
              }}
            >
              Clear filters
            </Button>
          ) : null}
        </div>

        {auditQuery.isPending ? (
          <ApplicationsListSkeleton label="Loading audit history…" />
        ) : auditQuery.isError ? (
          <div className="mt-8 rounded-2xl border border-line bg-card p-6">
            <p className="text-sm text-red-700" role="alert">
              {auditQuery.error.message}
            </p>
            <Button className="mt-4" onClick={() => void auditQuery.refetch()}>
              Retry
            </Button>
          </div>
        ) : data ? (
          <div className="mt-8 space-y-6">
            {data.historical_gap_notice || data.unsupported_sources.length > 0 ? (
              <div className="rounded-2xl border border-amber-300 bg-amber-50 p-4 text-xs text-amber-950">
                <p className="font-semibold">Audit coverage notice</p>
                {data.historical_gap_notice ? (
                  <p className="mt-1">{data.historical_gap_notice}</p>
                ) : null}
                {data.unsupported_sources.map((gap) => (
                  <p key={gap} className="mt-1">
                    {gap}
                  </p>
                ))}
              </div>
            ) : null}

            {data.events.length === 0 ? (
              <p className="rounded-2xl border border-line bg-card p-6 text-ink-muted">
                No audit events match the selected filters yet.
              </p>
            ) : (
              <>
                <ul className="space-y-3">
                  {data.events.map((event) => (
                    <li key={event.id} className="rounded-2xl border border-line bg-card p-5">
                      <div className="flex flex-wrap items-center justify-between gap-2">
                        <span className="font-semibold text-ink">
                          {event.subject} · {event.event_name}
                        </span>
                        <span className="rounded-full border border-line bg-paper px-3 py-0.5 text-xs font-medium text-ink-muted">
                          {event.category.replace(/_/g, ' ')}
                        </span>
                      </div>
                      <p className="mt-1.5 text-sm text-ink-muted">{event.detail}</p>
                      {event.target_type || event.previous_state || event.new_state ? (
                        <p className="mt-1 text-xs text-ink-muted">
                          {event.target_type ? `Target: ${event.target_type}` : ''}
                          {event.target_id ? ` (${event.target_id})` : ''}
                          {event.previous_state && event.new_state
                            ? ` · State: ${event.previous_state} -> ${event.new_state}`
                            : ''}
                        </p>
                      ) : null}
                      {event.reason ? (
                        <p className="mt-1 text-xs text-ink-muted">Reason: {event.reason}</p>
                      ) : null}
                      <p className="mt-1 text-xs text-ink-muted">
                        Recorded: {new Date(event.occurred_at).toLocaleString()}
                        {event.actor_label
                          ? ` · Actor: ${event.actor_label}`
                          : event.actor_id
                            ? ` · Actor ID: ${event.actor_id}`
                            : ''}
                      </p>
                    </li>
                  ))}
                </ul>

                {pageOffset > 0 || data.has_more ? (
                  <div className="flex flex-wrap items-center justify-between gap-3">
                    <Button
                      variant="ghost"
                      disabled={pageOffset === 0 || auditQuery.isFetching}
                      onClick={() => setPageOffset((current) => Math.max(0, current - PAGE_SIZE))}
                    >
                      Previous page
                    </Button>
                    <Button
                      variant="ghost"
                      disabled={!data.has_more || auditQuery.isFetching}
                      onClick={() => setPageOffset((current) => current + PAGE_SIZE)}
                    >
                      Next page
                    </Button>
                  </div>
                ) : null}
              </>
            )}
          </div>
        ) : null}
      </Container>
    </AppShell>
  )
}
