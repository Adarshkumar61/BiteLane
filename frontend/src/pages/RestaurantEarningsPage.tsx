import { useState } from 'react'
import { useQuery } from '@tanstack/react-query'
import { Link, useParams } from 'react-router-dom'
import { useOptionalAuth } from '@/auth/AuthContext'
import { AppShell } from '@/components/layout/AppShell'
import { Button, buttonClassName } from '@/components/ui/Button'
import { Container } from '@/components/ui/Container'
import { AccountProfileSkeleton } from '@/components/ui/Skeleton'
import {
  fetchMyRestaurants,
  fetchVendorEarningsLedger,
  fetchVendorEarningsSummary,
  fetchVendorPayoutDetail,
  fetchVendorPayouts,
} from '@/lib/api'
import { formatRupees } from '@/lib/money'
import type { VendorLedgerFilter } from '@/types'

const FILTER_OPTIONS: { value: VendorLedgerFilter; label: string }[] = [
  { value: 'all', label: 'All' },
  { value: 'earnings', label: 'Earnings' },
  { value: 'pending', label: 'Pending' },
  { value: 'paid', label: 'Paid' },
  { value: 'adjustments', label: 'Refunds & adjustments' },
]

function ledgerStatusBadge(status: string): { label: string; className: string } {
  switch (status) {
    case 'paid':
    case 'available':
      return {
        label: status === 'paid' ? 'PAID' : 'AVAILABLE',
        className: 'border-emerald-300 bg-emerald-50 text-emerald-900',
      }
    case 'pending_payout':
    case 'blocked':
      return {
        label: status === 'pending_payout' ? 'PENDING PAYOUT' : 'ON HOLD',
        className: 'border-amber-300 bg-amber-50 text-amber-900',
      }
    default:
      return {
        label: 'REFUND / ADJUSTMENT',
        className: 'border-red-300 bg-red-50 text-red-900',
      }
  }
}

function batchStatusBadge(status: string): { label: string; className: string } {
  switch (status) {
    case 'paid':
      return { label: 'PAID', className: 'border-emerald-300 bg-emerald-50 text-emerald-900' }
    case 'draft':
    case 'pending_payment':
      return { label: 'PENDING PAYOUT', className: 'border-amber-300 bg-amber-50 text-amber-900' }
    default:
      return {
        label: status.toUpperCase(),
        className: 'border-red-300 bg-red-50 text-red-900',
      }
  }
}

function formatShortDate(iso: string): string {
  try {
    return new Date(iso).toLocaleDateString('en-IN', {
      day: '2-digit',
      month: 'short',
      year: 'numeric',
    })
  } catch {
    return iso
  }
}

