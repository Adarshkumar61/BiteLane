import { useCallback, useEffect, useState, type FormEvent } from 'react'
import { Link, useParams } from 'react-router-dom'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { useAuth } from '@/auth/AuthContext'
import { AppShell } from '@/components/layout/AppShell'
import { PushNotificationSettings } from '@/components/notifications/PushNotificationSettings'
import { Button } from '@/components/ui/Button'
import { Container } from '@/components/ui/Container'
import { OrdersDashboardSkeleton } from '@/components/ui/Skeleton'
import { useOrderRealtime } from '@/hooks/useOrderRealtime'
import { useRepeatingOrderAlert } from '@/hooks/useRepeatingOrderAlert'
import {
  acceptRestaurantOrder,
  completeRestaurantOrderPickup,
  completeRestaurantOrderWithoutOtp,
  fetchMyRestaurantSummaries,
  fetchMyRestaurants,
  fetchRestaurant,
  fetchRestaurantOrders,
  readyRestaurantOrder,
  reissueRestaurantOrderPickupCode,
  rejectRestaurantOrder,
  verifyRestaurantOrderPickup,
} from '@/lib/api'
import { formatRupees } from '@/lib/money'
import type { OrderStatus, RestaurantOrder } from '@/types'

type OrderAction =
  | { kind: 'accept'; orderId: string }
  | { kind: 'ready'; orderId: string }
  | { kind: 'reissue'; orderId: string }
  | { kind: 'reject'; orderId: string; reason: string }
  | { kind: 'verify-pickup'; orderId: string; pickupCode: string }
  | { kind: 'complete-pickup'; orderId: string }
  | { kind: 'complete-without-otp'; orderId: string; reason: string }

function formatStatusLabel(status: OrderStatus): string {
  return status.replaceAll('_', ' ')
}

function formatLocationType(type: RestaurantOrder['order_location_type']): string {
  if (type === 'campus') {
    return 'CAMPUS'
  }
  if (type === 'outside') {
    return 'OUTSIDE'
  }
  return 'UNSPECIFIED'
}

function formatTimestamp(iso: string): string {
  const parsed = new Date(iso)
  if (Number.isNaN(parsed.getTime())) {
    return iso
  }
  return parsed.toLocaleString('en-IN', {
    dateStyle: 'medium',
    timeStyle: 'short',
  })
}

