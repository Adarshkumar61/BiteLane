import { useState, type FormEvent } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { useOptionalAuth } from '@/auth/AuthContext'
import { AppShell } from '@/components/layout/AppShell'
import { Button } from '@/components/ui/Button'
import { Container } from '@/components/ui/Container'
import { ApplicationsListSkeleton } from '@/components/ui/Skeleton'
import {
  createAdminManualRefund,
  fetchAdminOrders,
  retryAdminRefund,
} from '@/lib/api'
import { formatRupees } from '@/lib/money'
import type { OrderStatus, PaymentStatus } from '@/types'

const PAGE_SIZE = 50
const ORDER_STATUS_OPTIONS: Array<{ value: 'all' | OrderStatus; label: string }> = [
  { value: 'all', label: 'All order statuses' },
  { value: 'pending_acceptance', label: 'Pending acceptance' },
  { value: 'accepted', label: 'Accepted' },
  { value: 'preparing', label: 'Preparing' },
  { value: 'ready_for_pickup', label: 'Ready for pickup' },
  { value: 'completed', label: 'Completed' },
  { value: 'rejected', label: 'Rejected' },
  { value: 'cancelled', label: 'Cancelled' },
  { value: 'expired', label: 'Expired' },
]

const PAYMENT_STATUS_OPTIONS: Array<{ value: 'all' | PaymentStatus; label: string }> = [
  { value: 'all', label: 'All payment statuses' },
  { value: 'pending', label: 'Pending' },
  { value: 'success', label: 'Success' },
  { value: 'failed', label: 'Failed' },
  { value: 'refunded', label: 'Refunded' },
  { value: 'reconciliation_required', label: 'Reconciliation required' },
]

