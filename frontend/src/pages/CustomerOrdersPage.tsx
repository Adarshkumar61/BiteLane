import { useCallback, useEffect, useRef, useState } from 'react'
import { Link, useParams } from 'react-router-dom'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import { useAuth } from '@/auth/AuthContext'
import { AppShell } from '@/components/layout/AppShell'
import { PushNotificationSettings } from '@/components/notifications/PushNotificationSettings'
import { Button, buttonClassName } from '@/components/ui/Button'
import { Container } from '@/components/ui/Container'
import {
  OrdersDashboardSkeleton,
  PickupCodeSkeleton,
} from '@/components/ui/Skeleton'
import { useOrderRealtime } from '@/hooks/useOrderRealtime'
import {
  fetchMyOrderPickupCode,
  fetchMyOrders,
  fetchOrder,
} from '@/lib/api'
import { formatRupees } from '@/lib/money'
import type {
  CustomerOrder,
  OrderRealtimeEventPayload,
  OrderStatus,
} from '@/types'

function formatOrderStatus(status: OrderStatus): string {
  return status.replaceAll('_', ' ')
}

function formatTimestamp(iso: string): string {
  const date = new Date(iso)
  if (Number.isNaN(date.getTime())) {
    return iso
  }
  return date.toLocaleString('en-IN', {
    dateStyle: 'medium',
    timeStyle: 'short',
  })
}

function formatRemainingTime(targetMs: number, nowMs: number): string {
  const remainingSeconds = Math.max(0, Math.ceil((targetMs - nowMs) / 1000))
  const minutes = Math.floor(remainingSeconds / 60)
  const seconds = remainingSeconds % 60
  return `${minutes}m ${String(seconds).padStart(2, '0')}s`
}

function formatLocationType(type: CustomerOrder['order_location_type']): string {
  if (type === 'campus') {
    return 'Campus pickup'
  }
  if (type === 'outside') {
    return 'Outside Campus pickup'
  }
  return 'Pickup location'
}

const ACTIVE_CUSTOMER_STATUSES = new Set([
  'pending_acceptance',
  'accepted',
  'preparing',
  'ready_for_pickup',
])

