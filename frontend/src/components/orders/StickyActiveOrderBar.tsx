import { useCallback, useEffect } from 'react'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import { UtensilsCrossed } from 'lucide-react'
import { Link, useLocation } from 'react-router-dom'
import { useOptionalAuth } from '@/auth/AuthContext'
import { buttonClassName } from '@/components/ui/Button'
import { useCurrentProfile } from '@/hooks/useCurrentProfile'
import { useOrderRealtime } from '@/hooks/useOrderRealtime'
import { fetchMyOrderPickupCode, fetchMyOrders } from '@/lib/api'
import { matchDefaultMenuImage } from '@/lib/default-menu-images'
import type { OrderRealtimeEventPayload, OrderStatus } from '@/types'

const HIDDEN_PATH_PREFIXES = [
  '/orders',
  '/cart',
  '/restaurants',
  '/admin',
  '/login',
  '/signup',
  '/auth/callback',
  '/complete-profile',
]

const ACTIVE_ORDER_STATUSES = new Set<OrderStatus>([
  'pending_acceptance',
  'accepted',
  'preparing',
  'ready_for_pickup',
])

const CUSTOMER_ORDER_REALTIME_EVENTS = [
  'order.accepted',
  'order.preparing',
  'order.ready_for_pickup',
  'order.completed',
  'order.rejected',
  'order.cancelled',
] as const

function formatCustomerStatusText(status: OrderStatus): string {
  switch (status) {
    case 'pending_acceptance':
      return 'Waiting for confirmation'
    case 'accepted':
    case 'preparing':
      return 'Order is preparing'
    case 'ready_for_pickup':
      return 'Ready for pickup'
    default:
      return status.replaceAll('_', ' ')
  }
}

