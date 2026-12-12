import { useState } from 'react'
import { Link, useParams } from 'react-router-dom'
import { useQuery } from '@tanstack/react-query'
import {
  PUBLIC_DISCOVERY_GC_TIME_MS,
  PUBLIC_DISCOVERY_STALE_TIME_MS,
} from '@/app/query-client'
import { AppShell } from '@/components/layout/AppShell'
import { ItemThumbnail } from '@/components/menu/ItemThumbnail'
import { Button, buttonClassName } from '@/components/ui/Button'
import { Container } from '@/components/ui/Container'
import { PublicMenuSkeleton } from '@/components/ui/Skeleton'
import { fetchPublicRestaurant } from '@/lib/api'
import { formatRupees } from '@/lib/money'
import { getVendorTypeLabel } from '@/lib/vendor-types'
import { useCartStore } from '@/stores/cart-store'
import type { PublicMenuItem } from '@/types'

export function PublicRestaurantPage() {
  const { slug = '' } = useParams()
  const addItem = useCartStore((state) => state.addItem)
  const replaceCartWithItem = useCartStore((state) => state.replaceCartWithItem)
  const cartRestaurantSlug = useCartStore((state) => state.restaurantSlug)
  const cartItems = useCartStore((state) => state.items)
  const [selectedCategory, setSelectedCategory] = useState<string>('all')
  const [pendingReplacement, setPendingReplacement] =
    useState<PublicMenuItem | null>(null)
  const [cartMessage, setCartMessage] = useState<string | null>(null)
  const restaurantQuery = useQuery({
    queryKey: ['public-restaurant', slug, 'full'],
    queryFn: ({ signal }) =>
      fetchPublicRestaurant(slug, { signal, includeUnavailable: true }),
    enabled: Boolean(slug),
    staleTime: PUBLIC_DISCOVERY_STALE_TIME_MS,
    gcTime: PUBLIC_DISCOVERY_GC_TIME_MS,
  })

  function addMenuItem(item: PublicMenuItem) {
    setCartMessage(null)
    const result = addItem(slug, item.id)
    if (result === 'checkout-locked') {
      setCartMessage('Finish your current checkout in your cart before modifying items.')
    } else if (result === 'different-restaurant') {
      setPendingReplacement(item)
    } else if (result === 'quantity-limit') {
      setCartMessage('The maximum quantity for an item is 99.')
    } else {
      setCartMessage(`${item.name} added to your cart.`)
    }
  }

  function renderMenuItem(item: PublicMenuItem, categoryName?: string) {
    const isOutOfStock = item.is_available === false
    return (
      <li
        className={`flex flex-col gap-4 p-5 sm:flex-row sm:items-center sm:justify-between sm:p-6 ${
          isOutOfStock ? 'bg-paper/60 opacity-65' : ''
        }`}
        key={item.id}
      >
        <div className="flex min-w-0 flex-1 items-start gap-4">
          <ItemThumbnail
            imageUrl={item.image_url}
            categoryName={categoryName}
            itemName={item.name}
          />
          <div className="min-w-0 flex-1">
            <div className="flex flex-wrap items-center gap-2">
              <h4 className="font-semibold">{item.name}</h4>
              {isOutOfStock ? (
                <span className="rounded-full border border-red-200 bg-red-50 px-2.5 py-0.5 text-[11px] font-semibold text-red-700">
                  Out of Stock
                </span>
              ) : null}
            </div>
            {item.description ? (
              <p className="mt-1 text-sm leading-relaxed text-ink-muted">
                {item.description}
              </p>
            ) : null}
          </div>
        </div>
        <div className="flex items-center justify-between gap-4 sm:justify-end">
          <span className="shrink-0 font-semibold">
            {formatRupees(item.price)}
          </span>
          <Button
            variant={isOutOfStock ? 'ghost' : 'secondary'}
            className="px-4 py-2"
            disabled={isOutOfStock}
            onClick={() => addMenuItem(item)}
          >
            {isOutOfStock ? 'Out of Stock' : 'Add to cart'}
          </Button>
        </div>
      </li>
    )
  }

  const menuItemCount = restaurantQuery.data
    ? restaurantQuery.data.uncategorized_items.length +
      restaurantQuery.data.categories.reduce(
        (total, category) => total + category.items.length,
        0,
      )
    : 0

  const cartItemCountForRestaurant =
    cartRestaurantSlug === slug
      ? cartItems.reduce((total, entry) => total + entry.quantity, 0)
      : 0
  const hasOtherRestaurantCart = Boolean(
    cartRestaurantSlug && cartRestaurantSlug !== slug && cartItems.length > 0,
  )
  const visibleCategories =
    selectedCategory === 'all'
      ? (restaurantQuery.data?.categories ?? [])
      : (restaurantQuery.data?.categories ?? []).filter(
          (category) => category.name === selectedCategory,
        )

  return (
    <AppShell>
      <Container className="max-w-4xl py-12 sm:py-16">
        <div className="mb-8 flex flex-wrap items-center justify-between gap-3">
          <Link className={buttonClassName('ghost')} to="/#restaurants">
            All restaurants
          </Link>
          {cartItemCountForRestaurant > 0 ? (
            <Link className={buttonClassName('primary')} to="/cart">
              View cart ({cartItemCountForRestaurant})
            </Link>
          ) : null}
        </div>
        {hasOtherRestaurantCart ? (
          <div
            className="mb-6 rounded-2xl border border-line bg-card px-5 py-3.5 text-sm text-ink-muted"
            role="note"
          >
            Your cart currently holds items from <strong className="text-ink">{cartRestaurantSlug}</strong>.
            Adding an item here will prompt you before replacing that cart (one kitchen per order).
          </div>
        ) : null}
        {restaurantQuery.isPending ? (
          <PublicMenuSkeleton label="Loading restaurant menu…" />
        ) : restaurantQuery.isError ? (
          <section className="mt-6 rounded-2xl border border-line bg-card p-6">
            <p className="text-sm text-red-700" role="alert">
              {restaurantQuery.error.message || 'This restaurant menu could not be loaded.'}
            </p>
            <button
              className={buttonClassName('primary', 'mt-4')}
              type="button"
              disabled={restaurantQuery.isFetching}
              onClick={() => void restaurantQuery.refetch()}
            >
              {restaurantQuery.isFetching ? 'Retrying…' : 'Retry'}
            </button>
          </section>
        ) : restaurantQuery.data ? (
          <>
            <header className="flex flex-col gap-4 border-b border-line pb-8 sm:flex-row sm:items-start">
              {restaurantQuery.data.restaurant.logo_url ? (
                <img
                  src={restaurantQuery.data.restaurant.logo_url}
                  alt=""
                  width={64}
                  height={64}
                  decoding="async"
                  className="h-16 w-16 shrink-0 rounded-2xl border border-line bg-paper object-cover"
                />
              ) : null}
              <div className="min-w-0 flex-1">
                <p className="text-xs font-semibold tracking-[0.18em] text-chili uppercase">
                  {getVendorTypeLabel(restaurantQuery.data.restaurant.vendor_type)}
                </p>
                <h1 className="mt-3 font-display text-3xl font-semibold tracking-tight sm:text-4xl">
                  {restaurantQuery.data.restaurant.name}
                </h1>
                {restaurantQuery.data.restaurant.description ? (
                  <p className="mt-4 max-w-2xl leading-relaxed text-ink-muted">
                    {restaurantQuery.data.restaurant.description}
                  </p>
                ) : null}
                {restaurantQuery.data.restaurant.address ? (
                  <p className="mt-3 text-sm text-ink-muted">
                    {restaurantQuery.data.restaurant.address}
                  </p>
                ) : null}
              </div>
            </header>

            <section className="mt-8" aria-labelledby="menu-heading">
              <h2
                className="font-display text-3xl font-semibold"
                id="menu-heading"
              >
                Menu
              </h2>
              {menuItemCount === 0 ? (
                <p className="mt-5 rounded-2xl border border-line bg-card p-6 text-ink-muted">
                  This restaurant has no available menu items right now. Check back shortly or explore another kitchen.
                </p>
              ) : (
                <div className="mt-6 space-y-8">
                  {restaurantQuery.data.categories.length > 1 ? (
                    <div
                      className="flex flex-wrap gap-2"
                      role="group"
                      aria-label="Filter menu by category"
                    >
                      <Button
                        variant={selectedCategory === 'all' ? 'primary' : 'ghost'}
                        className="px-4 py-2 text-xs sm:text-sm"
                        onClick={() => setSelectedCategory('all')}
                      >
                        All categories ({menuItemCount})
                      </Button>
                      {restaurantQuery.data.categories.map((category) => (
                        <Button
                          key={category.name}
                          variant={selectedCategory === category.name ? 'primary' : 'ghost'}
                          className="px-4 py-2 text-xs sm:text-sm"
                          onClick={() => setSelectedCategory(category.name)}
                        >
                          {category.name} ({category.items.length})
                        </Button>
                      ))}
                    </div>
                  ) : null}

                  {visibleCategories.map((category, index) => (
                    <section
                      key={`${category.display_order}-${category.name}-${index}`}
                    >
                      <h3 className="font-display text-2xl font-semibold">
                        {category.name}
                      </h3>
                      {category.items.length === 0 ? (
                        <p className="mt-3 text-sm text-ink-muted">
                          No available items in this category.
                        </p>
                      ) : (
                        <ul className="mt-4 divide-y divide-line rounded-2xl border border-line bg-card">
                          {category.items.map((item) => renderMenuItem(item, category.name))}
                        </ul>
                      )}
                    </section>
                  ))}

                  {selectedCategory === 'all' &&
                  restaurantQuery.data.uncategorized_items.length > 0 ? (
                    <section>
                      <h3 className="font-display text-2xl font-semibold">
                        Other available items
                      </h3>
                      <ul className="mt-4 divide-y divide-line rounded-2xl border border-line bg-card">
                        {restaurantQuery.data.uncategorized_items.map((item) => renderMenuItem(item))}
                      </ul>
                    </section>
                  ) : null}
                </div>
              )}
            </section>

            {cartMessage ? (
              <p className="mt-5 text-sm text-ink-muted" role="status">
                {cartMessage}{' '}
                <Link className="font-semibold underline" to="/cart">
                  View cart
                </Link>
              </p>
            ) : null}

            {pendingReplacement ? (
              <section
                className="mt-6 rounded-2xl border border-amber-300 bg-amber-50 p-5"
                role="alertdialog"
                aria-labelledby="replace-cart-heading"
                aria-describedby="replace-cart-description"
              >
                <h2
                  id="replace-cart-heading"
                  className="font-display text-xl font-semibold"
                >
                  Replace your cart?
                </h2>
                <p
                  id="replace-cart-description"
                  className="mt-2 text-sm leading-relaxed text-amber-950"
                >
                  Your cart contains items from another restaurant. Replacing it
                  will remove those items and add {pendingReplacement.name}.
                </p>
                <div className="mt-4 flex flex-wrap gap-3">
                  <Button
                    variant="ghost"
                    onClick={() => setPendingReplacement(null)}
                  >
                    Keep current cart
                  </Button>
                  <Button
                    onClick={() => {
                      replaceCartWithItem(slug, pendingReplacement.id)
                      setCartMessage(
                        `${pendingReplacement.name} added to your cart.`,
                      )
                      setPendingReplacement(null)
                    }}
                  >
                    Replace cart
                  </Button>
                </div>
              </section>
            ) : null}
          </>
        ) : null}
      </Container>
    </AppShell>
  )
}
