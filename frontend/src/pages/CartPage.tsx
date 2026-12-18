import { Building2, MapPin } from 'lucide-react'
import { useEffect, useMemo, useRef, useState } from 'react'
import { Link } from 'react-router-dom'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import { useAuth } from '@/auth/AuthContext'
import { AppShell } from '@/components/layout/AppShell'
import { ItemThumbnail } from '@/components/menu/ItemThumbnail'
import { Button, buttonClassName } from '@/components/ui/Button'
import { Container } from '@/components/ui/Container'
import { CartSkeleton } from '@/components/ui/Skeleton'
import { useMenuRealtime } from '@/hooks/useMenuRealtime'
import {
  ApiError,
  createOrder,
  fetchCurrentProfile,
  fetchPaymentAttempt,
  fetchPublicRestaurant,
  startPaymentAttempt,
  verifyPaymentAttempt,
} from '@/lib/api'
import { getVendorAvailabilityLabel } from '@/lib/restaurant-schedule'
import {
  loadRazorpayCheckout,
  openRazorpayCheckout,
  type RazorpayCheckoutOptions,
  type RazorpayCheckoutResult,
  type RazorpayPaymentFailure,
} from '@/lib/razorpay-checkout'
import { amountToPaise, formatPaise, formatRupees } from '@/lib/money'
import {
  MAX_ITEM_QUANTITY,
  buildCartCheckoutFingerprint,
  useCartStore,
} from '@/stores/cart-store'
import type {
  CheckoutVerification,
  OrderLocationType,
  PaymentAttempt,
} from '@/types'

const CAMPUS_PICKUP_SUGGESTIONS = [
  'Main Gate',
  'Hostel Block',
  'Academic Block',
  'Library Courtyard',
]

const MAX_CUSTOMER_LOCATION_LENGTH = 500
const MAX_SPECIAL_INSTRUCTIONS_LENGTH = 1000

function createIdempotencyKey(): string {
  if (!globalThis.crypto?.randomUUID) {
    throw new Error('Secure checkout is unavailable in this browser.')
  }
  return globalThis.crypto.randomUUID()
}

function paymentStatusMessage(attempt: PaymentAttempt): string {
  if (attempt.requires_reconciliation) {
    return 'The payment needs manual reconciliation. Do not retry or create another payment for this order.'
  }
  if (attempt.order_status === 'expired') {
    return 'This checkout expired. Start a new checkout to continue.'
  }
  if (attempt.attempt_status === 'failed') {
    return 'The payment was not completed. You can try again securely.'
  }
  if (attempt.attempt_status === 'expired') {
    return 'This checkout expired. Start a new checkout to continue.'
  }
  if (attempt.attempt_status === 'late_captured') {
    return 'A captured payment needs manual reconciliation. The order is not confirmed.'
  }
  return attempt.message ?? 'Payment is not confirmed yet. You can check again or reopen checkout.'
}