export function RestaurantEarningsPage() {
  const { restaurantId = '' } = useParams()
  const auth = useOptionalAuth()
  const userId = auth?.session?.user.id ?? 'anonymous'
  const [filter, setFilter] = useState<VendorLedgerFilter>('all')
  const [limit, setLimit] = useState(20)
  const [selectedBatchId, setSelectedBatchId] = useState<string | null>(null)

  const membershipsQuery = useQuery({
    queryKey: ['restaurants', userId, 'mine'],
    queryFn: ({ signal }) => fetchMyRestaurants({ signal }),
    retry: false,
  })
  const membership = membershipsQuery.data?.find((m) => m.id === restaurantId) ?? null
  const isStaff = membership?.role === 'staff'

  const summaryQuery = useQuery({
    queryKey: ['vendor-earnings', userId, restaurantId, 'summary'],
    queryFn: ({ signal }) => fetchVendorEarningsSummary(restaurantId, { signal }),
    enabled: Boolean(restaurantId && membership && !isStaff),
    retry: false,
  })

  const ledgerQuery = useQuery({
    queryKey: ['vendor-earnings', userId, restaurantId, 'ledger', filter, limit],
    queryFn: ({ signal }) =>
      fetchVendorEarningsLedger(restaurantId, { filter, limit, offset: 0, signal }),
    enabled: Boolean(restaurantId && membership && !isStaff),
    retry: false,
  })

  const payoutsQuery = useQuery({
    queryKey: ['vendor-earnings', userId, restaurantId, 'payouts'],
    queryFn: ({ signal }) => fetchVendorPayouts(restaurantId, { limit: 15, offset: 0, signal }),
    enabled: Boolean(restaurantId && membership && !isStaff),
    retry: false,
  })

  const batchDetailQuery = useQuery({
    queryKey: ['vendor-earnings', userId, restaurantId, 'payout-detail', selectedBatchId],
    queryFn: ({ signal }) =>
      fetchVendorPayoutDetail(restaurantId, selectedBatchId ?? '', { signal }),
    enabled: Boolean(restaurantId && membership && selectedBatchId && !isStaff),
    retry: false,
  })

  const summary = summaryQuery.data

  if (isStaff) {
    return (
      <AppShell>
        <Container className="max-w-3xl py-10">
          <div className="rounded-2xl border border-line bg-card p-6">
            <h1 className="font-display text-2xl font-semibold">Earnings access restricted</h1>
            <p className="mt-2 text-sm text-ink-muted">
              Store earnings and payout history are restricted to restaurant owners and managers.
            </p>
            <Link to="/restaurants" className={buttonClassName('primary', 'mt-4')}>
              Back to dashboard
            </Link>
          </div>
        </Container>
      </AppShell>
    )
  }

  return (
    <AppShell>
      <Container className="max-w-4xl py-6 sm:py-10">
        <div className="flex flex-wrap items-center justify-between gap-3">
          <div>
            <p className="text-xs font-semibold tracking-[0.16em] text-chili uppercase">
              Vendor earnings
            </p>
            <h1 className="mt-1 font-display text-2xl font-semibold sm:text-3xl">
              {membership?.name ?? 'Earnings & payouts'}
            </h1>
          </div>
          <Link to="/restaurants" className={buttonClassName('ghost', 'min-h-11')}>
            ← Dashboard
          </Link>
        </div>

        {summaryQuery.isPending ? (
          <div className="mt-6">
            <AccountProfileSkeleton label="Loading earnings…" />
          </div>
        ) : summaryQuery.isError ? (
          <div className="mt-6 rounded-2xl border border-red-200 bg-card p-5">
            <p className="text-sm text-red-700" role="alert">
              {summaryQuery.error.message || 'Could not load earnings summary.'}
            </p>
            <Button className="mt-3 min-h-11" onClick={() => void summaryQuery.refetch()}>
              Retry
            </Button>
          </div>
        ) : summary ? (
          <div className="mt-6 space-y-6">
            {/* Primary balance focus */}
            <section
              aria-label="Available balance"
              className="rounded-2xl border border-chili/30 bg-card p-5 shadow-sm"
            >
              <p className="text-xs font-semibold tracking-wide text-ink-muted uppercase">
                Available to receive
              </p>
              <p className="mt-1 font-display text-3xl font-bold text-ink sm:text-4xl">
                {formatRupees(summary.available_to_receive)}
              </p>
              <p className="mt-1.5 text-xs text-ink-muted">
                Net payable from {summary.eligible_order_count} completed{' '}
                {summary.eligible_order_count === 1 ? 'order' : 'orders'} after BiteLane platform fee and adjustments.
              </p>
              {Number(summary.carry_forward_deficit) > 0 ? (
                <p className="mt-2 rounded-xl border border-red-200 bg-red-50 px-3 py-2 text-xs text-red-900">
                  Negative carry-forward balance: −{formatRupees(summary.carry_forward_deficit)} from post-payout refunds. Offset automatically by future completed orders.
                </p>
              ) : null}
              {Number(summary.blocked_amount) > 0 ? (
                <p className="mt-2 rounded-xl border border-amber-200 bg-amber-50 px-3 py-2 text-xs text-amber-900">
                  On hold for pending refund/reconciliation: {formatRupees(summary.blocked_amount)}.
                </p>
              ) : null}
            </section>

            {/* Three smaller summary cards */}
            <section
              aria-label="Earnings summary breakdown"
              className="grid grid-cols-1 gap-3 sm:grid-cols-3"
            >
              <div className="rounded-2xl border border-line bg-card p-4">
                <p className="text-xs font-medium text-ink-muted">Pending payout</p>
                <p className="mt-1 font-display text-xl font-semibold text-ink">
                  {formatRupees(summary.pending_payout)}
                </p>
                <p className="mt-1 text-[11px] text-ink-muted">
                  Reserved in active admin batches
                </p>
              </div>
              <div className="rounded-2xl border border-line bg-card p-4">
                <p className="text-xs font-medium text-ink-muted">Total earned</p>
                <p className="mt-1 font-display text-xl font-semibold text-ink">
                  {formatRupees(summary.total_earned)}
                </p>
                <p className="mt-1 text-[11px] text-ink-muted">
                  Gross {formatRupees(summary.total_gross_earned)} − Fee {formatRupees(summary.total_commission_deducted)}
                </p>
              </div>
              <div className="rounded-2xl border border-line bg-card p-4">
                <p className="text-xs font-medium text-ink-muted">Total already paid</p>
                <p className="mt-1 font-display text-xl font-semibold text-ink">
                  {formatRupees(summary.total_paid)}
                </p>
                <p className="mt-1 text-[11px] text-ink-muted">
                  Confirmed UPI / bank transfers
                </p>
              </div>
            </section>

            {/* Recent transactions */}
            <section aria-label="Transaction history" className="space-y-3">
              <div className="flex flex-wrap items-center justify-between gap-2">
                <h2 className="font-display text-xl font-semibold">Transactions</h2>
              </div>

              <div className="flex flex-wrap gap-2" role="tablist" aria-label="Transaction filters">
                {FILTER_OPTIONS.map((opt) => (
                  <button
                    key={opt.value}
                    type="button"
                    role="tab"
                    aria-selected={filter === opt.value}
                    onClick={() => {
                      setFilter(opt.value)
                      setLimit(20)
                    }}
                    className={`min-h-11 rounded-full border px-3.5 py-2 text-xs font-semibold transition ${
                      filter === opt.value
                        ? 'border-chili bg-chili text-white'
                        : 'border-line bg-card text-ink hover:border-ink/40'
                    }`}
                  >
                    {opt.label}
                  </button>
                ))}
              </div>

              {ledgerQuery.isPending ? (
                <AccountProfileSkeleton label="Loading transactions…" />
              ) : ledgerQuery.isError ? (
                <div className="rounded-2xl border border-red-200 bg-card p-4">
                  <p className="text-sm text-red-700" role="alert">
                    {ledgerQuery.error.message || 'Could not load transactions.'}
                  </p>
                  <Button className="mt-3 min-h-11" onClick={() => void ledgerQuery.refetch()}>
                    Retry
                  </Button>
                </div>
              ) : !ledgerQuery.data || ledgerQuery.data.items.length === 0 ? (
                <div className="rounded-2xl border border-line bg-card p-5 text-sm text-ink-muted">
                  No ledger transactions match this filter yet.
                </div>
              ) : (
                <ul className="space-y-2.5">
                  {ledgerQuery.data.items.map((item) => {
                    const badge = ledgerStatusBadge(item.status)
                    const isPositive = Number(item.net_amount) >= 0
                    return (
                      <li
                        key={item.id}
                        className="rounded-2xl border border-line bg-card p-4"
                      >
                        <div className="flex items-start justify-between gap-3">
                          <div className="min-w-0 flex-1">
                            <p className="break-words text-sm font-semibold text-ink">
                              {item.reference_label}
                            </p>
                            <p className="mt-0.5 break-words text-xs text-ink-muted">{item.explanation}</p>
                            <p className="mt-1 break-words text-[11px] text-ink-muted">
                              {formatShortDate(item.created_at)}
                              {item.batch_reference ? ` · Batch ${item.batch_reference}` : ''}
                            </p>
                            {item.reason ? (
                              <p className="mt-1 break-words text-xs text-red-800">Reason: {item.reason}</p>
                            ) : null}
                          </div>
                          <div className="shrink-0 text-right">
                            <p
                              className={`font-display text-base font-bold ${
                                isPositive ? 'text-emerald-800' : 'text-red-700'
                              }`}
                            >
                              {isPositive ? `+${formatRupees(item.net_amount)}` : formatRupees(item.net_amount)}
                            </p>
                            <span
                              className={`mt-1 inline-block rounded-full border px-2 py-0.5 text-[10px] font-semibold ${badge.className}`}
                            >
                              {badge.label}
                            </span>
                          </div>
                        </div>
                      </li>
                    )
                  })}
                </ul>
              )}

              {ledgerQuery.data?.has_more ? (
                <Button
                  variant="secondary"
                  className="w-full min-h-11"
                  onClick={() => setLimit((prev) => prev + 20)}
                >
                  Load more transactions
                </Button>
              ) : null}
            </section>

            {/* Payout batches history & details */}
            <section aria-label="Payout history" className="space-y-3">
              <h2 className="font-display text-xl font-semibold">Payouts</h2>
              {payoutsQuery.isPending ? (
                <AccountProfileSkeleton label="Loading payouts…" />
              ) : payoutsQuery.isError ? (
                <div className="rounded-2xl border border-red-200 bg-card p-5">
                  <p className="text-sm text-red-700" role="alert">
                    {payoutsQuery.error.message || 'Could not load payout history.'}
                  </p>
                  <Button
                    className="mt-3 min-h-11"
                    disabled={payoutsQuery.isFetching}
                    onClick={() => void payoutsQuery.refetch()}
                  >
                    Retry payouts
                  </Button>
                </div>
              ) : !payoutsQuery.data || payoutsQuery.data.length === 0 ? (
                <div className="rounded-2xl border border-line bg-card p-5 text-sm text-ink-muted">
                  No payout batches have been created yet.
                </div>
              ) : (
                <ul className="space-y-2.5">
                  {payoutsQuery.data.map((batch) => {
                    const badge = batchStatusBadge(batch.status)
                    const isExpanded = selectedBatchId === batch.id
                    return (
                      <li key={batch.id} className="rounded-2xl border border-line bg-card p-4">
                        <div className="flex flex-wrap items-start justify-between gap-3">
                          <div className="min-w-0 flex-1">
                            <p className="break-all font-mono text-sm font-semibold text-ink">
                              {batch.batch_reference}
                            </p>
                            <p className="mt-0.5 text-xs text-ink-muted">
                              {batch.order_count} {batch.order_count === 1 ? 'order' : 'orders'} ·{' '}
                              {batch.paid_at
                                ? `Paid ${formatShortDate(batch.paid_at)}`
                                : `Created ${formatShortDate(batch.created_at)}`}
                            </p>
                            {batch.status === 'paid' && batch.payment_reference ? (
                              <p className="mt-1 break-words text-xs text-ink">
                                Method:{' '}
                                <span className="uppercase">{batch.payment_method}</span> · Ref:{' '}
                                <span className="break-all font-mono font-semibold">{batch.payment_reference}</span>
                              </p>
                            ) : batch.status === 'pending_payment' || batch.status === 'draft' ? (
                              <p className="mt-1 text-xs text-amber-800">
                                Reserved for manual UPI / bank transfer by BiteLane admin.
                              </p>
                            ) : batch.failure_reason ? (
                              <p className="mt-1 text-xs text-red-700">
                                {batch.failure_reason}
                              </p>
                            ) : null}
                          </div>
                          <div className="text-right">
                            <p className="font-display text-lg font-bold text-ink">
                              {formatRupees(batch.total_amount)}
                            </p>
                            <span
                              className={`mt-1 inline-block rounded-full border px-2.5 py-0.5 text-[10px] font-semibold ${badge.className}`}
                            >
                              {badge.label}
                            </span>
                          </div>
                        </div>

                        <div className="mt-3">
                          <Button
                            variant="ghost"
                            className="min-h-11 px-3 text-xs"
                            onClick={() =>
                              setSelectedBatchId(isExpanded ? null : batch.id)
                            }
                          >
                            {isExpanded ? 'Hide included orders' : 'View payout details'}
                          </Button>
                        </div>

                        {isExpanded && batchDetailQuery.data?.id === batch.id ? (
                          <div className="mt-3 border-t border-line pt-3">
                            <ul className="space-y-1.5 text-xs">
                              {batchDetailQuery.data.items.map((entry) => (
                                <li
                                  key={entry.ledger_entry_id}
                                  className="flex items-center justify-between gap-2"
                                >
                                  <span className="text-ink-muted">
                                    {entry.order_number ? `Order #${entry.order_number}` : entry.reason ?? entry.entry_type}
                                  </span>
                                  <span className="font-semibold text-ink">
                                    {formatRupees(entry.net_amount)}
                                  </span>
                                </li>
                              ))}
                            </ul>
                          </div>
                        ) : null}
                      </li>
                    )
                  })}
                </ul>
              )}
            </section>
          </div>
        ) : null}
      </Container>
    </AppShell>
  )
}
