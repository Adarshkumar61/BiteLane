import { useState } from 'react'
import { useQuery } from '@tanstack/react-query'
import { useOptionalAuth } from '@/auth/AuthContext'
import { AppShell } from '@/components/layout/AppShell'
import { Button } from '@/components/ui/Button'
import { Container } from '@/components/ui/Container'
import { ApplicationsListSkeleton } from '@/components/ui/Skeleton'
import { fetchAdminAudit } from '@/lib/api'
import type { AdminAuditCategory } from '@/types'

const CATEGORY_OPTIONS: Array<{ value: AdminAuditCategory; label: string }> = [
  { value: 'all', label: 'All events' },
  { value: 'order_status', label: 'Order status history' },
  { value: 'pickup_verification', label: 'Pickup verification events' },
  { value: 'webhook', label: 'Razorpay webhooks' },
]

export function AdminAuditPage() {
  const auth = useOptionalAuth()
  const userId = auth?.session?.user.id ?? 'anonymous'
  const [category, setCategory] = useState<AdminAuditCategory>('all')

  const auditQuery = useQuery({
    queryKey: ['admin', userId, 'audit', category],
    queryFn: ({ signal }) => fetchAdminAudit({ category, limit: 50, signal }),
    retry: false,
  })

  const data = auditQuery.data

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
              Persisted operational logs across order status history, pickup verification events, and webhook outcomes.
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
              onClick={() => setCategory(option.value)}
            >
              {option.label}
            </Button>
          ))}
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
            {data.unsupported_sources.length > 0 ? (
              <div className="rounded-2xl border border-amber-300 bg-amber-50 p-4 text-xs text-amber-950">
                <p className="font-semibold">Audit coverage notice</p>
                {data.unsupported_sources.map((gap) => (
                  <p key={gap} className="mt-1">
                    {gap}
                  </p>
                ))}
              </div>
            ) : null}

            {data.events.length === 0 ? (
              <p className="rounded-2xl border border-line bg-card p-6 text-ink-muted">
                No audit events recorded for this category yet.
              </p>
            ) : (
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
                    <p className="mt-1 text-xs text-ink-muted">
                      Recorded: {new Date(event.occurred_at).toLocaleString()}
                      {event.actor_id ? ` · Actor ID: ${event.actor_id}` : ''}
                    </p>
                  </li>
                ))}
              </ul>
            )}
          </div>
        ) : null}
      </Container>
    </AppShell>
  )
}
