import { useState } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { useOptionalAuth } from '@/auth/AuthContext'
import { AppShell } from '@/components/layout/AppShell'
import { Button } from '@/components/ui/Button'
import { Container } from '@/components/ui/Container'
import { AccountProfileSkeleton } from '@/components/ui/Skeleton'
import {
  cancelAdminPayoutBatch,
  confirmAdminPayoutBatchPayment,
  createAdminPayoutBatch,
  failAdminPayoutBatch,
  fetchAdminPayoutAuditLogs,
  fetchAdminPayoutBatches,
  fetchAdminPayoutOverview,
  fetchAdminVendorPayoutPreview,
} from '@/lib/api'
import { formatRupees } from '@/lib/money'
import type { PayoutPaymentMethod } from '@/types'

function statusBadge(status: string): string {
  switch (status) {
    case 'paid':
      return 'border-emerald-300 bg-emerald-50 text-emerald-900'
    case 'pending_payment':
    case 'draft':
      return 'border-amber-300 bg-amber-50 text-amber-900'
    default:
      return 'border-red-300 bg-red-50 text-red-900'
  }
}

function formatDate(iso: string | null): string {
  if (!iso) return 'Never'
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

export function AdminPayoutsPage() {
  const auth = useOptionalAuth()
  const userId = auth?.session?.user.id ?? 'anonymous'
  const queryClient = useQueryClient()

  const [previewVendorId, setPreviewVendorId] = useState<string | null>(null)
  const [batchIdempotencyKey, setBatchIdempotencyKey] = useState<string | null>(null)
  const [confirmBatchId, setConfirmBatchId] = useState<string | null>(null)
  const [paymentMethod, setPaymentMethod] = useState<PayoutPaymentMethod>('upi')
  const [paymentReference, setPaymentReference] = useState('')
  const [paidDate, setPaidDate] = useState(() => new Date().toISOString().slice(0, 10))
  const [adminNote, setAdminNote] = useState('')
  const [cancelBatchTarget, setCancelBatchTarget] = useState<{
    id: string
    mode: 'cancel' | 'fail'
  } | null>(null)
  const [cancelReason, setCancelReason] = useState('')
  const [feedback, setFeedback] = useState<{ type: 'ok' | 'err'; text: string } | null>(null)

  const overviewQuery = useQuery({
    queryKey: ['admin-payouts', userId, 'overview'],
    queryFn: ({ signal }) => fetchAdminPayoutOverview({ signal }),
    retry: false,
  })

  const batchesQuery = useQuery({
    queryKey: ['admin-payouts', userId, 'batches'],
    queryFn: ({ signal }) => fetchAdminPayoutBatches({ limit: 30, signal }),
    retry: false,
  })

  const previewQuery = useQuery({
    queryKey: ['admin-payouts', userId, 'preview', previewVendorId],
    queryFn: ({ signal }) => fetchAdminVendorPayoutPreview(previewVendorId ?? '', { signal }),
    enabled: Boolean(previewVendorId),
    retry: false,
  })

  const auditQuery = useQuery({
    queryKey: ['admin-payouts', userId, 'audit'],
    queryFn: ({ signal }) => fetchAdminPayoutAuditLogs({ limit: 20, signal }),
    retry: false,
  })

  const invalidateAll = async () => {
    await Promise.all([
      queryClient.invalidateQueries({ queryKey: ['admin-payouts', userId] }),
      queryClient.invalidateQueries({ queryKey: ['vendor-earnings'] }),
    ])
  }

  const createBatchMutation = useMutation({
    mutationFn: ({ restaurantId, idempotencyKey }: { restaurantId: string; idempotencyKey: string }) =>
      createAdminPayoutBatch(
        { restaurant_id: restaurantId, initial_status: 'pending_payment' },
        idempotencyKey,
      ),
    onSuccess: async (batch) => {
      setPreviewVendorId(null)
      setBatchIdempotencyKey(null)
      setFeedback({
        type: 'ok',
        text: `Created batch ${batch.batch_reference} for ${formatRupees(batch.total_amount)}.`,
      })
      await invalidateAll()
    },
    onError: (err: Error) => {
      setFeedback({ type: 'err', text: err.message || 'Could not create payout batch.' })
    },
  })

  const confirmPaymentMutation = useMutation({
    mutationFn: () =>
      confirmAdminPayoutBatchPayment(confirmBatchId ?? '', {
        payment_method: paymentMethod,
        payment_reference: paymentReference.trim(),
        paid_at: `${paidDate}T12:00:00Z`,
        admin_note: adminNote.trim() || null,
      }),
    onSuccess: async (batch) => {
      setConfirmBatchId(null)
      setPaymentReference('')
      setAdminNote('')
      setFeedback({
        type: 'ok',
        text: `Confirmed manual payment ${batch.batch_reference} (Ref: ${batch.payment_reference}).`,
      })
      await invalidateAll()
    },
    onError: (err: Error) => {
      setFeedback({ type: 'err', text: err.message || 'Could not confirm payout payment.' })
    },
  })

  const reasonMutation = useMutation({
    mutationFn: () => {
      if (!cancelBatchTarget) throw new Error('No batch selected')
      return cancelBatchTarget.mode === 'cancel'
        ? cancelAdminPayoutBatch(cancelBatchTarget.id, cancelReason.trim())
        : failAdminPayoutBatch(cancelBatchTarget.id, cancelReason.trim())
    },
    onSuccess: async (batch) => {
      setCancelBatchTarget(null)
      setCancelReason('')
      setFeedback({
        type: 'ok',
        text: `Updated batch ${batch.batch_reference} to ${batch.status} and released eligible earnings.`,
      })
      await invalidateAll()
    },
    onError: (err: Error) => {
      setFeedback({ type: 'err', text: err.message || 'Could not update batch status.' })
    },
  })

  const overview = overviewQuery.data

  return (
    <AppShell>
      <Container className="max-w-5xl py-6 sm:py-10">
        <div className="flex flex-wrap items-end justify-between gap-3">
          <div>
            <p className="text-xs font-semibold tracking-[0.16em] text-chili uppercase">
              Admin payouts
            </p>
            <h1 className="mt-1 font-display text-2xl font-semibold sm:text-3xl">
              Vendor payouts &amp; reconciliation
            </h1>
          </div>
          <Button
            variant="ghost"
            className="min-h-11"
            disabled={overviewQuery.isFetching || batchesQuery.isFetching}
            onClick={() => void invalidateAll()}
          >
            Refresh
          </Button>
        </div>

        {feedback ? (
          <div
            role={feedback.type === 'err' ? 'alert' : 'status'}
            className={`mt-4 rounded-2xl border p-4 text-sm ${
              feedback.type === 'err'
                ? 'border-red-300 bg-red-50 text-red-900'
                : 'border-emerald-300 bg-emerald-50 text-emerald-900'
            }`}
          >
            {feedback.text}
          </div>
        ) : null}

        {overviewQuery.isPending ? (
          <div className="mt-6">
            <AccountProfileSkeleton label="Loading payout overview…" />
          </div>
        ) : overviewQuery.isError ? (
          <div className="mt-6 rounded-2xl border border-red-200 bg-card p-5">
            <p className="text-sm text-red-700" role="alert">
              {overviewQuery.error.message || 'Could not load payout overview.'}
            </p>
            <Button className="mt-3 min-h-11" onClick={() => void overviewQuery.refetch()}>
              Retry
            </Button>
          </div>
        ) : overview ? (
          <div className="mt-6 space-y-6">
            {overview.reconciliation_discrepancy_count > 0 ? (
              <div className="rounded-2xl border border-red-300 bg-red-50 p-4 text-sm text-red-900" role="alert">
                Reconciliation discrepancy detected on {overview.reconciliation_discrepancy_count} vendor(s). Review before issuing payouts.
              </div>
            ) : null}

            <section className="grid grid-cols-1 gap-3 sm:grid-cols-2 lg:grid-cols-4">
              <div className="rounded-2xl border border-chili/30 bg-card p-4">
                <p className="text-xs font-medium text-ink-muted">Eligible vendor balance</p>
                <p className="mt-1 font-display text-2xl font-bold text-ink">
                  {formatRupees(overview.total_eligible_vendor_balance)}
                </p>
                <p className="mt-1 text-[11px] text-ink-muted">
                  {overview.eligible_vendor_count} vendors ready
                </p>
              </div>
              <div className="rounded-2xl border border-line bg-card p-4">
                <p className="text-xs font-medium text-ink-muted">Pending payouts</p>
                <p className="mt-1 font-display text-2xl font-semibold text-ink">
                  {formatRupees(overview.total_pending_payouts)}
                </p>
              </div>
              <div className="rounded-2xl border border-line bg-card p-4">
                <p className="text-xs font-medium text-ink-muted">Total paid out</p>
                <p className="mt-1 font-display text-2xl font-semibold text-ink">
                  {formatRupees(overview.total_paid_out)}
                </p>
              </div>
              <div className="rounded-2xl border border-line bg-card p-4">
                <p className="text-xs font-medium text-ink-muted">Refund adjustments</p>
                <p className="mt-1 font-display text-2xl font-semibold text-red-700">
                  {formatRupees(overview.total_refund_adjustments)}
                </p>
              </div>
            </section>

            {/* Vendor review list */}
            <section className="space-y-3">
              <h2 className="font-display text-xl font-semibold">Vendor balances</h2>
              {overview.vendors.length === 0 ? (
                <div className="rounded-2xl border border-line bg-card p-5 text-sm text-ink-muted">
                  No active vendors found.
                </div>
              ) : (
                <ul className="space-y-2.5">
                  {overview.vendors.map((v) => (
                    <li key={v.restaurant_id} className="rounded-2xl border border-line bg-card p-4">
                      <div className="flex flex-wrap items-start justify-between gap-3">
                        <div className="min-w-0">
                          <p className="text-base font-semibold text-ink">{v.restaurant_name}</p>
                          <p className="mt-0.5 text-xs text-ink-muted">
                            {v.eligible_order_count} eligible orders · Last payout: {formatDate(v.last_payout_at)}
                          </p>
                          {Number(v.carry_forward_deficit) > 0 ? (
                            <p className="mt-1 text-xs text-red-700">
                              Negative carry-forward: −{formatRupees(v.carry_forward_deficit)}
                            </p>
                          ) : null}
                        </div>
                        <div className="text-right">
                          <p className="font-display text-lg font-bold text-ink">
                            {formatRupees(v.available_to_receive)}
                          </p>
                          <p className="text-[11px] text-ink-muted">
                            Pending: {formatRupees(v.pending_payout)}
                          </p>
                        </div>
                      </div>
                      {Number(v.available_to_receive) > 0 ? (
                        <div className="mt-3">
                          <Button
                            variant="primary"
                            className="min-h-11"
                            onClick={() => {
                              setPreviewVendorId(v.restaurant_id)
                              setBatchIdempotencyKey(
                                `admin-batch-${v.restaurant_id}-${crypto.randomUUID()}`,
                              )
                            }}
                          >
                            Review &amp; create batch
                          </Button>
                        </div>
                      ) : null}
                    </li>
                  ))}
                </ul>
              )}
            </section>

            {/* Batch creation preview modal */}
            {previewVendorId ? (
              <section
                aria-label="Batch preview"
                className="rounded-2xl border-2 border-chili bg-card p-5 shadow-md"
              >
                <div className="flex items-center justify-between gap-3">
                  <h3 className="font-display text-lg font-semibold">
                    Confirm payout batch{previewQuery.data ? ` — ${previewQuery.data.summary.restaurant_name}` : ''}
                  </h3>
                  <Button
                    variant="ghost"
                    className="min-h-11"
                    onClick={() => {
                      setPreviewVendorId(null)
                      setBatchIdempotencyKey(null)
                    }}
                  >
                    Close
                  </Button>
                </div>
                {previewQuery.isPending ? (
                  <p className="mt-3 text-sm text-ink-muted">Loading eligible entries…</p>
                ) : previewQuery.data ? (
                  <div className="mt-3 space-y-3">
                    <p className="text-sm text-ink">
                      Payable total:{' '}
                      <span className="font-display text-lg font-bold">
                        {formatRupees(previewQuery.data.summary.available_to_receive)}
                      </span>{' '}
                      ({previewQuery.data.entries.length} ledger entries)
                    </p>
                    <ul className="max-h-60 space-y-1.5 overflow-y-auto rounded-xl border border-line bg-paper p-3 text-xs">
                      {previewQuery.data.entries.map((e) => (
                        <li key={e.ledger_entry_id} className="flex items-center justify-between gap-2">
                          <span>
                            {e.order_number ? `Order #${e.order_number}` : e.reason ?? e.entry_type}
                          </span>
                          <span className="font-semibold">{formatRupees(e.net_amount)}</span>
                        </li>
                      ))}
                    </ul>
                    <Button
                      variant="primary"
                      className="min-h-11"
                      disabled={createBatchMutation.isPending || !batchIdempotencyKey}
                      onClick={() => {
                        if (!batchIdempotencyKey) return
                        createBatchMutation.mutate({
                          restaurantId: previewVendorId,
                          idempotencyKey: batchIdempotencyKey,
                        })
                      }}
                    >
                      {createBatchMutation.isPending ? 'Creating batch…' : 'Create payout batch'}
                    </Button>
                  </div>
                ) : null}
              </section>
            ) : null}

            {/* Payout batches */}
            <section className="space-y-3">
              <h2 className="font-display text-xl font-semibold">Payout batches</h2>
              {!batchesQuery.data || batchesQuery.data.length === 0 ? (
                <div className="rounded-2xl border border-line bg-card p-5 text-sm text-ink-muted">
                  No payout batches created yet.
                </div>
              ) : (
                <ul className="space-y-2.5">
                  {batchesQuery.data.map((b) => (
                    <li key={b.id} className="rounded-2xl border border-line bg-card p-4">
                      <div className="flex flex-wrap items-start justify-between gap-3">
                        <div className="min-w-0 flex-1">
                          <p className="break-words font-mono text-sm font-semibold text-ink">
                            {b.batch_reference} · {b.restaurant_name}
                          </p>
                          <p className="mt-0.5 text-xs text-ink-muted">
                            {b.order_count} orders · Created {formatDate(b.created_at)}
                          </p>
                          {b.payment_reference ? (
                            <p className="mt-1 break-words text-xs text-ink">
                              Ref:{' '}
                              <span className="break-all font-mono font-semibold">
                                {b.payment_reference}
                              </span>{' '}
                              ({b.payment_method?.toUpperCase()})
                            </p>
                          ) : null}
                        </div>
                        <div className="text-right">
                          <p className="font-display text-lg font-bold text-ink">
                            {formatRupees(b.total_amount)}
                          </p>
                          <span
                            className={`mt-1 inline-block rounded-full border px-2.5 py-0.5 text-[10px] font-semibold uppercase ${statusBadge(b.status)}`}
                          >
                            {b.status.replace('_', ' ')}
                          </span>
                        </div>
                      </div>
                      {b.status === 'pending_payment' || b.status === 'draft' ? (
                        <div className="mt-3 flex flex-wrap gap-2">
                          <Button
                            variant="primary"
                            className="min-h-11"
                            onClick={() => setConfirmBatchId(b.id)}
                          >
                            Confirm payment
                          </Button>
                          <Button
                            variant="ghost"
                            className="min-h-11"
                            onClick={() => setCancelBatchTarget({ id: b.id, mode: 'cancel' })}
                          >
                            Cancel batch
                          </Button>
                          <Button
                            variant="ghost"
                            className="min-h-11 text-red-700"
                            onClick={() => setCancelBatchTarget({ id: b.id, mode: 'fail' })}
                          >
                            Mark failed
                          </Button>
                        </div>
                      ) : null}
                    </li>
                  ))}
                </ul>
              )}
            </section>

            {/* Confirm manual payment dialog */}
            {confirmBatchId ? (
              <section
                aria-label="Confirm manual payment"
                className="rounded-2xl border-2 border-emerald-600 bg-card p-5 shadow-md"
              >
                <h3 className="font-display text-lg font-semibold">Confirm manual transfer</h3>
                <p className="mt-1 text-xs text-ink-muted">
                  Enter the actual UPI or bank transfer UTR/RRN after completing the transfer outside BiteLane. Paid records are immutable.
                </p>
                <div className="mt-4 grid gap-3 sm:grid-cols-2">
                  <label className="text-xs font-medium text-ink">
                    Payment method
                    <select
                      value={paymentMethod}
                      onChange={(e) => setPaymentMethod(e.target.value as PayoutPaymentMethod)}
                      className="mt-1 block min-h-11 w-full rounded-xl border border-line bg-paper px-3 text-sm"
                    >
                      <option value="upi">UPI</option>
                      <option value="bank_transfer">Bank Transfer</option>
                    </select>
                  </label>
                  <label className="text-xs font-medium text-ink">
                    Payment date
                    <input
                      type="date"
                      value={paidDate}
                      onChange={(e) => setPaidDate(e.target.value)}
                      className="mt-1 block min-h-11 w-full rounded-xl border border-line bg-paper px-3 text-sm"
                    />
                  </label>
                  <label className="text-xs font-medium text-ink sm:col-span-2">
                    UTR / RRN / Bank reference
                    <input
                      type="text"
                      value={paymentReference}
                      onChange={(e) => setPaymentReference(e.target.value)}
                      placeholder="Enter UTR or transaction reference"
                      className="mt-1 block min-h-11 w-full rounded-xl border border-line bg-paper px-3 text-sm"
                    />
                  </label>
                  <label className="text-xs font-medium text-ink sm:col-span-2">
                    Admin note (optional)
                    <input
                      type="text"
                      value={adminNote}
                      onChange={(e) => setAdminNote(e.target.value)}
                      placeholder="Optional transfer note"
                      className="mt-1 block min-h-11 w-full rounded-xl border border-line bg-paper px-3 text-sm"
                    />
                  </label>
                </div>
                <div className="mt-4 flex flex-wrap gap-2">
                  <Button
                    variant="primary"
                    className="min-h-11"
                    disabled={
                      confirmPaymentMutation.isPending || paymentReference.trim().length < 4
                    }
                    onClick={() => confirmPaymentMutation.mutate()}
                  >
                    {confirmPaymentMutation.isPending ? 'Confirming…' : 'Mark as Paid'}
                  </Button>
                  <Button
                    variant="ghost"
                    className="min-h-11"
                    onClick={() => setConfirmBatchId(null)}
                  >
                    Cancel
                  </Button>
                </div>
              </section>
            ) : null}

            {/* Cancel / Fail batch dialog */}
            {cancelBatchTarget ? (
              <section
                aria-label="Update batch status"
                className="rounded-2xl border-2 border-red-400 bg-card p-5 shadow-md"
              >
                <h3 className="font-display text-lg font-semibold">
                  {cancelBatchTarget.mode === 'cancel' ? 'Cancel payout batch' : 'Mark payout failed'}
                </h3>
                <p className="mt-1 text-xs text-ink-muted">
                  Eligible earnings will be released back to the vendor&apos;s available balance.
                </p>
                <label className="mt-3 block text-xs font-medium text-ink">
                  Audit reason
                  <input
                    type="text"
                    value={cancelReason}
                    onChange={(e) => setCancelReason(e.target.value)}
                    placeholder="Reason for cancelling or failing batch"
                    className="mt-1 block min-h-11 w-full rounded-xl border border-line bg-paper px-3 text-sm"
                  />
                </label>
                <div className="mt-4 flex flex-wrap gap-2">
                  <Button
                    variant="primary"
                    className="min-h-11"
                    disabled={reasonMutation.isPending || !cancelReason.trim()}
                    onClick={() => reasonMutation.mutate()}
                  >
                    Confirm
                  </Button>
                  <Button
                    variant="ghost"
                    className="min-h-11"
                    onClick={() => setCancelBatchTarget(null)}
                  >
                    Dismiss
                  </Button>
                </div>
              </section>
            ) : null}

            {/* Audit log */}
            {auditQuery.data && auditQuery.data.length > 0 ? (
              <section className="space-y-2">
                <h2 className="font-display text-lg font-semibold">Recent payout audit log</h2>
                <ul className="space-y-1.5 text-xs">
                  {auditQuery.data.map((log) => (
                    <li key={log.id} className="rounded-xl border border-line bg-card p-3">
                      <span className="font-semibold text-ink">{log.action}</span>
                      {log.amount ? ` · ${formatRupees(log.amount)}` : ''}
                      {log.payment_reference ? ` · Ref ${log.payment_reference}` : ''}
                      {log.reason ? ` · ${log.reason}` : ''}
                      <span className="ml-2 text-ink-muted">{formatDate(log.created_at)}</span>
                    </li>
                  ))}
                </ul>
              </section>
            ) : null}
          </div>
        ) : null}
      </Container>
    </AppShell>
  )
}