export function RestaurantOrdersPage() {
  const { restaurantId = '' } = useParams()
  const { session } = useAuth()
  const userId = session?.user.id ?? 'anonymous'
  const queryClient = useQueryClient()
  const [selectedOrderId, setSelectedOrderId] = useState<string | null>(null)
  const [statusFilter, setStatusFilter] = useState<'all' | OrderStatus>('all')
  const [visibleLimit, setVisibleLimit] = useState(50)
  const [pickupCodeInput, setPickupCodeInput] = useState('')
  const [bypassingOrderId, setBypassingOrderId] = useState<string | null>(null)
  const [bypassReason, setBypassReason] = useState('')
  const [rejectingOrderId, setRejectingOrderId] = useState<string | null>(null)
  const [rejectReason, setRejectReason] = useState('')
  const [actionMessage, setActionMessage] = useState<string | null>(null)
  const [nowMs, setNowMs] = useState(() => Date.now())

  useEffect(() => {
    const intervalId = window.setInterval(() => {
      setNowMs(Date.now())
    }, 5_000)
    return () => window.clearInterval(intervalId)
  }, [])

  const membershipsQuery = useQuery({
    queryKey: ['restaurants', userId, 'mine'],
    queryFn: ({ signal }) => fetchMyRestaurants({ signal }),
  })
  const membership = membershipsQuery.data?.find((entry) => entry.id === restaurantId)
  const approved = membership?.status === 'approved'

  const restaurantQuery = useQuery({
    queryKey: ['restaurant', userId, restaurantId],
    queryFn: ({ signal }) => fetchRestaurant(restaurantId, { signal }),
    enabled: approved,
  })

  const ordersQuery = useQuery({
    queryKey: [
      'restaurant',
      userId,
      restaurantId,
      'orders',
      statusFilter,
      visibleLimit,
    ],
    queryFn: ({ signal }) =>
      fetchRestaurantOrders(restaurantId, {
        limit: visibleLimit,
        orderStatus: statusFilter === 'all' ? undefined : statusFilter,
        signal,
      }),
    enabled: approved,
    staleTime: 0,
    gcTime: 60_000,
  })

  const handleRealtimeOrderPaid = useCallback(() => {
    if (!restaurantId) {
      return
    }
    void queryClient.invalidateQueries({
      queryKey: ['restaurant', userId, restaurantId, 'orders'],
    })
    void queryClient.invalidateQueries({
      queryKey: ['restaurants', userId, 'summary'],
    })
  }, [queryClient, restaurantId, userId])

  const summariesQuery = useQuery({
    queryKey: ['restaurants', userId, 'summary'],
    queryFn: async ({ signal }) =>
      (await fetchMyRestaurantSummaries({ signal })) ?? [],
    enabled: Boolean(
      approved &&
        session?.user.id &&
        typeof fetchMyRestaurantSummaries === 'function',
    ),
    retry: false,
  })
  const currentSummary = summariesQuery.data?.find((entry) => entry.id === restaurantId)

  const realtimeState = useOrderRealtime({
    topic: approved && restaurantId ? `restaurant:${restaurantId}` : null,
    eventName: 'order.paid',
    accessToken: session?.access_token,
    enabled: Boolean(approved && restaurantId && session?.access_token),
    onEvent: handleRealtimeOrderPaid,
  })

  const pendingAcceptanceCount = (ordersQuery.data ?? []).filter(
    (entry) => entry.order_status === 'pending_acceptance',
  ).length

  const orderAlert = useRepeatingOrderAlert({
    pendingCount: approved ? pendingAcceptanceCount : 0,
  })

  const activeOrder =
    ordersQuery.data?.find((entry) => entry.id === selectedOrderId) ??
    ordersQuery.data?.[0] ??
    null

  const mutation = useMutation({
    mutationFn: (action: OrderAction) => {
      switch (action.kind) {
        case 'accept':
          return acceptRestaurantOrder(restaurantId, action.orderId)
        case 'ready':
          return readyRestaurantOrder(restaurantId, action.orderId)
        case 'reissue':
          return reissueRestaurantOrderPickupCode(restaurantId, action.orderId)
        case 'reject':
          return rejectRestaurantOrder(restaurantId, action.orderId, action.reason)
        case 'verify-pickup':
          return verifyRestaurantOrderPickup(
            restaurantId,
            action.orderId,
            action.pickupCode,
          )
        case 'complete-pickup':
          return completeRestaurantOrderPickup(restaurantId, action.orderId)
        case 'complete-without-otp':
          return completeRestaurantOrderWithoutOtp(
            restaurantId,
            action.orderId,
            action.reason,
          )
      }
    },
    onMutate: async (action) => {
      if (action.kind !== 'accept') {
        return undefined
      }
      const ordersPrefix = ['restaurant', userId, restaurantId, 'orders'] as const
      await queryClient.cancelQueries({ queryKey: ordersPrefix })
      const previousQueries = queryClient.getQueriesData<RestaurantOrder[]>({
        queryKey: ordersPrefix,
      })
      queryClient.setQueriesData<RestaurantOrder[]>(
        { queryKey: ordersPrefix },
        (current) =>
          current?.map((entry) =>
            entry.id === action.orderId
              ? { ...entry, order_status: 'accepted' as OrderStatus }
              : entry,
          ),
      )
      return { previousQueries }
    },
    onSuccess: (updatedOrder, action) => {
      const ordersPrefix = ['restaurant', userId, restaurantId, 'orders'] as const
      queryClient.setQueriesData<RestaurantOrder[]>(
        { queryKey: ordersPrefix },
        (current) => {
          if (!current) {
            return [updatedOrder]
          }
          if (action.kind === 'reject') {
            return current.filter((entry) => entry.id !== updatedOrder.id)
          }
          return current.map((entry) =>
            entry.id === updatedOrder.id ? updatedOrder : entry,
          )
        },
      )
      if (action.kind === 'verify-pickup') {
        setPickupCodeInput('')
        setBypassingOrderId(null)
        setBypassReason('')
        setActionMessage(
          `Order ${updatedOrder.order_number} pickup verified and marked completed.`,
        )
      } else if (action.kind === 'complete-pickup') {
        setPickupCodeInput('')
        setBypassingOrderId(null)
        setBypassReason('')
        setActionMessage(
          `Order ${updatedOrder.order_number} completed without OTP (₹49 or below).`,
        )
      } else if (action.kind === 'complete-without-otp') {
        setPickupCodeInput('')
        setBypassingOrderId(null)
        setBypassReason('')
        setActionMessage(
          `Order ${updatedOrder.order_number} completed without OTP (audit recorded).`,
        )
      } else if (action.kind === 'reject') {
        setRejectingOrderId(null)
        setRejectReason('')
        setActionMessage(
          `Order ${updatedOrder.order_number} rejected and refund initiated.`,
        )
      } else if (action.kind === 'reissue') {
        setPickupCodeInput('')
        setActionMessage(
          `A replacement pickup code was issued for order ${updatedOrder.order_number}. Ask the customer for their new four-digit code.`,
        )
      } else if (action.kind === 'ready') {
        const otpRequiredForReady =
          updatedOrder.pickup_otp_required ??
          Number(updatedOrder.total_amount) > 49
        setActionMessage(
          otpRequiredForReady
            ? `Order ${updatedOrder.order_number} is ready for pickup. Ask the customer for their four-digit pickup code.`
            : `Order ${updatedOrder.order_number} is ready for pickup. No pickup OTP is required for orders of ₹49 or below.`,
        )
      } else {
        setActionMessage(
          `Order ${updatedOrder.order_number} updated to ${formatStatusLabel(updatedOrder.order_status)}.`,
        )
      }
      void queryClient.invalidateQueries({
        queryKey: ['restaurants', userId, 'summary'],
      })
    },
    onError: (_error, action, context) => {
      if (context?.previousQueries) {
        for (const [queryKey, data] of context.previousQueries) {
          queryClient.setQueryData(queryKey, data)
        }
      }
      if (action.kind === 'verify-pickup') {
        setPickupCodeInput('')
      }
    },
  })

  function runAction(action: OrderAction) {
    if (mutation.isPending) {
      return
    }
    setActionMessage(null)
    mutation.mutate(action)
  }

  function submitPickupCode(event: FormEvent<HTMLFormElement>, orderId: string) {
    event.preventDefault()
    const normalized = pickupCodeInput.replace(/\D/g, '')
    if (normalized.length !== 4 || mutation.isPending) {
      return
    }
    runAction({ kind: 'verify-pickup', orderId, pickupCode: normalized })
  }

  function submitBypassCompletion(event: FormEvent<HTMLFormElement>, orderId: string) {
    event.preventDefault()
    const trimmed = bypassReason.trim()
    if (!trimmed || mutation.isPending) {
      return
    }
    runAction({ kind: 'complete-without-otp', orderId, reason: trimmed })
  }

  function submitReject(event: FormEvent<HTMLFormElement>, orderId: string) {
    event.preventDefault()
    const trimmed = rejectReason.trim()
    if (!trimmed || mutation.isPending) {
      return
    }
    runAction({ kind: 'reject', orderId, reason: trimmed })
  }

  const acceptanceDeadlineMs = activeOrder?.acceptance_deadline_at
    ? new Date(activeOrder.acceptance_deadline_at).getTime()
    : null
  const isAcceptanceExpired = Boolean(
    activeOrder?.order_status === 'pending_acceptance' &&
      acceptanceDeadlineMs &&
      acceptanceDeadlineMs <= nowMs,
  )
  const isPickupDisabled = Boolean(activeOrder?.pickup_disabled_at)
  const canReissuePickupCode =
    membership?.role === 'owner' || membership?.role === 'manager'
  const activeExpiresAt = activeOrder?.pickup_expires_at
    ? new Date(activeOrder.pickup_expires_at).getTime()
    : null
  const isPickupExpired = Boolean(activeExpiresAt && activeExpiresAt <= nowMs)
  const requiresPickupOtp = activeOrder
    ? (activeOrder.pickup_otp_required ?? Number(activeOrder.total_amount) > 49)
    : false

  return (
    <AppShell>
      <Container className="max-w-5xl py-12 sm:py-16">
        <div className="flex flex-wrap items-center justify-between gap-3">
          <Link className="text-sm font-semibold underline" to="/restaurants">
            Back to your restaurants
          </Link>
          {approved ? (
            <Link
              className="text-sm font-semibold underline"
              to={`/restaurants/${encodeURIComponent(restaurantId)}`}
            >
              Menu and profile
            </Link>
          ) : null}
        </div>

        {membershipsQuery.isPending ? (
          <OrdersDashboardSkeleton label="Checking restaurant access…" />
        ) : membershipsQuery.isError ? (
          <div className="mt-8 rounded-2xl border border-line bg-card p-6">
            <p className="text-sm text-red-700" role="alert">
              {membershipsQuery.error.message}
            </p>
            <Button
              className="mt-4"
              onClick={() => void membershipsQuery.refetch()}
            >
              Retry
            </Button>
          </div>
        ) : !membership ? (
          <p className="mt-6 text-sm text-red-700" role="alert">
            You do not have access to this restaurant.
          </p>
        ) : !approved ? (
          <section className="mt-8 rounded-2xl border border-line bg-card p-6">
            <h1 className="font-display text-3xl font-semibold">{membership.name}</h1>
            <p className="mt-3 text-ink-muted">
              This restaurant is {membership.status}. Order operations are available only after approval.
            </p>
          </section>
        ) : (
          <>
            <div className="mt-6 flex flex-wrap items-end justify-between gap-4">
              <div>
                <p className="text-xs font-semibold tracking-[0.18em] text-chili uppercase">
                  Restaurant orders
                </p>
                <h1 className="mt-2 font-display text-3xl font-semibold">
                  {restaurantQuery.data?.name ?? membership.name}
                </h1>
                <p className="mt-1 text-sm text-ink-muted">
                  Your role: <span className="capitalize">{membership.role}</span> · Only paid orders appear here.
                </p>
                {currentSummary &&
                currentSummary.today_net_income != null &&
                currentSummary.lifetime_net_income != null ? (
                  <div className="mt-3 flex flex-wrap gap-2 text-xs">
                    <span className="rounded-full border border-sage/35 bg-sage/10 px-3 py-1 font-semibold text-ink">
                      Today&apos;s net income: {formatRupees(currentSummary.today_net_income)}
                    </span>
                    <span className="rounded-full border border-line bg-card px-3 py-1 font-semibold text-ink">
                      Lifetime net income: {formatRupees(currentSummary.lifetime_net_income)}
                    </span>
                  </div>
                ) : null}
              </div>
              <Button
                variant="ghost"
                disabled={ordersQuery.isFetching || mutation.isPending}
                onClick={() => void ordersQuery.refetch()}
              >
                {ordersQuery.isFetching ? 'Refreshing…' : 'Refresh orders'}
              </Button>
            </div>

            <div className="mt-5 space-y-4">
              {pendingAcceptanceCount > 0 ? (
                <div
                  className="flex flex-wrap items-center justify-between gap-4 rounded-2xl border border-chili/40 bg-chili/10 p-4"
                  role="status"
                  aria-live="polite"
                >
                  <div>
                    <p className="font-semibold text-ink">
                      <span
                        className="mr-2 inline-block h-2.5 w-2.5 rounded-full bg-chili motion-safe:animate-pulse motion-reduce:animate-none"
                        aria-hidden="true"
                      />
                      {pendingAcceptanceCount}{' '}
                      {pendingAcceptanceCount === 1
                        ? 'paid order waiting for acceptance'
                        : 'paid orders waiting for acceptance'}
                    </p>
                    <p className="mt-1 text-xs text-ink-muted">
                      Repeating in-app sound alerts play while this orders page stays open and unmuted. Enable push notifications below for alerts when the tab is closed.
                    </p>
                  </div>
                  <div className="flex flex-wrap items-center gap-2">
                    {!orderAlert.audioSupported ? (
                      <span className="text-xs text-ink-muted">
                        Audio alerts unavailable in this browser
                      </span>
                    ) : orderAlert.autoplayBlocked ? (
                      <Button
                        type="button"
                        onClick={() => orderAlert.enableAndPlaySound()}
                      >
                        Enable sound alert
                      </Button>
                    ) : null}
                    <Button
                      type="button"
                      variant="secondary"
                      onClick={() => orderAlert.toggleMute()}
                    >
                      {orderAlert.muted ? 'Unmute sound' : 'Mute sound'}
                    </Button>
                  </div>
                </div>
              ) : (
                <div className="flex flex-wrap items-center justify-between gap-3 text-xs text-ink-muted">
                  <span>
                    {realtimeState === 'connected'
                      ? 'Live order updates active'
                      : realtimeState === 'reconnecting'
                        ? 'Reconnecting live order updates…'
                        : 'Live updates pause when offline'}
                  </span>
                  {orderAlert.audioSupported ? (
                    <Button
                      type="button"
                      variant="ghost"
                      className="px-3 py-1 text-xs"
                      onClick={() => orderAlert.toggleMute()}
                    >
                      {orderAlert.muted ? 'Unmute sound alerts' : 'Mute sound alerts'}
                    </Button>
                  ) : (
                    <span>Audio alerts unavailable in this browser</span>
                  )}
                </div>
              )}

              <PushNotificationSettings context="restaurant" />
            </div>

            <div
              className="mt-6 flex flex-wrap gap-2"
              role="group"
              aria-label="Filter restaurant orders by status"
            >
              {(
                [
                  { value: 'all', label: 'All orders' },
                  { value: 'pending_acceptance', label: 'Pending orders' },
                  { value: 'accepted', label: 'Accepted orders' },
                  { value: 'preparing', label: 'Preparing' },
                  { value: 'ready_for_pickup', label: 'Ready for pickup' },
                  { value: 'completed', label: 'Completed orders' },
                  { value: 'rejected', label: 'Rejected orders' },
                  { value: 'cancelled', label: 'Cancelled orders' },
                ] as const
              ).map((option) => (
                <Button
                  key={option.value}
                  variant={statusFilter === option.value ? 'primary' : 'ghost'}
                  className="px-4 py-2 text-xs sm:text-sm"
                  onClick={() => {
                    setStatusFilter(option.value)
                    setVisibleLimit(50)
                  }}
                >
                  {option.label}
                </Button>
              ))}
            </div>

            {actionMessage ? (
              <p className="mt-5 text-sm text-sage" role="status">
                {actionMessage}
              </p>
            ) : null}
            {mutation.isError &&
            mutation.variables?.kind !== 'verify-pickup' &&
            mutation.variables?.kind !== 'complete-pickup' ? (
              <p className="mt-5 text-sm text-red-700" role="alert">
                {mutation.error.message}
              </p>
            ) : null}

            {ordersQuery.isPending ? (
              <OrdersDashboardSkeleton label="Loading paid orders…" />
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
            ) : ordersQuery.data.length === 0 ? (
              <section className="mt-8 rounded-2xl border border-line bg-card p-6">
                <p className="text-ink-muted">
                  No paid orders are waiting for this restaurant right now.
                </p>
              </section>
            ) : (
              <div className="mt-8 grid gap-6 lg:grid-cols-[0.9fr_1.1fr] lg:items-start">
                <section aria-label="Paid orders">
                  <ul className="space-y-3">
                    {ordersQuery.data.map((order) => {
                      const selected = order.id === activeOrder?.id
                      return (
                        <li key={order.id}>
                          <button
                            type="button"
                            onClick={() => {
                              setSelectedOrderId(order.id)
                              setPickupCodeInput('')
                              setBypassingOrderId(null)
                              setBypassReason('')
                              setRejectingOrderId(null)
                              setActionMessage(null)
                              mutation.reset()
                            }}
                            className={`w-full rounded-2xl border p-4 text-left transition ${
                              selected
                                ? 'border-chili bg-card ring-2 ring-chili/25'
                                : 'border-line bg-card hover:border-ink/40'
                            }`}
                          >
                            <div className="flex items-start justify-between gap-2">
                              <p className="text-sm font-bold leading-snug text-ink sm:text-base">
                                {order.items.length > 0
                                  ? order.items
                                      .slice(0, 2)
                                      .map((item) => `${item.quantity} × ${item.item_name}`)
                                      .join(', ') +
                                    (order.items.length > 2
                                      ? ` +${order.items.length - 2} more`
                                      : '')
                                  : 'Order items'}
                              </p>
                              <span className="shrink-0 font-display text-base font-bold text-ink">
                                {formatRupees(order.restaurant_amount ?? order.total_amount)}
                              </span>
                            </div>
                            <div className="mt-1.5 flex flex-wrap items-center justify-between gap-2 text-xs text-ink-muted">
                              <div className="flex flex-wrap items-center gap-1.5">
                                <span className="rounded-full border border-line bg-paper px-2 py-0.5 font-semibold text-ink">
                                  {formatLocationType(order.order_location_type)}
                                </span>
                                <span className="rounded-full border border-line bg-paper px-2 py-0.5 font-medium capitalize text-ink">
                                  {formatStatusLabel(order.order_status)}
                                </span>
                              </div>
                              <span className="truncate font-mono text-[10px] text-ink-muted/80">
                                #{order.order_number.slice(-6)}
                              </span>
                            </div>
                          </button>
                        </li>
                      )
                    })}
                  </ul>
                  {ordersQuery.data.length >= visibleLimit ? (
                    <div className="mt-4">
                      <Button
                        variant="ghost"
                        className="w-full"
                        disabled={ordersQuery.isFetching}
                        onClick={() => setVisibleLimit((current) => current + 50)}
                      >
                        {ordersQuery.isFetching ? 'Loading more…' : 'Load more orders'}
                      </Button>
                    </div>
                  ) : null}
                </section>

                {activeOrder ? (
                  <section
                    className="rounded-2xl border border-line bg-card p-6"
                    aria-label="Selected order details"
                  >
                    <div className="flex flex-wrap items-start justify-between gap-3 border-b border-line pb-4">
                      <div>
                        <h2 className="font-display text-2xl font-semibold">
                          {activeOrder.order_number}
                        </h2>
                        <p className="mt-1 text-xs text-ink-muted">
                          Placed {formatTimestamp(activeOrder.created_at)}
                        </p>
                      </div>
                      <span className="rounded-full border border-line bg-paper px-3 py-1 text-xs font-semibold capitalize text-ink">
                        {formatStatusLabel(activeOrder.order_status)}
                      </span>
                    </div>

                    <div className="mt-5 rounded-xl border border-line bg-paper p-4">
                      <div className="flex flex-wrap items-center justify-between gap-2">
                        <span className="rounded-full border border-line bg-card px-2.5 py-0.5 text-xs font-semibold tracking-wide text-ink uppercase">
                          {formatLocationType(activeOrder.order_location_type)}
                        </span>
                        <span className="text-xs text-ink-muted">
                          Restaurant pickup only
                        </span>
                      </div>
                      <p className="mt-2 text-sm font-medium text-ink">
                        {activeOrder.customer_location ?? 'Saved prior to location tracking'}
                      </p>
                      {activeOrder.special_instructions ? (
                        <p className="mt-2 text-xs text-ink-muted">
                          Customer note: {activeOrder.special_instructions}
                        </p>
                      ) : null}
                    </div>

                    <div className="mt-5">
                      <h3 className="text-sm font-semibold text-ink">Order items</h3>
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
                      <div className="mt-3 space-y-1 text-sm">
                        <div className="flex items-center justify-between text-ink-muted">
                          <span>Customer total</span>
                          <span>{formatRupees(activeOrder.total_amount)}</span>
                        </div>
                        {activeOrder.commission_amount != null ? (
                          <div className="flex items-center justify-between text-xs text-ink-muted">
                            <span>
                              {activeOrder.commission_bps != null
                                ? `BiteLane platform fee (${Number((activeOrder.commission_bps / 100).toFixed(2))}%)`
                                : 'BiteLane platform fee'}
                            </span>
                            <span>−{formatRupees(activeOrder.commission_amount)}</span>
                          </div>
                        ) : null}
                        <div className="flex items-center justify-between pt-1 text-base font-semibold text-ink">
                          <span>
                            {activeOrder.restaurant_amount != null
                              ? 'Your net payout'
                              : 'Order total'}
                          </span>
                          <span>{formatRupees(activeOrder.restaurant_amount ?? activeOrder.total_amount)}</span>
                        </div>
                      </div>
                    </div>

                    <div className="mt-6 border-t border-line pt-5">
                      {activeOrder.order_status === 'pending_acceptance' ? (
                        <div className="space-y-4">
                          {activeOrder.acceptance_deadline_at ? (
                            isAcceptanceExpired ? (
                              <p className="text-sm text-red-700" role="alert">
                                Acceptance window expired on{' '}
                                {formatTimestamp(activeOrder.acceptance_deadline_at)}
                                . This order can no longer be accepted and will
                                be cancelled automatically.
                              </p>
                            ) : (
                              <p className="text-xs text-ink-muted">
                                Accept by{' '}
                                {formatTimestamp(activeOrder.acceptance_deadline_at)}{' '}
                                to prevent automatic cancellation.
                              </p>
                            )
                          ) : null}
                          <div className="flex flex-wrap gap-3">
                            <Button
                              disabled={mutation.isPending || isAcceptanceExpired}
                              onClick={() =>
                                runAction({ kind: 'accept', orderId: activeOrder.id })
                              }
                            >
                              {mutation.isPending ? 'Updating…' : 'Accept order'}
                            </Button>
                            <Button
                              variant="ghost"
                              disabled={mutation.isPending || isAcceptanceExpired}
                              onClick={() => {
                                setRejectingOrderId(activeOrder.id)
                                mutation.reset()
                              }}
                            >
                              Reject & refund
                            </Button>
                          </div>

                          {rejectingOrderId === activeOrder.id ? (
                            <form
                              className="space-y-3 rounded-xl border border-red-200 bg-red-50 p-4"
                              onSubmit={(event) => submitReject(event, activeOrder.id)}
                            >
                              <label className="block text-sm font-medium text-ink">
                                Rejection reason
                                <textarea
                                  className="mt-2 w-full rounded-xl border border-line bg-paper px-3 py-2 text-sm"
                                  rows={2}
                                  minLength={1}
                                  maxLength={500}
                                  required
                                  placeholder="e.g. Kitchen closed early or item sold out"
                                  value={rejectReason}
                                  onChange={(event) => setRejectReason(event.target.value)}
                                />
                              </label>
                              <div className="flex flex-wrap gap-2">
                                <Button
                                  type="submit"
                                  disabled={mutation.isPending || !rejectReason.trim()}
                                >
                                  {mutation.isPending ? 'Submitting…' : 'Confirm rejection'}
                                </Button>
                                <Button
                                  variant="ghost"
                                  disabled={mutation.isPending}
                                  onClick={() => {
                                    setRejectingOrderId(null)
                                    setRejectReason('')
                                  }}
                                >
                                  Cancel
                                </Button>
                              </div>
                            </form>
                          ) : null}
                        </div>
                      ) : activeOrder.order_status === 'accepted' ||
                        activeOrder.order_status === 'preparing' ? (
                        <Button
                          disabled={mutation.isPending}
                          onClick={() =>
                            runAction({ kind: 'ready', orderId: activeOrder.id })
                          }
                        >
                          {mutation.isPending ? 'Updating…' : 'Mark ready for pickup'}
                        </Button>
                      ) : activeOrder.order_status === 'ready_for_pickup' &&
                        !requiresPickupOtp ? (
                        <div className="space-y-4 rounded-xl border border-sage/40 bg-sage/10 p-4">
                          <div>
                            <h3 className="font-semibold text-ink">
                              Complete pickup
                            </h3>
                            <p className="mt-1 text-sm text-ink-muted">
                              Orders of ₹49 or below do not require a pickup OTP. Hand over the order and mark pickup completed.
                            </p>
                          </div>
                          {mutation.isError &&
                          mutation.variables?.kind === 'complete-pickup' &&
                          mutation.variables?.orderId === activeOrder.id ? (
                            <p className="text-sm font-medium text-red-700" role="alert">
                              {mutation.error.message}
                            </p>
                          ) : null}
                          <Button
                            type="button"
                            disabled={mutation.isPending}
                            onClick={() =>
                              runAction({
                                kind: 'complete-pickup',
                                orderId: activeOrder.id,
                              })
                            }
                          >
                            {mutation.isPending &&
                            mutation.variables?.kind === 'complete-pickup'
                              ? 'Completing…'
                              : 'Complete pickup'}
                          </Button>
                        </div>
                      ) : activeOrder.order_status === 'ready_for_pickup' ? (
                        <div className="space-y-4">
                          <form
                            className="space-y-4 rounded-xl border border-sage/40 bg-sage/10 p-4"
                            onSubmit={(event) => submitPickupCode(event, activeOrder.id)}
                          >
                            <div>
                              <h3 className="font-semibold text-ink">
                                Verify Pickup OTP
                              </h3>
                              <p className="mt-1 text-sm text-ink-muted">
                                Enter the customer&apos;s four-digit code to complete pickup.
                              </p>
                            </div>

                            {isPickupDisabled ? (
                              <p className="text-sm text-red-700" role="alert">
                                This pickup code has been disabled after too many
                                incorrect attempts. Ask a restaurant owner or
                                manager to reissue a new code.
                              </p>
                            ) : isPickupExpired && activeOrder.pickup_expires_at ? (
                              <p className="text-sm text-red-700" role="alert">
                                This pickup code expired on{' '}
                                {formatTimestamp(activeOrder.pickup_expires_at)}.
                              </p>
                            ) : null}

                            {mutation.isError &&
                            mutation.variables?.kind === 'verify-pickup' &&
                            mutation.variables?.orderId === activeOrder.id ? (
                              <p className="text-sm font-semibold text-red-700" role="alert">
                                {mutation.error.message}
                              </p>
                            ) : null}

                            <label
                              className="block text-sm font-medium text-ink"
                              htmlFor="pickup-code-input"
                            >
                              Four-digit pickup code
                              <input
                                id="pickup-code-input"
                                className="mt-2 w-40 rounded-xl border border-line bg-paper px-4 py-3 text-center font-display text-2xl tracking-[0.25em]"
                                type="text"
                                inputMode="numeric"
                                autoComplete="off"
                                pattern="\d{4}"
                                maxLength={4}
                                placeholder="0000"
                                required
                                disabled={
                                  mutation.isPending ||
                                  isPickupDisabled ||
                                  isPickupExpired
                                }
                                value={pickupCodeInput}
                                onChange={(event) => {
                                  setPickupCodeInput(
                                    event.target.value.replace(/\D/g, '').slice(0, 4),
                                  )
                                  if (mutation.isError) {
                                    mutation.reset()
                                  }
                                }}
                              />
                            </label>
                            <div className="flex flex-wrap gap-3">
                              <Button
                                type="submit"
                                disabled={
                                  mutation.isPending ||
                                  isPickupDisabled ||
                                  isPickupExpired ||
                                  pickupCodeInput.length !== 4
                                }
                              >
                                {mutation.isPending &&
                                mutation.variables?.kind === 'verify-pickup'
                                  ? 'Verifying…'
                                  : 'Verify & complete pickup'}
                              </Button>
                              {canReissuePickupCode ? (
                                <Button
                                  type="button"
                                  variant="secondary"
                                  disabled={mutation.isPending}
                                  onClick={() =>
                                    runAction({
                                      kind: 'reissue',
                                      orderId: activeOrder.id,
                                    })
                                  }
                                >
                                  {mutation.isPending &&
                                  mutation.variables?.kind === 'reissue'
                                    ? 'Updating…'
                                    : 'Reissue pickup code'}
                                </Button>
                              ) : null}
                            </div>
                            {!canReissuePickupCode &&
                            (isPickupDisabled || isPickupExpired) ? (
                              <p className="text-xs text-ink-muted">
                                Only a restaurant owner or manager can reissue a
                                replacement pickup code.
                              </p>
                            ) : null}
                          </form>

                          <div className="rounded-xl border border-line bg-paper p-4">
                            <div className="flex flex-wrap items-center justify-between gap-3">
                              <div>
                                <p className="text-sm font-semibold text-ink">
                                  Customer unavailable to share OTP?
                                </p>
                                <p className="mt-1 text-xs text-ink-muted">
                                  Authorized staff can complete pickup without OTP by recording an audit reason.
                                </p>
                              </div>
                              <Button
                                type="button"
                                variant="secondary"
                                disabled={mutation.isPending}
                                onClick={() => {
                                  setBypassingOrderId(activeOrder.id)
                                  setBypassReason('')
                                  setActionMessage(null)
                                  mutation.reset()
                                }}
                              >
                                Complete Without OTP
                              </Button>
                            </div>
                          </div>

                          {bypassingOrderId === activeOrder.id ? (
                            <div
                              className="fixed inset-0 z-50 flex items-center justify-center bg-ink/50 p-4"
                              role="dialog"
                              aria-modal="true"
                              aria-labelledby="bypass-otp-dialog-title"
                            >
                              <form
                                className="w-full max-w-md space-y-4 rounded-2xl border border-line bg-card p-6 shadow-lg"
                                onSubmit={(event) =>
                                  submitBypassCompletion(event, activeOrder.id)
                                }
                              >
                                <div>
                                  <h4
                                    id="bypass-otp-dialog-title"
                                    className="font-display text-xl font-semibold text-ink"
                                  >
                                    Confirm completion without OTP
                                  </h4>
                                  <p className="mt-1 text-sm text-ink-muted">
                                    Order {activeOrder.order_number} will be marked completed without verifying a customer OTP. Your user ID, role, reason, and timestamp are logged in the permanent audit trail.
                                  </p>
                                </div>

                                <label
                                  className="block text-sm font-medium text-ink"
                                  htmlFor="otp-bypass-reason"
                                >
                                  Bypass reason
                                  <textarea
                                    id="otp-bypass-reason"
                                    className="mt-2 w-full rounded-xl border border-line bg-paper px-3 py-2 text-sm text-ink"
                                    rows={3}
                                    minLength={1}
                                    maxLength={500}
                                    required
                                    disabled={mutation.isPending}
                                    placeholder="Explain why OTP could not be verified (e.g. customer handed order in person, phone battery dead)"
                                    value={bypassReason}
                                    onChange={(event) => {
                                      setBypassReason(event.target.value)
                                      if (mutation.isError) {
                                        mutation.reset()
                                      }
                                    }}
                                  />
                                </label>

                                {mutation.isError ? (
                                  <p className="text-sm text-red-700" role="alert">
                                    {mutation.error.message}
                                  </p>
                                ) : null}

                                <div className="flex flex-wrap justify-end gap-2">
                                  <Button
                                    type="button"
                                    variant="ghost"
                                    disabled={mutation.isPending}
                                    onClick={() => {
                                      setBypassingOrderId(null)
                                      setBypassReason('')
                                      mutation.reset()
                                    }}
                                  >
                                    Cancel
                                  </Button>
                                  <Button
                                    type="submit"
                                    disabled={
                                      mutation.isPending ||
                                      !bypassReason.trim()
                                    }
                                  >
                                    {mutation.isPending &&
                                    mutation.variables?.kind ===
                                      'complete-without-otp'
                                      ? 'Completing…'
                                      : 'Confirm completion'}
                                  </Button>
                                </div>
                              </form>
                            </div>
                          ) : null}
                        </div>
                      ) : activeOrder.order_status === 'rejected' ? (
                        <div
                          className="rounded-xl border border-red-200 bg-red-50 p-4 text-sm text-red-950"
                          role="status"
                        >
                          <p className="font-semibold">
                            Rejected ({activeOrder.payment_status === 'refunded' ? 'Refund processed' : 'Refund initiated'})
                          </p>
                          <p className="mt-1">
                            {activeOrder.cancellation_reason ??
                              'This order was rejected by the restaurant and queued for a full customer refund.'}
                          </p>
                        </div>
                      ) : activeOrder.order_status === 'cancelled' ? (
                        <div
                          className="rounded-xl border border-red-200 bg-red-50 p-4 text-sm text-red-950"
                          role="status"
                        >
                          <p className="font-semibold">Cancelled</p>
                          <p className="mt-1">
                            {activeOrder.cancellation_reason ??
                              'Automatically cancelled because the restaurant acceptance deadline elapsed.'}
                          </p>
                        </div>
                      ) : activeOrder.order_status === 'completed' ? (
                        <div
                          className="rounded-xl border border-green-300 bg-green-50 p-4 text-sm text-green-950"
                          role="status"
                        >
                          <p className="font-semibold">Completed</p>
                          <p className="mt-1">
                            {activeOrder.pickup_redeemed_at
                              ? `Pickup verified on ${formatTimestamp(activeOrder.pickup_redeemed_at)}.`
                              : activeOrder.pickup_bypassed_at
                                ? `Completed without OTP (audit logged) on ${formatTimestamp(activeOrder.pickup_bypassed_at)}.`
                                : !requiresPickupOtp
                                  ? 'Pickup completed (no OTP required for ₹49 or below).'
                                  : 'Order completed without OTP.'}
                          </p>
                        </div>
                      ) : null}
                    </div>
                  </section>
                ) : null}
              </div>
            )}
          </>
        )}
      </Container>
    </AppShell>
  )
}