export function CartPage() {
  const { session, loading: authLoading } = useAuth()
  const queryClient = useQueryClient()
  const restaurantSlug = useCartStore((state) => state.restaurantSlug)
  const items = useCartStore((state) => state.items)
  const checkout = useCartStore((state) => state.checkout)
  const previousOrder = useCartStore((state) => state.previousOrder)
  const setQuantity = useCartStore((state) => state.setQuantity)
  const removeItem = useCartStore((state) => state.removeItem)
  const clearCart = useCartStore((state) => state.clearCart)
  const clearPurchasedCart = useCartStore((state) => state.clearPurchasedCart)
  const setCheckoutProgress = useCartStore((state) => state.setCheckoutProgress)
  const setCheckoutOwner = useCartStore((state) => state.setCheckoutOwner)
  const detachOrderForModification = useCartStore(
    (state) => state.detachOrderForModification,
  )
  const resetCheckout = useCartStore((state) => state.resetCheckout)
  const [checkoutBusy, setCheckoutBusy] = useState(false)
  const [checkoutError, setCheckoutError] = useState<string | null>(null)
  const [checkoutMessage, setCheckoutMessage] = useState<string | null>(null)
  const verificationInProgress = useRef(false)
  const checkoutStarting = useRef(false)
  const activeCheckoutOpRef = useRef(0)

  const menuQuery = useQuery({
    queryKey: ['public-restaurant', 'checkout', restaurantSlug],
    queryFn: ({ signal }) =>
      fetchPublicRestaurant(restaurantSlug ?? '', { signal, cache: 'no-store' }),
    enabled: Boolean(restaurantSlug && items.length > 0),
    retry: false,
    refetchOnWindowFocus: false,
    staleTime: 0,
    gcTime: 30_000,
  })
  useMenuRealtime({
    restaurantSlug,
    enabled: Boolean(restaurantSlug && items.length > 0 && menuQuery.isSuccess),
  })

  const paymentAttemptQuery = useQuery({
    queryKey: [
      'payment-attempt',
      session?.user.id,
      checkout.orderId,
      checkout.paymentId,
    ],
    queryFn: ({ signal }) =>
      fetchPaymentAttempt(checkout.orderId ?? '', checkout.paymentId ?? '', { signal }),
    enabled: Boolean(session && checkout.orderId && checkout.paymentId),
    retry: false,
    refetchOnWindowFocus: false,
  })

  const profileQuery = useQuery({
    queryKey: ['current-profile', session?.user.id],
    queryFn: ({ signal }) => fetchCurrentProfile({ signal }),
    enabled: Boolean(session),
    retry: false,
    refetchOnWindowFocus: false,
  })

  useEffect(() => {
    const userId = session?.user.id
    if (userId && checkout.ownerId !== userId) {
      setCheckoutOwner(userId)
    }
  }, [checkout.ownerId, session?.user.id, setCheckoutOwner])

  useEffect(() => {
    const attempt = paymentAttemptQuery.data
    if (
      attempt?.attempt_status === 'success' &&
      attempt.order_payment_status === 'success' &&
      items.length > 0 &&
      checkout.orderId === attempt.order_id
    ) {
      clearPurchasedCart()
    }
  }, [
    checkout.orderId,
    clearPurchasedCart,
    items.length,
    paymentAttemptQuery.data,
  ])

  const menuItemById = useMemo(() => {
    const menuItems = [
      ...(menuQuery.data?.categories.flatMap((category) => category.items) ?? []),
      ...(menuQuery.data?.uncategorized_items ?? []),
    ]
    return new Map(menuItems.map((item) => [item.id, item]))
  }, [menuQuery.data])

  const cartItems = items.map((item) => ({
    ...item,
    menuItem: menuItemById.get(item.menuItemId),
  }))
  const hasUnavailableItems =
    menuQuery.isSuccess &&
    cartItems.some((item) => !item.menuItem || item.menuItem.is_available === false)
  const vendorAvailability = menuQuery.isSuccess
    ? getVendorAvailabilityLabel(menuQuery.data.restaurant)
    : null
  const isVendorClosed = Boolean(vendorAvailability && !vendorAvailability.isOpen)
  const estimatedSubtotal = cartItems.reduce(
    (subtotal, item) =>
      item.menuItem
        ? subtotal +
          amountToPaise(item.menuItem.price) * BigInt(item.quantity)
        : subtotal,
    0n,
  )

  function applyPaymentAttempt(attempt: PaymentAttempt): void {
    if (
      attempt.attempt_status === 'success' &&
      attempt.order_payment_status === 'success'
    ) {
      if (useCartStore.getState().checkout.orderId === attempt.order_id) {
        clearPurchasedCart()
      }
      setCheckoutError(null)
      setCheckoutMessage(null)
      return
    }
    setCheckoutMessage(paymentStatusMessage(attempt))
  }

  async function verifyFromCheckout(
    orderId: string,
    paymentId: string,
    result: CheckoutVerification,
  ): Promise<void> {
    if (verificationInProgress.current) {
      return
    }
    verificationInProgress.current = true
    setCheckoutBusy(true)
    setCheckoutError(null)
    setCheckoutMessage('Verifying payment with BiteLane…')
    try {
      await queryClient.cancelQueries({
        queryKey: ['payment-attempt', session?.user.id, orderId, paymentId],
      })
      const attempt = await verifyPaymentAttempt(orderId, paymentId, result)
      queryClient.setQueryData(
        ['payment-attempt', session?.user.id, orderId, paymentId],
        attempt,
      )
      applyPaymentAttempt(attempt)
    } catch (error) {
      setCheckoutError(
        error instanceof Error
          ? error.message
          : 'Payment verification could not be completed. Check the payment status before retrying.',
      )
      setCheckoutMessage('Payment is not confirmed. Do not submit a second payment while its status is unknown.')
    } finally {
      verificationInProgress.current = false
      setCheckoutBusy(false)
    }
  }

  async function syncPaymentAttemptState(
    orderId: string,
    paymentId: string,
  ): Promise<PaymentAttempt | null> {
    if (!session?.user.id) {
      return null
    }
    try {
      const refreshed = await queryClient.fetchQuery({
        queryKey: ['payment-attempt', session.user.id, orderId, paymentId],
        queryFn: ({ signal }) => fetchPaymentAttempt(orderId, paymentId, { signal }),
        staleTime: 0,
      })
      if (useCartStore.getState().checkout.orderId === orderId) {
        applyPaymentAttempt(refreshed)
      }
      return refreshed
    } catch {
      return null
    }
  }

  async function handleProviderFailure(
    orderId: string,
    paymentId: string,
    failure: RazorpayPaymentFailure,
  ): Promise<void> {
    const providerOrderId = failure.error?.metadata?.order_id
    const providerPaymentId = failure.error?.metadata?.payment_id
    if (!providerOrderId || !providerPaymentId) {
      setCheckoutMessage(
        failure.error?.description ??
          'Payment was not confirmed. Checking latest payment status…',
      )
      await syncPaymentAttemptState(orderId, paymentId)
      return
    }
    await verifyFromCheckout(orderId, paymentId, {
      razorpay_order_id: providerOrderId,
      razorpay_payment_id: providerPaymentId,
    })
  }

  async function openCheckout(
    attempt: PaymentAttempt,
    orderNumber: string | null,
    guard: {
      opId: number
      userId: string
      expectedOrderId: string
      expectedOrderKey: string | null
      expectedPaymentKey: string
      expectedPaymentId: string
      expectedFingerprint: string
    },
  ) {
    if (!isCheckoutStillCurrent(guard)) {
      return
    }
    if (!attempt.checkout) {
      setCheckoutMessage(paymentStatusMessage(attempt))
      return
    }
    await loadRazorpayCheckout()
    if (!isCheckoutStillCurrent(guard)) {
      return
    }
    const prefill: NonNullable<RazorpayCheckoutOptions['prefill']> = {}
    const profileName = profileQuery.data?.full_name?.trim()
    const profileEmail = profileQuery.data?.email?.trim()
    const profilePhone = profileQuery.data?.phone?.trim()
    if (profileName) {
      prefill.name = profileName
    }
    if (profileEmail) {
      prefill.email = profileEmail
    }
    if (profilePhone) {
      prefill.contact = profilePhone
    }

    // Preserve native Razorpay Standard Checkout flows (Dynamic UPI QR on desktop,
    // UPI Intent on mobile) without forcing deprecated manual UPI Collect overrides.
    const options: RazorpayCheckoutOptions = {
      key: attempt.checkout.key,
      amount: attempt.checkout.amount,
      currency: attempt.checkout.currency,
      name: 'BiteLane',
      description: orderNumber
        ? `Campus food order ${orderNumber}`
        : 'Campus food order',
      order_id: attempt.checkout.order_id,
      ...(Object.keys(prefill).length > 0 ? { prefill } : {}),
      notes: {
        bitelane_order_id: attempt.order_id,
        ...(orderNumber ? { bitelane_order_number: orderNumber } : {}),
      },
      retry: { enabled: false },
      theme: { color: '#c2410c' },
      handler: (result: RazorpayCheckoutResult) => {
        void verifyFromCheckout(
          attempt.order_id,
          attempt.id,
          result,
        )
      },
      modal: {
        ondismiss: () => {
          setCheckoutMessage(
            'Checkout closed. Payment is not confirmed; checking current status…',
          )
          void syncPaymentAttemptState(attempt.order_id, attempt.id)
        },
      },
    }
    openRazorpayCheckout(options, (failure) => {
      void handleProviderFailure(
        attempt.order_id,
        attempt.id,
        failure,
      )
    })
  }

  function isCheckoutStillCurrent(params: {
    opId: number
    userId: string
    expectedOrderId: string | null
    expectedOrderKey: string | null
    expectedPaymentKey?: string | null
    expectedPaymentId?: string | null
    expectedFingerprint: string
  }): boolean {
    if (activeCheckoutOpRef.current !== params.opId) {
      return false
    }
    const latest = useCartStore.getState()
    if (latest.items.length === 0) {
      return false
    }
    if (latest.checkout.ownerId !== params.userId) {
      return false
    }
    if (latest.checkout.orderId !== params.expectedOrderId) {
      return false
    }
    if (latest.checkout.orderIdempotencyKey !== params.expectedOrderKey) {
      return false
    }
    if (
      params.expectedPaymentKey !== undefined &&
      latest.checkout.paymentIdempotencyKey !== params.expectedPaymentKey
    ) {
      return false
    }
    if (
      params.expectedPaymentId !== undefined &&
      latest.checkout.paymentId !== params.expectedPaymentId
    ) {
      return false
    }
    const currentFingerprint = buildCartCheckoutFingerprint({
      restaurantSlug: latest.restaurantSlug,
      items: latest.items,
      orderLocationType: latest.checkout.orderLocationType,
      customerLocation: latest.checkout.customerLocation,
      specialInstructions: latest.checkout.specialInstructions,
    })
    return currentFingerprint === params.expectedFingerprint
  }

  const effectiveLocationType = checkout.orderLocationType
  const effectiveCustomerLocation = checkout.customerLocation
  const effectiveSpecialInstructions = checkout.specialInstructions
  const trimmedLocation = effectiveCustomerLocation.trim()
  const trimmedInstructions = effectiveSpecialInstructions.trim()
  const hasValidLocation = Boolean(
    (effectiveLocationType === 'campus' || effectiveLocationType === 'outside') &&
      trimmedLocation.length > 0 &&
      trimmedLocation.length <= MAX_CUSTOMER_LOCATION_LENGTH &&
      trimmedInstructions.length <= MAX_SPECIAL_INSTRUCTIONS_LENGTH,
  )

  function selectLocationType(nextType: OrderLocationType): void {
    setCheckoutError(null)
    if (checkout.orderLocationType === nextType) {
      return
    }
    setCheckoutProgress({
      ownerId: session?.user.id ?? checkout.ownerId,
      orderLocationType: nextType,
      customerLocation: '',
    })
  }

  function updateCustomerLocation(value: string): void {
    setCheckoutError(null)
    setCheckoutProgress({
      ownerId: session?.user.id ?? checkout.ownerId,
      customerLocation: value,
    })
  }

  function updateSpecialInstructions(value: string): void {
    setCheckoutError(null)
    setCheckoutProgress({
      ownerId: session?.user.id ?? checkout.ownerId,
      specialInstructions: value,
    })
  }

  async function handleCheckout(): Promise<void> {
    if (
      checkoutStarting.current ||
      !session ||
      !restaurantSlug ||
      items.length === 0
    ) {
      return
    }
    const currentProgress = useCartStore.getState().checkout
    const profile = profileQuery.data
    if (
      !currentProgress.orderId &&
      profile?.role === 'customer' &&
      !profile.profile_completed
    ) {
      setCheckoutError(
        'Complete your profile (name, mobile number, and default location) before placing an order.',
      )
      return
    }
    const selectedLocationType = currentProgress.orderLocationType
    const validatedLocation = (currentProgress.customerLocation ?? '').trim()
    const validatedInstructions = (currentProgress.specialInstructions ?? '').trim()
    if (
      !currentProgress.orderId &&
      (
        (selectedLocationType !== 'campus' && selectedLocationType !== 'outside') ||
        !validatedLocation ||
        validatedLocation.length > MAX_CUSTOMER_LOCATION_LENGTH ||
        validatedInstructions.length > MAX_SPECIAL_INSTRUCTIONS_LENGTH
      )
    ) {
      setCheckoutError(
        'Choose Campus or Outside Campus and enter your pickup location before continuing.',
      )
      return
    }

    checkoutStarting.current = true
    const opId = ++activeCheckoutOpRef.current
    setCheckoutBusy(true)
    setCheckoutError(null)
    setCheckoutMessage(null)

    const userId = session.user.id
    let guardState = {
      opId,
      userId,
      expectedOrderId: null as string | null,
      expectedOrderKey: null as string | null,
      expectedFingerprint: '',
    }

    try {
      let progress = useCartStore.getState().checkout
      if (progress.ownerId !== userId) {
        setCheckoutOwner(userId)
        progress = useCartStore.getState().checkout
      }

      const initialState = useCartStore.getState()
      let boundFingerprint = buildCartCheckoutFingerprint({
        restaurantSlug: initialState.restaurantSlug,
        items: initialState.items,
        orderLocationType: initialState.checkout.orderLocationType,
        customerLocation: initialState.checkout.customerLocation,
        specialInstructions: initialState.checkout.specialInstructions,
      })

      let orderId = progress.orderId
      let orderNumber = progress.orderNumber
      let boundOrderKey = progress.orderIdempotencyKey
      guardState = {
        opId,
        userId,
        expectedOrderId: orderId,
        expectedOrderKey: boundOrderKey,
        expectedFingerprint: boundFingerprint,
      }

      if (!orderId) {
        if (
          (selectedLocationType !== 'campus' && selectedLocationType !== 'outside') ||
          !validatedLocation
        ) {
          throw new Error(
            'Choose Campus or Outside Campus and enter your pickup location before continuing.',
          )
        }
        const orderKey = progress.orderIdempotencyKey ?? createIdempotencyKey()
        boundOrderKey = orderKey
        const requestItems = initialState.items.map((item) => ({
          menu_item_id: item.menuItemId,
          quantity: item.quantity,
        }))
        guardState = {
          opId,
          userId,
          expectedOrderId: null,
          expectedOrderKey: orderKey,
          expectedFingerprint: boundFingerprint,
        }
        setCheckoutProgress({
          ownerId: userId,
          orderLocationType: selectedLocationType,
          customerLocation: validatedLocation,
          specialInstructions: validatedInstructions,
          orderIdempotencyKey: orderKey,
        })
        const order = await createOrder(
          {
            restaurant_slug: initialState.restaurantSlug ?? restaurantSlug,
            items: requestItems,
            order_location_type: selectedLocationType,
            customer_location: validatedLocation,
            ...(validatedInstructions
              ? { special_instructions: validatedInstructions }
              : {}),
          },
          orderKey,
        )
        if (!isCheckoutStillCurrent(guardState)) {
          const latestState = useCartStore.getState()
          if (latestState.items.length > 0 && latestState.checkout.ownerId === userId) {
            detachOrderForModification({
              ownerId: userId,
              orderId: order.id,
              orderNumber: order.order_number,
              paymentId: null,
            })
            setCheckoutMessage(
              `Order ${order.order_number} was created before your cart changes. Continue to payment below to place a new order for your updated cart.`,
            )
          }
          return
        }
        orderId = order.id
        orderNumber = order.order_number
        const resolvedLocation = order.customer_location ?? validatedLocation
        const resolvedInstructions = order.special_instructions ?? validatedInstructions
        const resolvedLocationType = order.order_location_type ?? selectedLocationType
        boundFingerprint = buildCartCheckoutFingerprint({
          restaurantSlug: useCartStore.getState().restaurantSlug,
          items: useCartStore.getState().items,
          orderLocationType: resolvedLocationType,
          customerLocation: resolvedLocation,
          specialInstructions: resolvedInstructions,
        })
        guardState = {
          opId,
          userId,
          expectedOrderId: orderId,
          expectedOrderKey: orderKey,
          expectedFingerprint: boundFingerprint,
        }
        setCheckoutProgress({
          orderId,
          orderNumber,
          orderLocationType: resolvedLocationType,
          customerLocation: resolvedLocation,
          specialInstructions: resolvedInstructions,
        })
      }
      if (!orderId) {
        throw new Error('Order creation did not return an order ID.')
      }

      progress = useCartStore.getState().checkout
      let attempt: PaymentAttempt | undefined
      if (progress.paymentId && progress.orderId === orderId) {
        const fetchedAttempt = await fetchPaymentAttempt(orderId, progress.paymentId)
        queryClient.setQueryData(
          ['payment-attempt', userId, orderId, fetchedAttempt.id],
          fetchedAttempt,
        )
        if (!isCheckoutStillCurrent(guardState)) {
          return
        }
        attempt = fetchedAttempt
        if (attempt.attempt_status === 'success') {
          applyPaymentAttempt(attempt)
          return
        }
        if (attempt.attempt_status === 'late_captured' || attempt.requires_reconciliation) {
          applyPaymentAttempt(attempt)
          return
        }
        if (
          attempt.attempt_status === 'expired' ||
          attempt.order_status === 'expired'
        ) {
          resetCheckout()
          setCheckoutMessage(paymentStatusMessage(attempt))
          return
        }
        if (attempt.attempt_status === 'failed') {
          const rotatedKey = createIdempotencyKey()
          setCheckoutProgress({
            paymentId: null,
            paymentIdempotencyKey: rotatedKey,
          })
          progress = useCartStore.getState().checkout
        }
      }

      if (!isCheckoutStillCurrent(guardState)) {
        return
      }

      let activePaymentKey = progress.paymentIdempotencyKey
      if (!attempt || attempt.attempt_status === 'failed') {
        const paymentKey = progress.paymentIdempotencyKey ?? createIdempotencyKey()
        activePaymentKey = paymentKey
        setCheckoutProgress({
          ownerId: userId,
          orderId,
          orderNumber,
          paymentIdempotencyKey: paymentKey,
        })
        const startedAttempt = await startPaymentAttempt(orderId, paymentKey)
        queryClient.setQueryData(
          ['payment-attempt', userId, orderId, startedAttempt.id],
          startedAttempt,
        )
        if (
          !isCheckoutStillCurrent({
            ...guardState,
            expectedPaymentKey: paymentKey,
          })
        ) {
          return
        }
        attempt = startedAttempt
        setCheckoutProgress({ paymentId: attempt.id })
      } else {
        queryClient.setQueryData(
          ['payment-attempt', userId, orderId, attempt.id],
          attempt,
        )
      }

      if (!attempt) {
        throw new Error('Payment status could not be loaded. Please try again.')
      }
      const finalPaymentKey =
        activePaymentKey ?? useCartStore.getState().checkout.paymentIdempotencyKey
      if (
        !finalPaymentKey ||
        !isCheckoutStillCurrent({
          ...guardState,
          expectedPaymentKey: finalPaymentKey,
          expectedPaymentId: attempt.id,
        })
      ) {
        return
      }
      if (attempt.attempt_status === 'success') {
        applyPaymentAttempt(attempt)
        return
      }
      await openCheckout(attempt, orderNumber, {
        opId,
        userId,
        expectedOrderId: orderId,
        expectedOrderKey: boundOrderKey,
        expectedPaymentKey: finalPaymentKey,
        expectedPaymentId: attempt.id,
        expectedFingerprint: boundFingerprint,
      })
    } catch (error) {
      if (!isCheckoutStillCurrent(guardState)) {
        return
      }
      if (error instanceof ApiError && error.status === 404) {
        resetCheckout()
      }
      setCheckoutError(
        error instanceof Error
          ? error.message
          : 'Checkout could not be started. Please try again.',
      )
    } finally {
      if (activeCheckoutOpRef.current === opId) {
        checkoutStarting.current = false
        setCheckoutBusy(false)
      }
    }
  }

  const savedAttempt = paymentAttemptQuery.data
  const confirmedOrderNumber =
    savedAttempt?.attempt_status === 'success' &&
    savedAttempt.order_payment_status === 'success'
      ? checkout.orderNumber ?? checkout.orderId
      : null
  const profileNeedsCompletion = Boolean(
    profileQuery.isSuccess &&
      profileQuery.data.role === 'customer' &&
      !profileQuery.data.profile_completed,
  )
  const checkoutDisabled =
    checkoutBusy ||
    paymentAttemptQuery.isFetching ||
    menuQuery.isPending ||
    menuQuery.isError ||
    hasUnavailableItems ||
    isVendorClosed ||
    items.length === 0 ||
    (!checkout.orderId && (!hasValidLocation || profileQuery.isPending || profileQuery.isError || profileNeedsCompletion))

  return (
    <AppShell>
      <Container className="max-w-3xl py-12 sm:py-16">
        <div className="flex flex-wrap items-end justify-between gap-4">
          <div>
            <p className="text-xs font-semibold tracking-[0.18em] text-chili uppercase">
              Customer cart
            </p>
            <h1 className="mt-3 font-display text-4xl font-semibold tracking-tight">
              Your cart
            </h1>
          </div>
          {items.length > 0 ? (
            <Button
              variant="ghost"
              onClick={() => {
                clearCart()
              }}
            >
              Clear cart
            </Button>
          ) : null}
        </div>

        {confirmedOrderNumber ? (
          <section className="mt-8 rounded-2xl border border-green-300 bg-green-50 p-6 text-green-950" role="status">
            <h2 className="font-semibold">Payment verified</h2>
            <p className="mt-2 text-sm leading-relaxed">
              Order {confirmedOrderNumber} is paid and is awaiting the restaurant&apos;s response. Payment does not mean the restaurant has accepted the order.
            </p>
            <div className="mt-5 flex flex-wrap gap-3">
              <Link className={buttonClassName('primary')} to="/orders">
                Track order &amp; pickup code
              </Link>
              <Link className={buttonClassName('secondary')} to="/#restaurants">
                Browse restaurants
              </Link>
            </div>
          </section>
        ) : null}

        {items.length === 0 ? (
          <section className="mt-8 rounded-2xl border border-line bg-card p-8 text-center">
            <p className="text-ink-muted">Your cart is empty.</p>
            <Link
              className={buttonClassName('primary', 'mt-5')}
              to="/#restaurants"
            >
              Browse restaurants
            </Link>
          </section>
        ) : (
          <>
            <section className="mt-8" aria-labelledby="cart-items-heading">
              <h2 id="cart-items-heading" className="sr-only">
                Cart items
              </h2>
              {menuQuery.isPending ? (
                <CartSkeleton label="Loading current menu prices…" />
              ) : null}
              {menuQuery.isFetching && !menuQuery.isPending ? (
                <p className="mb-4 text-sm text-ink-muted" role="status">
                  Refreshing current menu prices…
                </p>
              ) : null}
              {menuQuery.isError ? (
                <div className="mb-5 rounded-2xl border border-line bg-card p-5">
                  <p className="text-sm text-red-700" role="alert">
                    We could not load the current menu. Your cart is saved, but
                    item names and prices cannot be verified right now.
                  </p>
                  <Button
                    className="mt-4"
                    disabled={menuQuery.isFetching}
                    onClick={() => void menuQuery.refetch()}
                  >
                    {menuQuery.isFetching ? 'Retrying…' : 'Retry'}
                  </Button>
                </div>
              ) : null}
              {hasUnavailableItems ? (
                <p className="mb-5 rounded-xl border border-amber-300 bg-amber-50 p-4 text-sm text-amber-950" role="alert">
                  Some items are no longer available. Remove them before
                  continuing.
                </p>
              ) : null}
              {isVendorClosed && vendorAvailability ? (
                <p className="mb-5 rounded-xl border border-red-200 bg-red-50 p-4 text-sm text-red-700" role="alert">
                  This vendor is currently closed{vendorAvailability.detailText ? ` (${vendorAvailability.detailText})` : ''}. Checkout is paused until the vendor reopens.
                </p>
              ) : null}

              <div className="mb-4 flex flex-wrap items-center justify-between gap-2 text-sm text-ink-muted">
                <span>
                  Kitchen: <strong className="text-ink">{menuQuery.data?.restaurant.name ?? restaurantSlug}</strong> (one restaurant per checkout)
                </span>
                {restaurantSlug ? (
                  <Link className="font-semibold underline" to={`/r/${encodeURIComponent(restaurantSlug)}`}>
                    Add more items
                  </Link>
                ) : null}
              </div>
              <ul className="divide-y divide-line rounded-2xl border border-line bg-card">
                {cartItems.map((cartItem) => (
                  <li
                    className="flex flex-wrap items-center justify-between gap-4 p-5"
                    key={cartItem.menuItemId}
                  >
                    <div className="flex min-w-0 flex-1 items-start gap-3">
                      <ItemThumbnail
                        imageUrl={cartItem.menuItem?.image_url}
                        itemName={cartItem.menuItem?.name}
                        sizeClass="h-14 w-14"
                      />
                      <div className="min-w-0 flex-1">
                        <h3 className="font-semibold">
                          {cartItem.menuItem
                            ? cartItem.menuItem.name
                            : menuQuery.isSuccess
                              ? 'Unavailable menu item'
                              : 'Menu item'}
                        </h3>
                        {cartItem.menuItem ? (
                          <p className="mt-1 text-sm text-ink-muted">
                            {formatRupees(cartItem.menuItem.price)} each
                          </p>
                        ) : menuQuery.isSuccess ? (
                          <p className="mt-1 text-sm text-red-700">
                            No longer listed in the current menu.
                          </p>
                        ) : null}
                      </div>
                    </div>

                    <div className="flex items-center gap-2">
                      <Button
                        aria-label={`Decrease quantity of ${cartItem.menuItem?.name ?? 'unavailable item'}`}
                        variant="ghost"
                        className="h-11 w-11 px-0 py-0"
                        disabled={cartItem.quantity <= 1}
                        onClick={() => {
                          setQuantity(
                            cartItem.menuItemId,
                            cartItem.quantity - 1,
                          )
                        }}
                      >
                        −
                      </Button>
                      <span className="min-w-6 text-center" aria-live="polite">
                        {cartItem.quantity}
                      </span>
                      <Button
                        aria-label={`Increase quantity of ${cartItem.menuItem?.name ?? 'unavailable item'}`}
                        variant="ghost"
                        className="h-11 w-11 px-0 py-0"
                        disabled={cartItem.quantity >= MAX_ITEM_QUANTITY}
                        onClick={() => {
                          setQuantity(
                            cartItem.menuItemId,
                            cartItem.quantity + 1,
                          )
                        }}
                      >
                        +
                      </Button>
                    </div>

                    <div className="flex min-w-24 items-center justify-end gap-3">
                      <span className="font-semibold">
                        {cartItem.menuItem
                          ? formatPaise(
                              amountToPaise(cartItem.menuItem.price) *
                                BigInt(cartItem.quantity),
                            )
                          : '—'}
                      </span>
                      <Button
                        variant="ghost"
                        className="px-3 py-2"
                        onClick={() => {
                          removeItem(cartItem.menuItemId)
                        }}
                      >
                        Remove
                      </Button>
                    </div>
                  </li>
                ))}
              </ul>

              <div className="mt-6 space-y-2 rounded-2xl border border-line bg-card p-6">
                <div className="flex justify-between gap-4 text-sm text-ink-muted">
                  <span>Food subtotal</span>
                  <span>
                    {menuQuery.data ? formatPaise(estimatedSubtotal) : '—'}
                  </span>
                </div>
                <div className="flex justify-between gap-4 text-sm text-ink-muted">
                  <span>Pickup fee (no delivery charge)</span>
                  <span>₹0.00</span>
                </div>
                <div className="flex justify-between gap-4 border-t border-line pt-2 font-semibold text-ink">
                  <span>Estimated total</span>
                  <span>
                    {menuQuery.data ? formatPaise(estimatedSubtotal) : '—'}
                  </span>
                </div>
                <p className="pt-1 text-sm leading-relaxed text-ink-muted">
                  Displayed prices are estimates from the public menu. The
                  server revalidates item availability and final totals at checkout.
                </p>
              </div>
            </section>

            <section
              className="mt-6 rounded-2xl border border-line bg-paper p-6"
              aria-labelledby="checkout-heading"
            >
              <h2 id="checkout-heading" className="font-display text-xl font-semibold">
                Checkout
              </h2>
              {authLoading ? (
                <p className="mt-3 text-sm text-ink-muted" role="status">
                  Checking your account…
                </p>
              ) : session ? (
                <>
                  {!checkout.orderId && profileQuery.isPending ? (
                    <p className="mt-3 text-sm text-ink-muted" role="status">
                      Checking your customer profile…
                    </p>
                  ) : !checkout.orderId && profileQuery.isError ? (
                    <div className="mt-4 rounded-2xl border border-line bg-card p-5">
                      <p className="text-sm text-red-700" role="alert">
                        We could not confirm your customer profile details before checkout.
                      </p>
                      <Button
                        className="mt-3"
                        disabled={profileQuery.isFetching}
                        onClick={() => void profileQuery.refetch()}
                      >
                        {profileQuery.isFetching ? 'Retrying…' : 'Retry'}
                      </Button>
                    </div>
                  ) : !checkout.orderId && profileNeedsCompletion ? (
                    <div
                      className="mt-4 rounded-2xl border border-amber-300 bg-amber-50 p-5 text-amber-950"
                      role="alert"
                    >
                      <h3 className="font-semibold">Complete your profile before ordering</h3>
                      <p className="mt-1 text-sm leading-relaxed">
                        Add your full name, Indian mobile number (no SMS OTP required), and
                        default location to unlock checkout. You will still pick Campus or
                        Outside Campus pickup details for each order.
                      </p>
                      <Link
                        className={buttonClassName('primary', 'mt-4 inline-flex')}
                        to="/complete-profile"
                        state={{ from: { pathname: '/cart' } }}
                      >
                        Complete profile
                      </Link>
                    </div>
                  ) : null}
                  <div className="mt-4 space-y-4">
                    <div>
                      <h3 className="text-sm font-semibold text-ink">
                        Pickup location
                      </h3>
                      <p className="mt-1 text-sm text-ink-muted">
                        BiteLane is restaurant pickup only (no delivery). Tell the
                        restaurant where you will meet for pickup.
                      </p>
                    </div>

                    <div
                      className="grid gap-3 sm:grid-cols-2"
                      role="radiogroup"
                      aria-label="Pickup location type"
                    >
                      <button
                        type="button"
                        role="radio"
                        aria-label="Campus"
                        aria-checked={effectiveLocationType === 'campus'}
                        onClick={() => selectLocationType('campus')}
                        className={`flex cursor-pointer flex-col items-start rounded-2xl border p-4 text-left transition duration-150 active:scale-[0.98] ${
                          effectiveLocationType === 'campus'
                            ? 'border-sage bg-sage/10 ring-2 ring-sage/30'
                            : 'border-line bg-card hover:border-ink/40'
                        }`}
                      >
                        <span className="flex items-center gap-2 font-semibold text-ink">
                          <Building2 size={18} className="text-sage" aria-hidden />
                          Campus
                        </span>
                        <span className="mt-1 text-xs text-ink-muted">
                          Inside campus hostel, block, or building
                        </span>
                      </button>

                      <button
                        type="button"
                        role="radio"
                        aria-label="Outside Campus"
                        aria-checked={effectiveLocationType === 'outside'}
                        onClick={() => selectLocationType('outside')}
                        className={`flex cursor-pointer flex-col items-start rounded-2xl border p-4 text-left transition duration-150 active:scale-[0.98] ${
                          effectiveLocationType === 'outside'
                            ? 'border-chili bg-chili/10 ring-2 ring-chili/30'
                            : 'border-line bg-card hover:border-ink/40'
                        }`}
                      >
                        <span className="flex items-center gap-2 font-semibold text-ink">
                          <MapPin size={18} className="text-chili" aria-hidden />
                          Outside Campus
                        </span>
                        <span className="mt-1 text-xs text-ink-muted">
                          Outside-campus landmark, road, or address
                        </span>
                      </button>
                    </div>

                    {effectiveLocationType === 'campus' ? (
                      <div
                        className="space-y-3 rounded-2xl border border-sage/40 bg-sage/10 p-5"
                        data-testid="campus-location-panel"
                      >
                        <span className="inline-block rounded-full bg-sage px-3 py-1 text-xs font-semibold text-paper">
                          Campus pickup point
                        </span>
                        <label
                          className="block text-sm font-medium text-ink"
                          htmlFor="campus-location"
                        >
                          Where inside campus should the restaurant meet you?
                        </label>
                        <input
                          id="campus-location"
                          className="w-full rounded-xl border border-line bg-paper px-4 py-3 text-sm"
                          type="text"
                          maxLength={MAX_CUSTOMER_LOCATION_LENGTH}
                          required
                          placeholder="e.g. Hostel 4 gate, Academic Block B entrance"
                          value={effectiveCustomerLocation}
                          onChange={(event) => updateCustomerLocation(event.target.value)}
                        />
                        <div className="flex flex-wrap items-center gap-2">
                          <span className="text-xs text-ink-muted">
                            Common campus spots:
                          </span>
                          {CAMPUS_PICKUP_SUGGESTIONS.map((spot) => (
                            <button
                              key={spot}
                              type="button"
                              className="rounded-full border border-sage/40 bg-paper px-3 py-1 text-xs font-medium text-ink hover:bg-card"
                              onClick={() => updateCustomerLocation(spot)}
                            >
                              {spot}
                            </button>
                          ))}
                        </div>
                      </div>
                    ) : effectiveLocationType === 'outside' ? (
                      <div
                        className="space-y-3 rounded-2xl border border-chili/40 bg-card p-5"
                        data-testid="outside-location-panel"
                      >
                        <span className="inline-block rounded-full bg-chili px-3 py-1 text-xs font-semibold text-white">
                          Outside-campus pickup point
                        </span>
                        <label
                          className="block text-sm font-medium text-ink"
                          htmlFor="outside-location"
                        >
                          Where outside campus should the restaurant meet you?
                        </label>
                        <textarea
                          id="outside-location"
                          rows={3}
                          className="w-full rounded-xl border border-line bg-paper px-4 py-3 text-sm"
                          maxLength={MAX_CUSTOMER_LOCATION_LENGTH}
                          required
                          placeholder="e.g. Opposite East Gate, College Road, near Central Pharmacy"
                          value={effectiveCustomerLocation}
                          onChange={(event) => updateCustomerLocation(event.target.value)}
                        />
                        <p className="text-xs text-ink-muted">
                          Pickup only — no delivery riders or delivery charges. Provide a clear street or landmark outside campus.
                        </p>
                      </div>
                    ) : (
                      <p className="text-sm text-ink-muted" role="status">
                        Select Campus or Outside Campus to enter your pickup location.
                      </p>
                    )}
                    <div>
                      <label
                        className="block text-sm font-medium text-ink"
                        htmlFor="special-instructions"
                      >
                        Special instructions (optional)
                      </label>
                      <textarea
                        id="special-instructions"
                        rows={2}
                        maxLength={MAX_SPECIAL_INSTRUCTIONS_LENGTH}
                        placeholder="Any spice preference or pickup note for the kitchen"
                        className="mt-2 w-full rounded-xl border border-line bg-card px-4 py-3 text-sm"
                        value={effectiveSpecialInstructions}
                        onChange={(event) => updateSpecialInstructions(event.target.value)}
                      />
                    </div>
                  </div>

                  {previousOrder && !confirmedOrderNumber ? (
                    <div
                      className="mt-4 rounded-xl border border-amber-300 bg-amber-50 p-4 text-sm text-amber-950"
                      role="status"
                    >
                      <p className="font-medium">
                        Your cart or pickup details changed after order{' '}
                        {previousOrder.orderNumber ?? previousOrder.orderId} was created.
                      </p>
                      <p className="mt-1 text-xs leading-relaxed">
                        That earlier order stays unchanged on the server with its original items and pickup location. Continuing to payment creates a new order for your updated cart.{' '}
                        <Link
                          className="font-semibold underline"
                          to={`/orders/${previousOrder.orderId}`}
                        >
                          View earlier order
                        </Link>
                      </p>
                    </div>
                  ) : null}

                  <p className="mt-5 text-sm leading-relaxed text-ink-muted">
                    Secure payment is handled by Razorpay Checkout (UPI QR on desktop, UPI app intent on mobile, cards, and netbanking). BiteLane verifies every payment on the server; a paid order still awaits the restaurant&apos;s response.
                  </p>
                  {savedAttempt ? (
                    <p className="mt-3 text-sm text-ink-muted" role="status">
                      Payment status: {savedAttempt.order_payment_status.replaceAll('_', ' ')}.
                    </p>
                  ) : null}
                  {paymentAttemptQuery.isError ? (
                    <div className="mt-4">
                      <p className="text-sm text-red-700" role="alert">
                        Saved payment status could not be loaded. Check again before starting another payment.
                      </p>
                      <Button
                        className="mt-3"
                        disabled={paymentAttemptQuery.isFetching}
                        onClick={() => void paymentAttemptQuery.refetch()}
                      >
                        {paymentAttemptQuery.isFetching ? 'Checking…' : 'Check payment status'}
                      </Button>
                    </div>
                  ) : null}
                  {checkoutError ? (
                    <p className="mt-4 text-sm text-red-700" role="alert">
                      {checkoutError}
                    </p>
                  ) : null}
                  {checkoutMessage ? (
                    <p className="mt-4 text-sm text-ink-muted" role="status">
                      {checkoutMessage}
                    </p>
                  ) : null}
                  <Button
                    className="mt-4"
                    disabled={checkoutDisabled}
                    onClick={() => void handleCheckout()}
                  >
                    {checkoutBusy
                      ? 'Processing…'
                      : checkout.orderId
                        ? 'Continue secure checkout'
                        : 'Continue to payment'}
                  </Button>
                </>
              ) : (
                <div className="mt-4 rounded-2xl border border-line bg-card p-6 text-center">
                  <p className="text-sm leading-relaxed text-ink-muted">
                    Sign in is required before an order can be created.
                  </p>
                  <Link
                    className={buttonClassName('primary', 'mt-4')}
                    to="/login"
                    state={{ from: { pathname: '/cart' } }}
                  >
                    Sign in to continue
                  </Link>
                </div>
              )}
            </section>
          </>
        )}
      </Container>
    </AppShell>
  )
}
