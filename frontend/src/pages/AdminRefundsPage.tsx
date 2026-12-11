import { useState } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { useOptionalAuth } from '@/auth/AuthContext'
import { AppShell } from '@/components/layout/AppShell'
import { Button } from '@/components/ui/Button'
import { Container } from '@/components/ui/Container'
import { ApplicationsListSkeleton } from '@/components/ui/Skeleton'
import { fetchAdminRefundsAndCommissions, retryAdminRefund } from '@/lib/api'
import { formatRupees } from '@/lib/money'

const PAGE_SIZE = 50
type RefundFilter = 'all' | 'pending' | 'processed' | 'failed' | 'reconciliation_required'

export function AdminRefundsPage() {
  const auth = useOptionalAuth()
  const userId = auth?.session?.user.id ?? 'anonymous'
  const queryClient = useQueryClient()
  const [refundFilter, setRefundFilter] = useState<RefundFilter>('all')
  const [pageOffset, setPageOffset] = useState(0)
  const [retryingRefundId, setRetryingRefundId] = useState<string | null>(null)
  const [message, setMessage] = useState<string | null>(null)

  const ledgerQuery = useQuery({
    queryKey: ['admin', userId, 'refunds', refundFilter, pageOffset],
    queryFn: ({ signal }) =>
      fetchAdminRefundsAndCommissions({
        refundStatus: refundFilter === 'all' ? undefined : refundFilter,
        limit: PAGE_SIZE,
        offset: pageOffset,
        signal,
      }),
    retry: false,
  })

  const retryMutation = useMutation({
    mutationFn: (refundId: string) => retryAdminRefund(refundId),
    onSuccess: async (updated) => {
      setMessage(`Refund retry completed with status: ${updated.status}.`)
      await Promise.all([
        queryClient.invalidateQueries({ queryKey: ['admin', userId, 'refunds'] }),
        queryClient.invalidateQueries({ queryKey: ['admin', userId, 'orders'] }),
        queryClient.invalidateQueries({ queryKey: ['admin', userId, 'overview'] }),
        queryClient.invalidateQueries({ queryKey: ['admin', userId, 'audit'] }),
      ])
    },
    onSettled: () => {
      setRetryingRefundId(null)
    },
  })

  const data = ledgerQuery.data

  return (
    <AppShell>
      <Container className="max-w-5xl py-12 sm:py-16">
        <div className="flex flex-wrap items-end justify-between gap-4">
          <div>
            <p className="text-xs font-semibold tracking-[0.18em] text-chili uppercase">
              Platform administration
            </p>
            <h1 className="mt-2 font-display text-3xl font-semibold">
              Refunds and settlements
            </h1>
            <p className="mt-2 text-ink-muted">
              Review customer refunds, retry stalled refund attempts, and track recorded commission entries.
            </p>
          </div>
          <Button
            variant="ghost"
            disabled={ledgerQuery.isFetching}
            onClick={() => void ledgerQuery.refetch()}
          >
            {ledgerQuery.isFetching ? 'Refreshing…' : 'Refresh'}
          </Button>
        </div>

        <div className="mt-6 flex flex-wrap gap-2" role="group" aria-label="Filter refunds by status">
          {(
            [
              { value: 'all', label: 'All refunds' },
              { value: 'pending', label: 'Pending' },
              { value: 'processed', label: 'Processed' },
              { value: 'failed', label: 'Failed' },
              { value: 'reconciliation_required', label: 'Reconciliation required' },
            ] as const
          ).map((option) => (
            <Button
              key={option.value}
              variant={refundFilter === option.value ? 'primary' : 'ghost'}
              className="px-4 py-2 text-xs sm:text-sm"
              onClick={() => {
                setRefundFilter(option.value)
                setPageOffset(0)
              }}
            >
              {option.label}
            </Button>
          ))}
        </div>

        {message ? (
          <p className="mt-5 text-sm text-sage" role="status">
            {message}
          </p>
        ) : null}
        {retryMutation.isError ? (
          <p className="mt-5 text-sm text-red-700" role="alert">
            {retryMutation.error.message}
          </p>
        ) : null}

        {ledgerQuery.isPending ? (
          <ApplicationsListSkeleton label="Loading refunds and commission ledger…" />
        ) : ledgerQuery.isError ? (
          <div className="mt-8 rounded-2xl border border-line bg-card p-6">
            <p className="text-sm text-red-700" role="alert">
              {ledgerQuery.error.message}
            </p>
            <Button className="mt-4" onClick={() => void ledgerQuery.refetch()}>
              Retry
            </Button>
          </div>
        ) : data ? (
          <div className="mt-8 space-y-8">
            <section className="rounded-2xl border border-amber-300 bg-amber-50 p-5 text-amber-950">
              <p className="text-sm font-semibold">
                Settlement ledger mode ({data.settlement_status.settlement_mode})
              </p>
              <p className="mt-1 text-sm">{data.settlement_status.message}</p>
              <p className="mt-2 text-xs font-medium">
                Gross commission: {formatRupees(data.commission_summary.gross_commission)} ·
                Reversed: {formatRupees(data.commission_summary.reversed_commission)} · Net:{' '}
                {formatRupees(data.commission_summary.net_commission)}
              </p>
            </section>

            <section>
              <h2 className="font-display text-2xl font-semibold">Refund records</h2>
              {data.refunds.length === 0 ? (
                <p className="mt-4 rounded-2xl border border-line bg-card p-6 text-ink-muted">
                  No refunds match this filter.
                </p>
              ) : (
                <ul className="mt-4 space-y-3">
                  {data.refunds.map((refund) => (
                    <li key={refund.id} className="rounded-2xl border border-line bg-card p-5">
                      <div className="flex flex-wrap items-start justify-between gap-3">
                        <div>
                          <p className="font-semibold">
                            {refund.order_number} · {refund.restaurant_name} ·{' '}
                            {formatRupees(refund.amount)}
                          </p>
                          <p className="mt-1 text-xs text-ink-muted">
                            Source: {refund.source} · Attempts: {refund.attempt_count} · Updated{' '}
                            {new Date(refund.updated_at).toLocaleString()}
                            {refund.provider_error_code ? ` · Error: ${refund.provider_error_code}` : ''}
                          </p>
                          <p className="mt-2 text-sm text-ink-muted">{refund.reason}</p>
                          {!refund.retry_eligible && refund.retry_ineligible_reason && refund.status !== 'processed' ? (
                            <p className="mt-2 text-xs text-ink-muted">
                              Retry unavailable: {refund.retry_ineligible_reason}
                            </p>
                          ) : null}
                        </div>
                        <div className="flex flex-wrap items-center gap-2">
                          {refund.reconciliation_required ? (
                            <span className="rounded-full border border-amber-300 bg-amber-50 px-3 py-1 text-xs font-semibold text-amber-950">
                              Reconciliation required
                            </span>
                          ) : null}
                          <span className="rounded-full border border-line bg-paper px-3 py-1 text-xs font-semibold capitalize">
                            {refund.status.replace(/_/g, ' ')}
                          </span>
                          {refund.retry_eligible ? (
                            <Button
                              variant="secondary"
                              disabled={retryMutation.isPending}
                              onClick={() => {
                                if (retryMutation.isPending) {
                                  return
                                }
                                setMessage(null)
                                setRetryingRefundId(refund.id)
                                retryMutation.mutate(refund.id)
                              }}
                            >
                              {retryMutation.isPending && retryingRefundId === refund.id
                                ? 'Retrying…'
                                : 'Retry refund'}
                            </Button>
                          ) : null}
                        </div>
                      </div>
                    </li>
                  ))}
                </ul>
              )}
              {pageOffset > 0 || data.refunds.length >= PAGE_SIZE || data.commissions.length >= PAGE_SIZE ? (
                <div className="mt-4 flex flex-wrap items-center justify-between gap-3">
                  <Button
                    variant="ghost"
                    disabled={pageOffset === 0 || ledgerQuery.isFetching}
                    onClick={() => setPageOffset((current) => Math.max(0, current - PAGE_SIZE))}
                  >
                    Previous page
                  </Button>
                  <Button
                    variant="ghost"
                    disabled={
                      (data.refunds.length < PAGE_SIZE && data.commissions.length < PAGE_SIZE) ||
                      ledgerQuery.isFetching
                    }
                    onClick={() => setPageOffset((current) => current + PAGE_SIZE)}
                  >
                    Next page
                  </Button>
                </div>
              ) : null}
            </section>

            <section>
              <h2 className="font-display text-2xl font-semibold">
                Commission ledger
              </h2>
              {data.commissions.length === 0 ? (
                <p className="mt-4 rounded-2xl border border-line bg-card p-6 text-ink-muted">
                  No commission ledger entries recorded yet.
                </p>
              ) : (
                <ul className="mt-4 space-y-3">
                  {data.commissions.map((entry) => (
                    <li
                      key={entry.id}
                      className="flex flex-wrap items-center justify-between gap-4 rounded-2xl border border-line bg-card p-5"
                    >
                      <div>
                        <p className="font-semibold">
                          {entry.order_number} · {entry.restaurant_name}
                        </p>
                        <p className="mt-1 text-xs text-ink-muted">
                          {entry.entry_type.replace(/_/g, ' ')}
                          {entry.description ? ` · ${entry.description}` : ''}
                        </p>
                      </div>
                      <span className="font-semibold">
                        {entry.entry_type === 'commission_reversal' ? '-' : '+'}
                        {formatRupees(entry.amount)}
                      </span>
                    </li>
                  ))}
                </ul>
              )}
            </section>
          </div>
        ) : null}
      </Container>
    </AppShell>
  )
}