export function AdminOrdersPage() {
  const auth = useOptionalAuth()
  const userId = auth?.session?.user.id ?? 'anonymous'
  const queryClient = useQueryClient()
  const [orderStatus, setOrderStatus] = useState<'all' | OrderStatus>('all')
  const [paymentStatus, setPaymentStatus] = useState<'all' | PaymentStatus>('all')
  const [search, setSearch] = useState('')
  const [pageOffset, setPageOffset] = useState(0)
  const [refundOrderId, setRefundOrderId] = useState<string | null>(null)
  const [refundReason, setRefundReason] = useState('')
  const [retryingRefundId, setRetryingRefundId] = useState<string | null>(null)
  const [message, setMessage] = useState<string | null>(null)

  const ordersQuery = useQuery({
    queryKey: [
      'admin',
      userId,
      'orders',
      orderStatus,
      paymentStatus,
      search,
      pageOffset,
    ],
    queryFn: ({ signal }) =>
      fetchAdminOrders({
        orderStatus: orderStatus === 'all' ? undefined : orderStatus,
        paymentStatus: paymentStatus === 'all' ? undefined : paymentStatus,
        search,
        limit: PAGE_SIZE,
        offset: pageOffset,
        signal,
      }),
    retry: false,
  })

  const manualRefundMutation = useMutation({
    mutationFn: ({ orderId, reason }: { orderId: string; reason: string }) =>
      createAdminManualRefund(orderId, reason),
    onSuccess: async (refund) => {
      setRefundOrderId(null)
      setRefundReason('')
      setMessage(`Manual refund recorded (${refund.status}) for order ${refund.order_id}.`)
      await Promise.all([
        queryClient.invalidateQueries({ queryKey: ['admin', userId, 'orders'] }),
        queryClient.invalidateQueries({ queryKey: ['admin', userId, 'refunds'] }),
        queryClient.invalidateQueries({ queryKey: ['admin', userId, 'overview'] }),
        queryClient.invalidateQueries({ queryKey: ['admin', userId, 'audit'] }),
      ])
    },
  })

  const retryRefundMutation = useMutation({
    mutationFn: (refundId: string) => retryAdminRefund(refundId),
    onSuccess: async (updated) => {
      setMessage(`Pending refund retry finished with status: ${updated.status}.`)
      await Promise.all([
        queryClient.invalidateQueries({ queryKey: ['admin', userId, 'orders'] }),
        queryClient.invalidateQueries({ queryKey: ['admin', userId, 'refunds'] }),
        queryClient.invalidateQueries({ queryKey: ['admin', userId, 'overview'] }),
        queryClient.invalidateQueries({ queryKey: ['admin', userId, 'audit'] }),
      ])
    },
    onSettled: () => {
      setRetryingRefundId(null)
    },
  })

  function submitManualRefund(event: FormEvent<HTMLFormElement>, orderId: string) {
    event.preventDefault()
    const trimmed = refundReason.trim()
    if (!trimmed || manualRefundMutation.isPending) {
      return
    }
    setMessage(null)
    manualRefundMutation.mutate({ orderId, reason: trimmed })
  }

  const orders = ordersQuery.data ?? []

  return (
    <AppShell>
      <Container className="max-w-5xl py-12 sm:py-16">
        <div className="flex flex-wrap items-end justify-between gap-4">
          <div>
            <p className="text-xs font-semibold tracking-[0.18em] text-chili uppercase">
              Platform administration
            </p>
            <h1 className="mt-2 font-display text-3xl font-semibold">
              Orders and payments
            </h1>
            <p className="mt-2 text-ink-muted">
              Operational visibility into order totals, payment records, reconciliation flags, and refunds. Sensitive customer addresses, phones, pickup codes, and raw secrets are omitted.
            </p>
          </div>
          <Button
            variant="ghost"
            disabled={ordersQuery.isFetching}
            onClick={() => void ordersQuery.refetch()}
          >
            {ordersQuery.isFetching ? 'Refreshing…' : 'Refresh'}
          </Button>
        </div>

        <div className="mt-6 flex flex-wrap gap-3">
          <label className="text-sm">
            <span className="sr-only">Order status filter</span>
            <select
              value={orderStatus}
              onChange={(event) => {
                setOrderStatus(event.target.value as 'all' | OrderStatus)
                setPageOffset(0)
              }}
              className="min-h-11 rounded-full border border-line bg-card px-4 py-2 text-sm text-ink"
            >
              {ORDER_STATUS_OPTIONS.map((option) => (
                <option key={option.value} value={option.value}>
                  {option.label}
                </option>
              ))}
            </select>
          </label>

          <label className="text-sm">
            <span className="sr-only">Payment status filter</span>
            <select
              value={paymentStatus}
              onChange={(event) => {
                setPaymentStatus(event.target.value as 'all' | PaymentStatus)
                setPageOffset(0)
              }}
              className="min-h-11 rounded-full border border-line bg-card px-4 py-2 text-sm text-ink"
            >
              {PAYMENT_STATUS_OPTIONS.map((option) => (
                <option key={option.value} value={option.value}>
                  {option.label}
                </option>
              ))}
            </select>
          </label>

          <input
            type="search"
            aria-label="Search orders"
            value={search}
            onChange={(event) => {
              setSearch(event.target.value)
              setPageOffset(0)
            }}
            placeholder="Search order # or restaurant…"
            className="min-h-11 w-full rounded-full border border-line bg-card px-4 py-2 text-sm text-ink placeholder:text-ink-muted sm:w-64"
          />
        </div>

        {message ? (
          <p className="mt-5 text-sm text-sage" role="status">
            {message}
          </p>
        ) : null}
        {manualRefundMutation.isError ? (
          <p className="mt-5 text-sm text-red-700" role="alert">
            {manualRefundMutation.error.message}
          </p>
        ) : null}
        {retryRefundMutation.isError ? (
          <p className="mt-5 text-sm text-red-700" role="alert">
            {retryRefundMutation.error.message}
          </p>
        ) : null}

        {ordersQuery.isPending ? (
          <ApplicationsListSkeleton label="Loading orders and payments…" />
        ) : ordersQuery.isError ? (
          <div className="mt-8 rounded-2xl border border-line bg-card p-6">
            <p className="text-sm text-red-700" role="alert">
              {ordersQuery.error.message}
            </p>
            <Button className="mt-4" onClick={() => void ordersQuery.refetch()}>
              Retry
            </Button>
          </div>
        ) : orders.length === 0 ? (
          <p className="mt-8 rounded-2xl border border-line bg-card p-6 text-ink-muted">
            No orders match the selected filters.
          </p>
        ) : (
          <>
            <ul className="mt-8 space-y-4">
              {orders.map((order) => {
                const eligibility = order.refund_eligibility
                const canInitiateManualRefund =
                  eligibility.eligible && eligibility.action_type === 'initiate'
                const canRetryPendingRefund =
                  eligibility.eligible &&
                  eligibility.action_type === 'retry' &&
                  order.latest_refund !== null
                return (
                  <li
                    key={order.id}
                    className="rounded-2xl border border-line bg-card p-6"
                  >
                    <div className="flex flex-wrap items-start justify-between gap-4">
                      <div>
                        <h2 className="font-display text-xl font-semibold">
                          {order.order_number} · {order.restaurant_name}
                        </h2>
                        <p className="mt-1 text-xs text-ink-muted">
                          Total {formatRupees(order.total_amount)} (Commission{' '}
                          {formatRupees(order.commission_amount)} · Restaurant share{' '}
                          {formatRupees(order.restaurant_amount)})
                        </p>
                      </div>
                      <div className="flex flex-wrap gap-2">
                        <span className="rounded-full border border-line bg-paper px-3 py-1 text-xs font-semibold capitalize">
                          Order: {order.order_status.replace(/_/g, ' ')}
                        </span>
                        <span className="rounded-full border border-line bg-paper px-3 py-1 text-xs font-semibold capitalize">
                          Payment: {order.payment_status.replace(/_/g, ' ')}
                        </span>
                      </div>
                    </div>

                    {order.reconciliation_reason ? (
                      <p className="mt-3 rounded-xl border border-amber-300 bg-amber-50 px-3 py-2 text-xs text-amber-950" role="status">
                        Reconciliation note: {order.reconciliation_reason}
                      </p>
                    ) : null}

                    <div className="mt-3 flex flex-wrap gap-4 text-xs text-ink-muted">
                      {order.latest_payment ? (
                        <span>
                          Payment #{order.latest_payment.provider_payment_id ?? order.latest_payment.id} ({order.latest_payment.status})
                        </span>
                      ) : (
                        <span>No payment attempt recorded</span>
                      )}
                      {order.latest_refund ? (
                        <span>
                          Refund: {order.latest_refund.status} ({order.latest_refund.source}) · Updated{' '}
                          {new Date(order.latest_refund.updated_at).toLocaleString()}
                        </span>
                      ) : null}
                    </div>

                    {canInitiateManualRefund ? (
                      <div className="mt-4">
                        {refundOrderId === order.id ? (
                          <form
                            className="space-y-3 rounded-xl border border-line bg-paper p-4"
                            onSubmit={(event) => submitManualRefund(event, order.id)}
                          >
                            <label className="block text-xs font-semibold">
                              Customer-visible refund reason
                              <input
                                type="text"
                                required
                                maxLength={500}
                                value={refundReason}
                                onChange={(event) => setRefundReason(event.target.value)}
                                placeholder="e.g. Manual operator refund after kitchen dispute"
                                className="mt-2 min-h-11 w-full rounded-xl border border-line bg-card px-3 py-2 text-sm"
                              />
                            </label>
                            <div className="flex flex-wrap gap-2">
                              <Button type="submit" disabled={manualRefundMutation.isPending || !refundReason.trim()}>
                                {manualRefundMutation.isPending ? 'Submitting…' : 'Confirm manual refund'}
                              </Button>
                              <Button
                                variant="ghost"
                                onClick={() => {
                                  setRefundOrderId(null)
                                  setRefundReason('')
                                }}
                              >
                                Cancel
                              </Button>
                            </div>
                          </form>
                        ) : (
                          <Button
                            variant="ghost"
                            onClick={() => {
                              setRefundOrderId(order.id)
                              setRefundReason('')
                            }}
                          >
                            Initiate manual refund
                          </Button>
                        )}
                      </div>
                    ) : canRetryPendingRefund && order.latest_refund ? (
                      <div className="mt-4">
                        <Button
                          variant="secondary"
                          disabled={retryRefundMutation.isPending}
                          onClick={() => {
                            if (!order.latest_refund || retryRefundMutation.isPending) {
                              return
                            }
                            setMessage(null)
                            setRetryingRefundId(order.latest_refund.id)
                            retryRefundMutation.mutate(order.latest_refund.id)
                          }}
                        >
                          {retryRefundMutation.isPending && retryingRefundId === order.latest_refund.id
                            ? 'Retrying…'
                            : 'Retry pending refund'}
                        </Button>
                      </div>
                    ) : eligibility.reason ? (
                      <p className="mt-3 text-xs text-ink-muted">
                        Refund action unavailable: {eligibility.reason}
                      </p>
                    ) : null}
                  </li>
                )
              })}
            </ul>

            {pageOffset > 0 || orders.length >= PAGE_SIZE ? (
              <div className="mt-6 flex flex-wrap items-center justify-between gap-3">
                <Button
                  variant="ghost"
                  disabled={pageOffset === 0 || ordersQuery.isFetching}
                  onClick={() => setPageOffset((current) => Math.max(0, current - PAGE_SIZE))}
                >
                  Previous page
                </Button>
                <Button
                  variant="ghost"
                  disabled={orders.length < PAGE_SIZE || ordersQuery.isFetching}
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
