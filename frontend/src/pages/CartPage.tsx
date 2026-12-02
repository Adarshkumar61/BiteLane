import { useMemo } from 'react'
import { Link } from 'react-router-dom'
import { useQuery } from '@tanstack/react-query'
import { useAuth } from '@/auth/AuthContext'
import { AppShell } from '@/components/layout/AppShell'
import { Button, buttonClassName } from '@/components/ui/Button'
import { Container } from '@/components/ui/Container'
import { fetchPublicRestaurant } from '@/lib/api'
import { amountToPaise, formatPaise, formatRupees } from '@/lib/money'
import { useCartStore } from '@/stores/cart-store'

export function CartPage() {
  const { session, loading: authLoading } = useAuth()
  const restaurantSlug = useCartStore((state) => state.restaurantSlug)
  const items = useCartStore((state) => state.items)
  const setQuantity = useCartStore((state) => state.setQuantity)
  const removeItem = useCartStore((state) => state.removeItem)
  const clearCart = useCartStore((state) => state.clearCart)
  const menuQuery = useQuery({
    queryKey: ['public-restaurant', restaurantSlug],
    queryFn: () => fetchPublicRestaurant(restaurantSlug ?? ''),
    enabled: Boolean(restaurantSlug && items.length > 0),
    retry: false,
    refetchOnWindowFocus: false,
    staleTime: 0,
  })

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
            <Button variant="ghost" onClick={clearCart}>
              Clear cart
            </Button>
          ) : null}
        </div>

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
                        disabled={cartItem.quantity <= 1}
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
                        disabled={cartItem.quantity >= 99}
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
                    Payment integration is not available yet. No order will be
                    submitted or confirmed from this page.
                  </p>
                  <Button className="mt-4" disabled>
                    Checkout unavailable
                  </Button>
                </>
              ) : (
                <>
                  <p className="mt-3 text-sm leading-relaxed text-ink-muted">
                    Sign in is required before an order can be created. Payment
                    integration is not available yet, so nothing will be
                    submitted or confirmed.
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
