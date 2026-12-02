import { useEffect, useMemo, useRef, useState } from 'react'
import { Link } from 'react-router-dom'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import { useAuth } from '@/auth/AuthContext'
import { AppShell } from '@/components/layout/AppShell'
import { Button, buttonClassName } from '@/components/ui/Button'
import { Container } from '@/components/ui/Container'
import {
  ApiError,
  createOrder,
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
import { useCartStore } from '@/stores/cart-store'
import type { CheckoutVerification, PaymentAttempt } from '@/types'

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
    queryKey: ['public-restaurant', restaurantSlug],
    queryFn: () => fetchPublicRestaurant(restaurantSlug ?? ''),
    enabled: Boolean(restaurantSlug && items.length > 0),
    retry: false,
    refetchOnWindowFocus: false,
    staleTime: 0,
  })

  const paymentAttemptQuery = useQuery({
    queryKey: [
      'payment-attempt',
      session?.user.id,
      checkout.orderId,
      checkout.paymentId,
    ],
    queryFn: () =>
      fetchPaymentAttempt(checkout.orderId ?? '', checkout.paymentId ?? ''),
    enabled: Boolean(session && checkout.orderId && checkout.paymentId),
    retry: false,
    refetchOnWindowFocus: false,
  })

  useEffect(() => {
    const userId = session?.user.id
    if (userId && checkout.ownerId && checkout.ownerId !== userId) {
      resetCheckout()
    }
  }, [checkout.ownerId, resetCheckout, session?.user.id])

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
    menuQuery.isSuccess && cartItems.some((item) => !item.menuItem)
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

  async function handleCheckout(): Promise<void> {
    if (
      checkoutStarting.current ||
      !session ||
      !restaurantSlug ||
      items.length === 0
    ) {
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
        const orderKey = progress.orderIdempotencyKey ?? createIdempotencyKey()
        setCheckoutProgress({
          ownerId: userId,
          orderIdempotencyKey: orderKey,
        })
        const order = await createOrder(
          {
            restaurant_slug: restaurantSlug,
            items: items.map((item) => ({
              menu_item_id: item.menuItemId,
              quantity: item.quantity,
            })),
          },
          orderKey,
        )
        orderId = order.id
        orderNumber = order.order_number
        setCheckoutProgress({ orderId, orderNumber })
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
  const checkoutDisabled =
    checkoutBusy ||
    paymentAttemptQuery.isFetching ||
    menuQuery.isPending ||
    menuQuery.isError ||
    hasUnavailableItems ||
    items.length === 0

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
            <Button variant="ghost" disabled={checkoutBusy} onClick={clearCart}>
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
            <Link className={buttonClassName('primary', 'mt-5')} to="/#restaurants">
              Browse restaurants
            </Link>
          </section>
        ) : null}

        {items.length === 0 ? (
          <section className="mt-8 rounded-2xl border border-line bg-card p-6">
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
                <p className="mb-4 text-sm text-ink-muted" role="status">
                  Loading current menu prices…
                </p>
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

              <p className="mb-4 text-sm text-ink-muted">
                Restaurant: {menuQuery.data?.restaurant.name ?? restaurantSlug}
              </p>
              <ul className="divide-y divide-line rounded-2xl border border-line bg-card">
                {cartItems.map((cartItem) => (
                  <li
                    className="flex flex-wrap items-center justify-between gap-4 p-5"
                    key={cartItem.menuItemId}
                  >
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

                    <div className="flex items-center gap-2">
                      <Button
                        aria-label={`Decrease quantity of ${cartItem.menuItem?.name ?? 'unavailable item'}`}
                        variant="ghost"
                        className="h-9 w-9 px-0 py-0"
                        disabled={checkoutBusy || cartItem.quantity <= 1}
                        onClick={() =>
                          setQuantity(
                            cartItem.menuItemId,
                            cartItem.quantity - 1,
                          )
                        }
                      >
                        −
                      </Button>
                      <span className="min-w-6 text-center" aria-live="polite">
                        {cartItem.quantity}
                      </span>
                      <Button
                        aria-label={`Increase quantity of ${cartItem.menuItem?.name ?? 'unavailable item'}`}
                        variant="ghost"
                        className="h-9 w-9 px-0 py-0"
                        disabled={checkoutBusy || cartItem.quantity >= 99}
                        onClick={() =>
                          setQuantity(
                            cartItem.menuItemId,
                            cartItem.quantity + 1,
                          )
                        }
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
                        disabled={checkoutBusy}
                        onClick={() => removeItem(cartItem.menuItemId)}
                      >
                        Remove
                      </Button>
                    </div>
                  </li>
                ))}
              </ul>

              <div className="mt-6 rounded-2xl border border-line bg-card p-6">
                <div className="flex justify-between gap-4 font-semibold">
                  <span>Estimated subtotal</span>
                  <span>
                    {menuQuery.data ? formatPaise(estimatedSubtotal) : '—'}
                  </span>
                </div>
                <p className="mt-3 text-sm leading-relaxed text-ink-muted">
                  Displayed prices are estimates from the public menu. The
                  server will revalidate price and availability at checkout.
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
                  <p className="mt-3 text-sm leading-relaxed text-ink-muted">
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
                <>
                  <p className="mt-3 text-sm leading-relaxed text-ink-muted">
                    Sign in is required before an order can be created.
                  </p>
                  <Link
                    className={buttonClassName('primary', 'mt-4')}
                    to="/login"
                    state={{ from: { pathname: '/cart' } }}
                  >
                    Sign in to continue
                  </Link>
                </>
              )}
            </section>
          </>
        )}
      </Container>
    </AppShell>
  )
}
