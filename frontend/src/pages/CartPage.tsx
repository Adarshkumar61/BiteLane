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
import {
  ApiError,
  createOrder,
  fetchCurrentProfile,
  fetchOrder,
  fetchPaymentAttempt,
  fetchPublicRestaurant,
  startPaymentAttempt,
  verifyPaymentAttempt,
} from '@/lib/api'
import {
  loadRazorpayCheckout,
  openRazorpayCheckout,
  type RazorpayCheckoutResult,
  type RazorpayPaymentFailure,
} from '@/lib/razorpay-checkout'
import { amountToPaise, formatPaise, formatRupees } from '@/lib/money'
import {
  MAX_ITEM_QUANTITY,
  isCheckoutCartLocked,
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
  const setQuantity = useCartStore((state) => state.setQuantity)
  const removeItem = useCartStore((state) => state.removeItem)
  const clearCart = useCartStore((state) => state.clearCart)
  const clearPurchasedCart = useCartStore((state) => state.clearPurchasedCart)
  const setCheckoutProgress = useCartStore((state) => state.setCheckoutProgress)
  const setCheckoutOwner = useCartStore((state) => state.setCheckoutOwner)
  const resetCheckout = useCartStore((state) => state.resetCheckout)
  const [checkoutBusy, setCheckoutBusy] = useState(false)
  const [checkoutError, setCheckoutError] = useState<string | null>(null)
  const [checkoutMessage, setCheckoutMessage] = useState<string | null>(null)
  const verificationInProgress = useRef(false)
  const checkoutStarting = useRef(false)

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

  const savedOrderQuery = useQuery({
    queryKey: ['customer-order', session?.user.id, checkout.orderId],
    queryFn: ({ signal }) => fetchOrder(checkout.orderId ?? '', { signal }),
    enabled: Boolean(session && checkout.orderId && !checkout.customerLocation),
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
      items.length > 0
    ) {
      clearPurchasedCart()
    }
  }, [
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
      clearPurchasedCart()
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
          'Payment was not confirmed. Check its status before trying again.',
      )
      return
    }
    await verifyFromCheckout(orderId, paymentId, {
      razorpay_order_id: providerOrderId,
      razorpay_payment_id: providerPaymentId,
    })
  }

  async function openCheckout(attempt: PaymentAttempt, orderNumber: string | null) {
    if (!attempt.checkout) {
      setCheckoutMessage(paymentStatusMessage(attempt))
      return
    }
    await loadRazorpayCheckout()
    const options = {
      key: attempt.checkout.key,
      amount: attempt.checkout.amount,
      currency: attempt.checkout.currency,
      name: 'BiteLane',
      description: orderNumber
        ? `Campus food order ${orderNumber}`
        : 'Campus food order',
      order_id: attempt.checkout.order_id,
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
            'Checkout closed. Payment is not confirmed; you can reopen checkout or check its status.',
          )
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

  const effectiveLocationType =
    checkout.orderLocationType ?? savedOrderQuery.data?.order_location_type ?? null
  const effectiveCustomerLocation =
    checkout.customerLocation || savedOrderQuery.data?.customer_location || ''
  const effectiveSpecialInstructions =
    checkout.specialInstructions ?? savedOrderQuery.data?.special_instructions ?? ''
  const trimmedLocation = effectiveCustomerLocation.trim()
  const trimmedInstructions = effectiveSpecialInstructions.trim()
  const hasValidLocation = Boolean(
    (effectiveLocationType === 'campus' || effectiveLocationType === 'outside') &&
      trimmedLocation.length > 0 &&
      trimmedLocation.length <= MAX_CUSTOMER_LOCATION_LENGTH &&
      trimmedInstructions.length <= MAX_SPECIAL_INSTRUCTIONS_LENGTH,
  )
  const cartLocked = isCheckoutCartLocked(checkout, items.length)
  const locationLocked = cartLocked

  function selectLocationType(nextType: OrderLocationType): void {
    if (locationLocked) {
      return
    }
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
    if (locationLocked) {
      return
    }
    setCheckoutError(null)
    setCheckoutProgress({
      ownerId: session?.user.id ?? checkout.ownerId,
      customerLocation: value,
    })
  }

  function updateSpecialInstructions(value: string): void {
    if (locationLocked) {
      return
    }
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
    setCheckoutBusy(true)
    setCheckoutError(null)
    setCheckoutMessage(null)
    try {
      const userId = session.user.id
      let progress = useCartStore.getState().checkout
      if (progress.ownerId !== userId) {
        setCheckoutOwner(userId)
        progress = useCartStore.getState().checkout
      }

      let orderId = progress.orderId
      let orderNumber = progress.orderNumber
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
        setCheckoutProgress({
          ownerId: userId,
          orderLocationType: selectedLocationType,
          customerLocation: validatedLocation,
          specialInstructions: validatedInstructions,
          orderIdempotencyKey: orderKey,
        })
        const order = await createOrder(
          {
            restaurant_slug: restaurantSlug,
            items: items.map((item) => ({
              menu_item_id: item.menuItemId,
              quantity: item.quantity,
            })),
            order_location_type: selectedLocationType,
            customer_location: validatedLocation,
            ...(validatedInstructions
              ? { special_instructions: validatedInstructions }
              : {}),
          },
          orderKey,
        )
        orderId = order.id
        orderNumber = order.order_number
        setCheckoutProgress({
          orderId,
          orderNumber,
          orderLocationType: order.order_location_type ?? selectedLocationType,
          customerLocation: order.customer_location ?? validatedLocation,
          specialInstructions: order.special_instructions ?? validatedInstructions,
        })
      }
      if (!orderId) {
        throw new Error('Order creation did not return an order ID.')
      }

      let attempt: PaymentAttempt | undefined
      if (progress.paymentId && progress.orderId === orderId) {
        attempt = await fetchPaymentAttempt(orderId, progress.paymentId)
        if (attempt.attempt_status === 'success') {
          queryClient.setQueryData(
            ['payment-attempt', userId, orderId, attempt.id],
            attempt,
          )
          applyPaymentAttempt(attempt)
          return
        }
        if (attempt.attempt_status === 'late_captured' || attempt.requires_reconciliation) {
          queryClient.setQueryData(
            ['payment-attempt', userId, orderId, attempt.id],
            attempt,
          )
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
          progress = {
            ...progress,
            paymentId: null,
            paymentIdempotencyKey: createIdempotencyKey(),
          }
          setCheckoutProgress({
            paymentId: null,
            paymentIdempotencyKey: progress.paymentIdempotencyKey,
          })
        }
      }

      if (!attempt || attempt.attempt_status === 'failed') {
        const paymentKey =
          progress.paymentIdempotencyKey ?? createIdempotencyKey()
        setCheckoutProgress({
          ownerId: userId,
          orderId,
          orderNumber,
          paymentIdempotencyKey: paymentKey,
        })
        attempt = await startPaymentAttempt(orderId, paymentKey)
        queryClient.setQueryData(
          ['payment-attempt', userId, orderId, attempt.id],
          attempt,
        )
        setCheckoutProgress({ paymentId: attempt.id })
      }

      if (!attempt) {
        throw new Error('Payment status could not be loaded. Please try again.')
      }
      queryClient.setQueryData(
        ['payment-attempt', userId, orderId, attempt.id],
        attempt,
      )
      if (attempt.attempt_status === 'success') {
        applyPaymentAttempt(attempt)
        return
      }
      await openCheckout(attempt, orderNumber)
    } catch (error) {
      if (error instanceof ApiError && error.status === 404) {
        resetCheckout()
      }
      setCheckoutError(
        error instanceof Error
          ? error.message
          : 'Checkout could not be started. Please try again.',
      )
    } finally {
      checkoutStarting.current = false
      setCheckoutBusy(false)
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
              disabled={checkoutBusy || cartLocked}
              onClick={() => {
                if (!checkoutBusy && !cartLocked) {
                  clearCart()
                }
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
              {cartLocked ? (
                <p
                  className="mb-4 rounded-xl border border-line bg-card px-4 py-3 text-sm text-ink-muted"
                  role="status"
                >
                  Cart items are locked while an order request or payment is in progress.
                </p>
              ) : null}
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
                        disabled={checkoutBusy || cartLocked || cartItem.quantity <= 1}
                        onClick={() => {
                          if (!checkoutBusy && !cartLocked) {
                            setQuantity(
                              cartItem.menuItemId,
                              cartItem.quantity - 1,
                            )
                          }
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
                        disabled={
                          checkoutBusy ||
                          cartLocked ||
                          cartItem.quantity >= MAX_ITEM_QUANTITY
                        }
                        onClick={() => {
                          if (!checkoutBusy && !cartLocked) {
                            setQuantity(
                              cartItem.menuItemId,
                              cartItem.quantity + 1,
                            )
                          }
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
                        disabled={checkoutBusy || cartLocked}
                        onClick={() => {
                          if (!checkoutBusy && !cartLocked) {
                            removeItem(cartItem.menuItemId)
                          }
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
                    {savedOrderQuery.data
                      ? formatRupees(savedOrderQuery.data.subtotal)
                      : menuQuery.data
                        ? formatPaise(estimatedSubtotal)
                        : '—'}
                  </span>
                </div>
                <div className="flex justify-between gap-4 text-sm text-ink-muted">
                  <span>Pickup fee (no delivery charge)</span>
                  <span>₹0.00</span>
                </div>
                <div className="flex justify-between gap-4 border-t border-line pt-2 font-semibold text-ink">
                  <span>{savedOrderQuery.data ? 'Final order total' : 'Estimated total'}</span>
                  <span>
                    {savedOrderQuery.data
                      ? formatRupees(savedOrderQuery.data.total_amount)
                      : menuQuery.data
                        ? formatPaise(estimatedSubtotal)
                        : '—'}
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

                    {locationLocked ? (
                      <div
                        className="rounded-2xl border border-line bg-card p-5"
                        aria-label="Saved pickup location"
                      >
                        <div className="flex flex-wrap items-center justify-between gap-2">
                          <span className="inline-flex items-center gap-2 rounded-full border border-line bg-paper px-3 py-1 text-xs font-semibold tracking-wide text-ink uppercase">
                            {effectiveLocationType === 'outside'
                              ? 'Outside Campus pickup'
                              : 'Campus pickup'}
                          </span>
                          <span className="text-xs font-medium text-ink-muted">
                            Locked for this order
                          </span>
                        </div>
                        <p className="mt-3 text-sm font-medium text-ink">
                          {effectiveCustomerLocation || 'Saved with this order'}
                        </p>
                        {effectiveSpecialInstructions ? (
                          <p className="mt-2 text-xs text-ink-muted">
                            Special instructions: {effectiveSpecialInstructions}
                          </p>
                        ) : null}
                        <p className="mt-2 text-xs text-ink-muted">
                          {checkout.orderId
                            ? 'This location is already saved with your order and cannot be changed during payment.'
                            : 'An order request is already in progress with this location so retrying keeps your idempotency key safe.'}
                        </p>
                      </div>
                    ) : (
                      <>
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
                            disabled={checkoutBusy}
                            onClick={() => selectLocationType('campus')}
                            className={`flex cursor-pointer flex-col items-start rounded-2xl border p-4 text-left transition duration-150 active:scale-[0.98] disabled:cursor-not-allowed disabled:opacity-50 ${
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
                            disabled={checkoutBusy}
                            onClick={() => selectLocationType('outside')}
                            className={`flex cursor-pointer flex-col items-start rounded-2xl border p-4 text-left transition duration-150 active:scale-[0.98] disabled:cursor-not-allowed disabled:opacity-50 ${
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
                            disabled={checkoutBusy}
                            placeholder="Any spice preference or pickup note for the kitchen"
                            className="mt-2 w-full rounded-xl border border-line bg-card px-4 py-3 text-sm"
                            value={effectiveSpecialInstructions}
                            onChange={(event) => updateSpecialInstructions(event.target.value)}
                          />
                        </div>
                      </>
                    )}
                  </div>

                  <p className="mt-5 text-sm leading-relaxed text-ink-muted">
                    Secure payment is handled by Razorpay Checkout. BiteLane verifies every payment on the server; a paid order still awaits the restaurant&apos;s response.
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