export function CustomerOrdersPage() {
  const { orderId: routeOrderId } = useParams()
  const { session } = useAuth()
  const userId = session?.user.id ?? 'anonymous'
  const queryClient = useQueryClient()
  const [selectedOrderId, setSelectedOrderId] = useState<string | null>(null)
  const [orderView, setOrderView] = useState<'all' | 'active'>('all')
  const [visibleLimit, setVisibleLimit] = useState(25)
  const [pickupCodeError, setPickupCodeError] = useState<string | null>(null)
  const [refreshingOrderId, setRefreshingOrderId] = useState<string | null>(null)
  const [nowMs, setNowMs] = useState(() => Date.now())
  const refreshAbortRef = useRef<AbortController | null>(null)
  const refreshSequenceRef = useRef(0)

  const ordersQuery = useQuery({
    queryKey: ['customer-orders', userId, 'mine', visibleLimit],
    queryFn: ({ signal }) => fetchMyOrders({ limit: visibleLimit, signal }),
    staleTime: 0,
    gcTime: 60_000,
  })

  const effectiveOrderId =
    routeOrderId ??
    selectedOrderId ??
    ordersQuery.data?.[0]?.id ??
    null

  const handleRealtimeEvent = useCallback(
    (payload?: OrderRealtimeEventPayload) => {
      void queryClient.invalidateQueries({
        queryKey: ['customer-orders', userId, 'mine'],
      })
      const targetId = payload?.order_id ?? effectiveOrderId
      if (targetId) {
        void queryClient.invalidateQueries({
          queryKey: ['customer-order', userId, 'detail', targetId],
        })
        void queryClient.invalidateQueries({
          queryKey: ['customer-order-pickup-code', userId, targetId],
        })
      }
    },
    [queryClient, effectiveOrderId, userId],
  )

  const realtimeState = useOrderRealtime({
    topic: session?.user.id ? `customer:${session.user.id}` : null,
    eventName: ['order.ready_for_pickup', 'order.completed'],
    accessToken: session?.access_token,
    enabled: Boolean(session?.user.id && session?.access_token),
    onEvent: handleRealtimeEvent,
  })

  useEffect(() => {
    const intervalId = window.setInterval(() => {
      setNowMs(Date.now())
    }, 5_000)
    return () => {
      window.clearInterval(intervalId)
      refreshAbortRef.current?.abort()
    }
  }, [])

  useEffect(() => {
    refreshAbortRef.current?.abort()
    refreshAbortRef.current = null
  }, [effectiveOrderId])

  const orderDetailQuery = useQuery({
    queryKey: ['customer-order', userId, 'detail', effectiveOrderId],
    queryFn: ({ signal }) => fetchOrder(effectiveOrderId ?? '', { signal }),
    enabled: Boolean(effectiveOrderId),
    staleTime: 0,
    gcTime: 60_000,
    retry: false,
  })

  const activeOrder =
    orderDetailQuery.data ??
    ordersQuery.data?.find((entry) => entry.id === effectiveOrderId) ??
    null

  const isOtpRequired = activeOrder
    ? (activeOrder.pickup_otp_required ?? Number(activeOrder.total_amount) > 49)
    : false

  const pickupCodeQuery = useQuery({
    queryKey: ['customer-order-pickup-code', userId, activeOrder?.id],
    queryFn: ({ signal }) =>
      fetchMyOrderPickupCode(activeOrder?.id ?? '', { signal }),
    enabled: Boolean(
      activeOrder &&
        activeOrder.order_status === 'ready_for_pickup' &&
        isOtpRequired &&
        !activeOrder.pickup_code,
    ),
    staleTime: 0,
    gcTime: 30_000,
    retry: false,
  })

  const acceptanceDeadlineMs = activeOrder?.acceptance_deadline_at
    ? new Date(activeOrder.acceptance_deadline_at).getTime()
    : null
  const isAcceptanceDeadlinePassed = Boolean(
    acceptanceDeadlineMs && acceptanceDeadlineMs <= nowMs,
  )
  const isCodeDisabled = Boolean(
    pickupCodeQuery.data?.disabled ?? activeOrder?.pickup_code_disabled,
  )
  const displayedReissuedAt =
    pickupCodeQuery.data?.reissued_at ??
    activeOrder?.pickup_code_reissued_at ??
    null
  const displayedPickupCode =
    activeOrder?.order_status === 'ready_for_pickup' && !isCodeDisabled
      ? activeOrder.pickup_code ?? pickupCodeQuery.data?.pickup_code ?? null
      : null
  const displayedExpiresAt =
    pickupCodeQuery.data?.expires_at ??
    activeOrder?.pickup_code_expires_at ??
    null
  const displayedRedeemedAt =
    pickupCodeQuery.data?.redeemed_at ??
    activeOrder?.pickup_code_redeemed_at ??
    null
  const isCodeExpired = Boolean(
    displayedExpiresAt &&
      !displayedRedeemedAt &&
      new Date(displayedExpiresAt).getTime() <= nowMs,
  )
  const refreshingCode = Boolean(
    activeOrder && refreshingOrderId === activeOrder.id,
  )

  async function refreshActiveCode() {
    if (!activeOrder || refreshingCode) {
      return
    }
    const targetOrderId = activeOrder.id
    refreshAbortRef.current?.abort()
    const controller = new AbortController()
    refreshAbortRef.current = controller
    const sequence = ++refreshSequenceRef.current

    setPickupCodeError(null)
    setRefreshingOrderId(targetOrderId)
    try {
      const codeData = await fetchMyOrderPickupCode(targetOrderId, {
        signal: controller.signal,
      })
      if (
        controller.signal.aborted ||
        refreshSequenceRef.current !== sequence
      ) {
        return
      }
      queryClient.setQueryData(
        ['customer-order-pickup-code', userId, targetOrderId],
        codeData,
      )
      await queryClient.invalidateQueries({
        queryKey: ['customer-order', userId, 'detail', targetOrderId],
      })
      await queryClient.invalidateQueries({
        queryKey: ['customer-orders', userId, 'mine'],
      })
    } catch (caught: unknown) {
      if (
        controller.signal.aborted ||
        (caught instanceof DOMException && caught.name === 'AbortError') ||
        refreshSequenceRef.current !== sequence
      ) {
        return
      }
      setPickupCodeError(
        caught instanceof Error
          ? caught.message
          : 'Could not retrieve the pickup code right now.',
      )
    } finally {
      if (refreshSequenceRef.current === sequence) {
        setRefreshingOrderId((current) =>
          current === targetOrderId ? null : current,
        )
      }
    }
  }

  return (
    <AppShell>
      <Container className="max-w-5xl py-12 sm:py-16">
        <div className="flex flex-wrap items-end justify-between gap-4">
          <div>
            <p className="text-xs font-semibold tracking-[0.18em] text-chili uppercase">
              Customer orders
            </p>
            <h1 className="mt-3 font-display text-4xl font-semibold tracking-tight">
              Your orders
            </h1>
            <p className="mt-2 text-sm text-ink-muted">
              Track your order status, pickup point, and four-digit pickup code.
            </p>
          </div>
          <Button
            variant="ghost"
            disabled={ordersQuery.isFetching}
            onClick={() => {
              void ordersQuery.refetch()
              if (effectiveOrderId) {
                void orderDetailQuery.refetch()
              }
            }}
          >
            {ordersQuery.isFetching ? 'Refreshing…' : 'Refresh'}
          </Button>
        </div>

        <div className="mt-4 space-y-3">
          {realtimeState === 'connected' ? (
            <p className="text-xs font-medium text-sage" role="status">
              Live order updates active
            </p>
          ) : realtimeState === 'reconnecting' ? (
            <p className="text-xs text-ink-muted" role="status">
              Reconnecting live order updates…
            </p>
          ) : null}
          <PushNotificationSettings context="customer" />
        </div>

        {ordersQuery.isPending ? (
          <OrdersDashboardSkeleton
            label="Loading your orders…"
            showCodePlaceholder
          />
        ) : ordersQuery.isError ? (
          <div className="mt-8 rounded-2xl border border-line bg-card p-6">
            <p className="text-sm text-red-700" role="alert">
              {ordersQuery.error.message}
            </p>
            <Button
              className="mt-4"
              onClick={() => void ordersQuery.refetch()}
            >
              Retry
            </Button>
          </div>
        ) : ordersQuery.data.length === 0 && !activeOrder ? (
          <section className="mt-8 rounded-2xl border border-line bg-card p-8 text-center">
            <p className="text-ink-muted">You have not placed any orders yet.</p>
            <Link
              className={buttonClassName('primary', 'mt-5')}
              to="/#restaurants"
            >
              Browse restaurants
            </Link>
          </section>
        ) : (
          <div className="mt-8 grid gap-6 lg:grid-cols-[0.95fr_1.05fr] lg:items-start">
            <section aria-label="Order list">
              {(() => {
                const allOrders = ordersQuery.data
                const activeCount = allOrders.filter((entry) =>
                  ACTIVE_CUSTOMER_STATUSES.has(entry.order_status),
                ).length
                const filteredOrders =
                  orderView === 'active'
                    ? allOrders.filter((entry) =>
                        ACTIVE_CUSTOMER_STATUSES.has(entry.order_status),
                      )
                    : allOrders

                return (
                  <>
                    <div
                      className="mb-4 flex flex-wrap gap-2"
                      role="group"
                      aria-label="Filter customer orders"
                    >
                      <Button
                        variant={orderView === 'all' ? 'primary' : 'ghost'}
                        className="px-4 py-2 text-xs sm:text-sm"
                        onClick={() => setOrderView('all')}
                      >
                        All orders ({allOrders.length})
                      </Button>
                      <Button
                        variant={orderView === 'active' ? 'primary' : 'ghost'}
                        className="px-4 py-2 text-xs sm:text-sm"
                        onClick={() => setOrderView('active')}
                      >
                        Active ({activeCount})
                      </Button>
                    </div>
                    {filteredOrders.length === 0 ? (
                      <p className="rounded-2xl border border-line bg-card p-5 text-sm text-ink-muted">
                        No active orders in progress right now.
                      </p>
                    ) : (
                      <ul className="space-y-3">
                        {filteredOrders.map((order) => {
                          const selected = order.id === activeOrder?.id
                          const isActiveOrder = ACTIVE_CUSTOMER_STATUSES.has(
                            order.order_status,
                          )
                          return (
                            <li key={order.id}>
                              <button
                                type="button"
                                onClick={() => {
                                  setSelectedOrderId(order.id)
                                  setPickupCodeError(null)
                                }}
                                className={`w-full cursor-pointer rounded-2xl border p-4 text-left transition duration-150 active:scale-[0.98] motion-reduce:active:scale-100 ${
                                  selected
                                    ? 'border-chili bg-card ring-2 ring-chili/25'
                                    : 'border-line bg-card hover:border-ink/40'
                                }`}
                              >
                                <div className="flex flex-wrap items-center justify-between gap-2">
                                  <span className="font-semibold text-ink">
                                    {order.order_number}
                                  </span>
                                  <span
                                    className={`rounded-full border px-2.5 py-0.5 text-xs font-medium capitalize ${
                                      isActiveOrder
                                        ? 'border-chili/40 bg-chili/10 text-chili'
                                        : 'border-line bg-paper text-ink'
                                    }`}
                                  >
                                    {formatOrderStatus(order.order_status)}
                                  </span>
                                </div>
                                <p className="mt-1 text-sm text-ink-muted">
                                  {order.restaurant.name} · {formatRupees(order.total_amount)}
                                </p>
                                <p className="mt-1 text-xs text-ink-muted">
                                  Placed {formatTimestamp(order.created_at)}
                                </p>
                              </button>
                            </li>
                          )
                        })}
                      </ul>
                    )}
                  </>
                )
              })()}
              {ordersQuery.data.length >= visibleLimit ? (
                <div className="mt-4">
                  <Button
                    variant="ghost"
                    className="w-full"
                    disabled={ordersQuery.isFetching}
                    onClick={() => setVisibleLimit((current) => current + 25)}
                  >
                    {ordersQuery.isFetching ? 'Loading more…' : 'Load more orders'}
                  </Button>
                </div>
              ) : null}
            </section>

            {activeOrder ? (
              <section
                className="rounded-2xl border border-line bg-card p-6"
                aria-label="Order details"
              >
                <div className="flex flex-wrap items-start justify-between gap-3 border-b border-line pb-4">
                  <div>
                    <p className="text-xs font-semibold tracking-wide text-ink-muted uppercase">
                      {activeOrder.restaurant.name}
                    </p>
                    <h2 className="mt-1 font-display text-2xl font-semibold">
                      {activeOrder.order_number}
                    </h2>
                  </div>
                  <span className="rounded-full border border-line bg-paper px-3 py-1 text-xs font-semibold capitalize text-ink">
                    {formatOrderStatus(activeOrder.order_status)}
                  </span>
                </div>

                {activeOrder.order_status === 'ready_for_pickup' && !isOtpRequired ? (
                  <div
                    className="mt-5 rounded-2xl border border-sage/40 bg-sage/10 p-5"
                    data-testid="customer-pickup-ready-no-otp"
                    role="status"
                  >
                    <h3 className="font-semibold text-ink">
                      Order ready for pickup
                    </h3>
                    <p className="mt-2 text-sm text-ink-muted">
                      No pickup OTP is required for orders of ₹49 or below. Collect your order directly from the restaurant.
                    </p>
                  </div>
                ) : activeOrder.order_status === 'ready_for_pickup' ? (
                  <div
                    className="mt-5 rounded-2xl border border-sage/40 bg-sage/10 p-5"
                    data-testid="customer-pickup-code-card"
                  >
                    <div className="flex flex-wrap items-center justify-between gap-2">
                      <h3 className="font-semibold text-ink">
                        Your pickup code
                      </h3>
                      <Button
                        variant="ghost"
                        className="px-3 py-1.5 text-xs"
                        disabled={refreshingCode}
                        onClick={() => void refreshActiveCode()}
                      >
                        {refreshingCode ? 'Retrieving…' : 'Refresh code'}
                      </Button>
                    </div>
                    {isCodeDisabled ? (
                      <p className="mt-2 text-sm text-red-700" role="alert">
                        This pickup code has been disabled after too many
                        incorrect verification attempts. Ask the restaurant
                        owner or manager to reissue a new code, then tap
                        Refresh code.
                      </p>
                    ) : displayedPickupCode && !isCodeExpired ? (
                      <>
                        <p
                          className="mt-3 font-display text-4xl font-semibold tracking-[0.25em] text-ink"
                          aria-label="Four-digit pickup code"
                        >
                          {displayedPickupCode}
                        </p>
                        <p className="mt-2 text-sm text-ink-muted">
                          Show this four-digit code to the restaurant when picking
                          up your order.
                        </p>
                        {displayedReissuedAt ? (
                          <p className="mt-1 text-xs text-ink-muted">
                            Replacement code issued{' '}
                            {formatTimestamp(displayedReissuedAt)}
                          </p>
                        ) : null}
                        {displayedExpiresAt ? (
                          <p className="mt-1 text-xs text-ink-muted">
                            Expires {formatTimestamp(displayedExpiresAt)}
                          </p>
                        ) : null}
                      </>
                    ) : isCodeExpired ? (
                      <p className="mt-2 text-sm text-red-700" role="alert">
                        This pickup code expired on{' '}
                        {displayedExpiresAt ? formatTimestamp(displayedExpiresAt) : 'record'}.
                      </p>
                    ) : pickupCodeQuery.isPending ? (
                      <PickupCodeSkeleton />
                    ) : (
                      <p className="mt-2 text-sm text-ink-muted" role="status">
                        Pickup code is unavailable right now. Try refreshing.
                      </p>
                    )}
                    {pickupCodeError ? (
                      <p className="mt-2 text-sm text-red-700" role="alert">
                        {pickupCodeError}
                      </p>
                    ) : null}
                  </div>
                ) : activeOrder.order_status === 'completed' ? (
                  <div
                    className="mt-5 rounded-2xl border border-green-300 bg-green-50 p-4 text-green-950"
                    role="status"
                  >
                    <p className="font-semibold">Order completed</p>
                    <p className="mt-1 text-sm">
                      {displayedRedeemedAt
                        ? `Pickup verified on ${formatTimestamp(displayedRedeemedAt)}.`
                        : 'Your pickup order has been completed.'}
                    </p>
                  </div>
                ) : activeOrder.order_status === 'cancelled' ||
                  activeOrder.order_status === 'rejected' ? (
                  <div
                    className="mt-5 rounded-2xl border border-red-200 bg-red-50 p-4 text-red-950"
                    role="status"
                  >
                    <p className="font-semibold">
                      {activeOrder.order_status === 'rejected'
                        ? 'Order rejected'
                        : 'Order cancelled'}
                    </p>
                    <p className="mt-1 text-sm">
                      {activeOrder.cancellation_reason ??
                        (activeOrder.order_status === 'rejected'
                          ? 'This order was rejected and any eligible payment is refunded automatically.'
                          : 'Order automatically cancelled because the restaurant did not confirm within the acceptance window.')}
                    </p>
                  </div>
                ) : activeOrder.order_status === 'pending_acceptance' ? (
                  <div className="mt-5 space-y-3">
                    {activeOrder.payment_status === 'success' ? (
                      <div
                        className="rounded-2xl border border-line bg-paper p-4"
                        role="status"
                      >
                        <p className="text-sm font-semibold text-ink">
                          Payment confirmed · Waiting for restaurant acceptance
                        </p>
                        {activeOrder.acceptance_deadline_at ? (
                          isAcceptanceDeadlinePassed ? (
                            <p className="mt-1 text-xs text-ink-muted">
                              Restaurant confirmation deadline (
                              {formatTimestamp(activeOrder.acceptance_deadline_at)}
                              ) has elapsed. Pending automatic cancellation and
                              refund update.
                            </p>
                          ) : (
                            <p className="mt-1 text-xs text-ink-muted">
                              Confirm by{' '}
                              {formatTimestamp(activeOrder.acceptance_deadline_at)}{' '}
                              {acceptanceDeadlineMs
                                ? `(${formatRemainingTime(acceptanceDeadlineMs, nowMs)} remaining)`
                                : ''}
                              . If not accepted in time, a full refund starts
                              automatically.
                            </p>
                          )
                        ) : (
                          <p className="mt-1 text-xs text-ink-muted">
                            Your payment is verified. Waiting for the restaurant
                            to confirm your order.
                          </p>
                        )}
                      </div>
                    ) : null}
                    <p className="rounded-xl border border-line bg-paper px-4 py-3 text-sm text-ink-muted">
                      Your four-digit pickup code will appear here once the
                      restaurant marks your order ready for pickup.
                    </p>
                  </div>
                ) : activeOrder.order_status === 'accepted' ||
                  activeOrder.order_status === 'preparing' ? (
                  <p className="mt-5 rounded-xl border border-line bg-paper px-4 py-3 text-sm text-ink-muted">
                    Your four-digit pickup code will appear here once the
                    restaurant marks your order ready for pickup.
                  </p>
                ) : null}

                <div className="mt-5 rounded-xl border border-line bg-paper p-4">
                  <div className="flex flex-wrap items-center justify-between gap-2">
                    <span className="text-xs font-semibold tracking-wide text-ink-muted uppercase">
                      {formatLocationType(activeOrder.order_location_type)}
                    </span>
                    <span className="text-xs capitalize text-ink-muted">
                      Payment: {activeOrder.payment_status.replaceAll('_', ' ')}
                    </span>
                  </div>
                  <p className="mt-2 text-sm font-medium text-ink">
                    {activeOrder.customer_location ?? 'Saved prior to location tracking'}
                  </p>
                  {activeOrder.special_instructions ? (
                    <p className="mt-2 text-xs text-ink-muted">
                      Note: {activeOrder.special_instructions}
                    </p>
                  ) : null}
                </div>

                {activeOrder.refund ? (
                  <div
                    className={`mt-4 rounded-xl border p-4 text-sm ${
                      activeOrder.refund.status === 'processed'
                        ? 'border-green-300 bg-green-50 text-green-950'
                        : activeOrder.refund.status === 'failed' ||
                            activeOrder.refund.status === 'reconciliation_required'
                          ? 'border-red-200 bg-red-50 text-red-950'
                          : 'border-amber-300 bg-amber-50 text-amber-950'
                    }`}
                    role="status"
                  >
                    <p className="font-semibold">
                      {activeOrder.refund.status === 'processed'
                        ? `Refund completed: ${formatRupees(activeOrder.refund.amount)}`
                        : activeOrder.refund.status === 'pending'
                          ? `Refund processing: ${formatRupees(activeOrder.refund.amount)}`
                          : `Refund needs support review: ${formatRupees(activeOrder.refund.amount)}`}
                    </p>
                    <p className="mt-1">{activeOrder.refund.reason}</p>
                    {activeOrder.refund.status === 'processed' &&
                    activeOrder.refund.processed_at ? (
                      <p className="mt-1 text-xs">
                        Processed on{' '}
                        {formatTimestamp(activeOrder.refund.processed_at)}.
                      </p>
                    ) : activeOrder.refund.status === 'pending' ? (
                      <p className="mt-1 text-xs">
                        Full refund is underway and will complete once confirmed
                        by the payment provider.
                      </p>
                    ) : (
                      <p className="mt-1 text-xs">
                        Your payment record is safe, and our support team has
                        flagged this refund for review. Share order{' '}
                        {activeOrder.order_number} if you need assistance.
                      </p>
                    )}
                  </div>
                ) : null}

                <div className="mt-5">
                  <h3 className="text-sm font-semibold text-ink">Items</h3>
                  <ul className="mt-2 divide-y divide-line rounded-xl border border-line bg-paper">
                    {activeOrder.items.map((item, index) => (
                      <li
                        key={`${item.item_name}-${index}`}
                        className="flex items-center justify-between gap-4 px-4 py-3 text-sm"
                      >
                        <div>
                          <span className="font-medium text-ink">
                            {item.quantity} × {item.item_name}
                          </span>
                          <span className="ml-2 text-xs text-ink-muted">
                            ({formatRupees(item.unit_price)} each)
                          </span>
                        </div>
                        <span className="font-semibold text-ink">
                          {formatRupees(item.line_total)}
                        </span>
                      </li>
                    ))}
                  </ul>
                  <div className="mt-3 flex items-center justify-between text-base font-semibold text-ink">
                    <span>Total</span>
                    <span>{formatRupees(activeOrder.total_amount)}</span>
                  </div>
                </div>
              </section>
            ) : null}
          </div>
        )}
      </Container>
    </AppShell>
  )
}