export function StickyActiveOrderBar({
  elevatedAboveCart = false,
  onVisibilityChange,
}: {
  elevatedAboveCart?: boolean
  onVisibilityChange?: (visible: boolean) => void
} = {}) {
  const location = useLocation()
  const auth = useOptionalAuth()
  const session = auth?.session ?? null
  const userId = session?.user.id ?? null
  const queryClient = useQueryClient()

  const isExcludedRoute = HIDDEN_PATH_PREFIXES.some(
    (prefix) =>
      location.pathname === prefix || location.pathname.startsWith(`${prefix}/`),
  )

  const profileQuery = useCurrentProfile({
    enabled: Boolean(userId && !isExcludedRoute),
  })
  const profile = profileQuery.data ?? null

  const shouldTrackOrders = Boolean(
    userId &&
      !isExcludedRoute &&
      profile?.role === 'customer' &&
      !profile?.has_restaurant_access,
  )

  const ordersQuery = useQuery({
    queryKey: ['customer-orders', userId ?? 'anonymous'],
    queryFn: async ({ signal }) =>
      (await fetchMyOrders({ limit: 20, signal })) ?? [],
    enabled: Boolean(shouldTrackOrders && typeof fetchMyOrders === 'function'),
    staleTime: 10_000,
    gcTime: 60_000,
    retry: false,
  })

  const activeOrder =
    (ordersQuery.data ?? []).find(
      (order) =>
        order.payment_status === 'success' &&
        ACTIVE_ORDER_STATUSES.has(order.order_status),
    ) ?? null

  const otpRequired = activeOrder
    ? (activeOrder.pickup_otp_required ?? Number(activeOrder.total_amount) > 49)
    : false

  const pickupCodeQuery = useQuery({
    queryKey: ['customer-order-pickup-code', userId ?? 'anonymous', activeOrder?.id],
    queryFn: ({ signal }) =>
      fetchMyOrderPickupCode(activeOrder?.id ?? '', { signal }),
    enabled: Boolean(
      shouldTrackOrders &&
        activeOrder &&
        activeOrder.order_status === 'ready_for_pickup' &&
        otpRequired &&
        !activeOrder.pickup_code,
    ),
    staleTime: 0,
    gcTime: 30_000,
    retry: false,
  })

  const handleRealtimeEvent = useCallback(
    (payload?: OrderRealtimeEventPayload) => {
      if (!userId) {
        return
      }
      void queryClient.invalidateQueries({
        queryKey: ['customer-orders', userId],
      })
      const targetId = payload?.order_id ?? activeOrder?.id
      if (targetId) {
        void queryClient.invalidateQueries({
          queryKey: ['customer-order-pickup-code', userId, targetId],
        })
      }
    },
    [queryClient, userId, activeOrder?.id],
  )

  useOrderRealtime({
    topic: userId ? `customer:${userId}` : null,
    eventName: CUSTOMER_ORDER_REALTIME_EVENTS,
    accessToken: session?.access_token,
    enabled: Boolean(shouldTrackOrders && activeOrder && session?.access_token),
    onEvent: handleRealtimeEvent,
  })

  const isVisible = Boolean(shouldTrackOrders && activeOrder)

  useEffect(() => {
    onVisibilityChange?.(isVisible)
  }, [isVisible, onVisibilityChange])

  useEffect(() => {
    return () => {
      onVisibilityChange?.(false)
    }
  }, [onVisibilityChange])

  if (!isVisible || !activeOrder) {
    return null
  }

  const firstItem = activeOrder.items[0]
  const rawImage = firstItem?.image_url ?? activeOrder.restaurant.logo_url ?? null
  const displayImage = rawImage
    ? rawImage
    : firstItem
      ? matchDefaultMenuImage(firstItem.item_name, null)
      : null
  const itemSummary = firstItem
    ? activeOrder.items.length > 1
      ? `${firstItem.quantity} × ${firstItem.item_name} +${activeOrder.items.length - 1} more`
      : `${firstItem.quantity} × ${firstItem.item_name}`
    : activeOrder.restaurant.name
  const pickupCode =
    activeOrder.order_status === 'ready_for_pickup' && otpRequired
      ? (activeOrder.pickup_code ?? pickupCodeQuery.data?.pickup_code ?? null)
      : null

  return (
    <aside
      aria-label="Live active order status"
      className={
        elevatedAboveCart
          ? 'pointer-events-none fixed right-0 bottom-[calc(4.75rem+env(safe-area-inset-bottom))] left-0 z-40 px-3 sm:bottom-[calc(5.25rem+env(safe-area-inset-bottom))] sm:px-6'
          : 'pointer-events-none fixed right-0 bottom-0 left-0 z-40 px-3 pb-[calc(0.75rem+env(safe-area-inset-bottom))] sm:px-6'
      }
    >
      <div className="pointer-events-auto mx-auto flex max-w-3xl items-center justify-between gap-3 rounded-2xl border border-chili/35 bg-card/95 px-3.5 py-2.5 shadow-[0_14px_40px_-14px_rgba(28,25,23,0.38)] backdrop-blur sm:px-5 sm:py-3">
        <div className="flex min-w-0 items-center gap-3">
          {displayImage ? (
            <img
              src={displayImage}
              alt={firstItem?.item_name ?? activeOrder.restaurant.name}
              loading="lazy"
              className="h-11 w-11 shrink-0 rounded-xl border border-line object-cover bg-paper"
            />
          ) : (
            <span className="flex h-11 w-11 shrink-0 items-center justify-center rounded-xl bg-chili/10 text-chili">
              <UtensilsCrossed size={18} aria-hidden />
            </span>
          )}
          <div className="min-w-0">
            <div className="flex items-center gap-1.5">
              <span className="h-2 w-2 shrink-0 rounded-full bg-chili animate-pulse" aria-hidden />
              <p className="truncate text-xs font-semibold text-chili sm:text-sm">
                {formatCustomerStatusText(activeOrder.order_status)}
              </p>
            </div>
            <p className="truncate text-xs font-medium text-ink sm:text-sm">
              {itemSummary}
            </p>
            <p className="truncate text-[11px] text-ink-muted">
              {activeOrder.restaurant.name}
            </p>
          </div>
        </div>

        <div className="flex shrink-0 items-center gap-2">
          {activeOrder.order_status === 'ready_for_pickup' ? (
            otpRequired && pickupCode ? (
              <span className="rounded-xl border border-sage/40 bg-sage/10 px-2.5 py-1.5 font-display text-sm font-bold tracking-[0.16em] text-ink">
                OTP {pickupCode}
              </span>
            ) : !otpRequired ? (
              <span className="hidden rounded-xl border border-sage/30 bg-sage/10 px-2.5 py-1 text-[11px] font-semibold text-sage sm:inline-flex">
                No OTP needed
              </span>
            ) : null
          ) : null}
          <Link
            to={`/orders/${encodeURIComponent(activeOrder.id)}`}
            className={buttonClassName('primary', 'min-h-10 px-3.5 py-2 text-xs sm:text-sm')}
          >
            Track order
          </Link>
        </div>
      </div>
    </aside>
  )
}
