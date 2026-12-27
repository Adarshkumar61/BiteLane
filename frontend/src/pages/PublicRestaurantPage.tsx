import { memo, useCallback, useMemo, useRef, useState } from 'react'
import { Check, Minus, Plus } from 'lucide-react'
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
import { useMenuRealtime } from '@/hooks/useMenuRealtime'
import { fetchPublicRestaurant } from '@/lib/api'
import { formatRupees } from '@/lib/money'
import { getVendorAvailabilityLabel } from '@/lib/restaurant-schedule'
import { getVendorTypeLabel } from '@/lib/vendor-types'
import {
  MAX_ITEM_QUANTITY,
  useCartStore,
} from '@/stores/cart-store'
import type { PublicMenuItem } from '@/types'

type MenuProductRowProps = {
  item: PublicMenuItem
  restaurantSlug: string
  categoryName?: string
  vendorClosed?: boolean
  onAdd: (item: PublicMenuItem) => void
  onDecrement: (itemId: string) => void
}

const MenuProductRow = memo(function MenuProductRow({
  item,
  restaurantSlug,
  categoryName,
  vendorClosed = false,
  onAdd,
  onDecrement,
}: MenuProductRowProps) {
  const isOutOfStock = item.is_available === false
  const addDisabled = isOutOfStock || vendorClosed
  const quantityInCart = useCartStore((state) => {
    if (state.restaurantSlug !== restaurantSlug) {
      return 0
    }
    return state.items.find((entry) => entry.menuItemId === item.id)?.quantity ?? 0
  })

  return (
    <li
      className={`flex flex-col gap-4 p-5 transition-colors duration-150 sm:flex-row sm:items-center sm:justify-between sm:p-6 ${
        isOutOfStock ? 'bg-paper/60 opacity-65' : ''
      }`}
    >
      <div className="flex min-w-0 flex-1 items-start gap-4">
        <ItemThumbnail
          imageUrl={item.image_url}
          categoryName={categoryName}
          itemName={item.name}
        />
        <div className="min-w-0 flex-1 text-left">
          <div className="flex flex-wrap items-center gap-2">
            <h4 className="font-semibold text-ink">{item.name}</h4>
            {isOutOfStock ? (
              <span className="rounded-full border border-red-200 bg-red-50 px-2.5 py-0.5 text-[11px] font-semibold text-red-700">
                Out of Stock
              </span>
            ) : quantityInCart > 0 ? (
              <span className="inline-flex items-center gap-1 rounded-full border border-sage/30 bg-sage/10 px-2.5 py-0.5 text-[11px] font-semibold text-sage">
                <Check size={12} aria-hidden />
                In cart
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
        <span className="shrink-0 font-semibold text-ink">
          {formatRupees(item.price)}
        </span>

        {isOutOfStock ? (
          <Button
            variant="ghost"
            className="min-w-28 px-4 py-2"
            disabled
          >
            Out of Stock
          </Button>
        ) : addDisabled ? (
          <Button
            variant="ghost"
            className="min-w-28 px-4 py-2"
            disabled
          >
            Closed
          </Button>
        ) : quantityInCart > 0 ? (
          <div
            className="inline-flex min-h-11 items-center rounded-full border border-chili/30 bg-paper p-1 shadow-2xs"
            role="group"
            aria-label={`Quantity controls for ${item.name}`}
          >
            <button
              type="button"
              aria-label={`Decrease quantity of ${item.name}`}
              onClick={() => onDecrement(item.id)}
              className="inline-flex h-9 w-9 cursor-pointer items-center justify-center rounded-full text-ink transition duration-150 hover:bg-card active:scale-[0.98] disabled:cursor-not-allowed disabled:opacity-50"
            >
              <Minus size={15} aria-hidden />
            </button>
            <span
              className="min-w-8 text-center text-sm font-semibold text-ink"
              aria-live="polite"
            >
              {quantityInCart}
            </span>
            <button
              type="button"
              aria-label={`Increase quantity of ${item.name}`}
              disabled={quantityInCart >= MAX_ITEM_QUANTITY}
              onClick={() => onAdd(item)}
              className="inline-flex h-9 w-9 cursor-pointer items-center justify-center rounded-full text-chili transition duration-150 hover:bg-card active:scale-[0.98] disabled:cursor-not-allowed disabled:opacity-50"
            >
              <Plus size={15} aria-hidden />
            </button>
          </div>
        ) : (
          <Button
            variant="primary"
            className="min-w-28 px-5 py-2"
            onClick={() => onAdd(item)}
          >
            ADD
          </Button>
        )}
      </div>
    </li>
  )
})

export function PublicRestaurantPage() {
  const { slug = '' } = useParams()
  const addItem = useCartStore((state) => state.addItem)
  const decrementItem = useCartStore((state) => state.decrementItem)
  const replaceCartWithItem = useCartStore((state) => state.replaceCartWithItem)
  const cartRestaurantSlug = useCartStore((state) => state.restaurantSlug)
  const cartItems = useCartStore((state) => state.items)
  const bypassHttpCacheRef = useRef(false)
  const [selectedCategory, setSelectedCategory] = useState<string>('all')
  const [pendingReplacement, setPendingReplacement] =
    useState<PublicMenuItem | null>(null)
  const [cartMessage, setCartMessage] = useState<string | null>(null)
  const restaurantQuery = useQuery({
    queryKey: ['public-restaurant', slug, 'full'],
    queryFn: ({ signal }) => {
      const bypassCache = bypassHttpCacheRef.current
      bypassHttpCacheRef.current = false
      return fetchPublicRestaurant(slug, {
        signal,
        includeUnavailable: true,
        ...(bypassCache ? { cache: 'no-store' as const } : {}),
      })
    },
    enabled: Boolean(slug),
    staleTime: PUBLIC_DISCOVERY_STALE_TIME_MS,
    gcTime: PUBLIC_DISCOVERY_GC_TIME_MS,
  })
  useMenuRealtime({
    restaurantSlug: slug,
    enabled: Boolean(slug && restaurantQuery.isSuccess),
    onEvent: () => {
      bypassHttpCacheRef.current = true
    },
  })

  const availabilityInfo = restaurantQuery.data
    ? getVendorAvailabilityLabel(restaurantQuery.data.restaurant)
    : null
  const isVendorClosed = availabilityInfo ? !availabilityInfo.isOpen : false

  const handleAddMenuItem = useCallback(
    (item: PublicMenuItem) => {
      if (item.is_available === false || isVendorClosed) {
        return
      }
      setCartMessage(null)
      const result = addItem(slug, item.id)
      if (result === 'different-restaurant') {
        setPendingReplacement(item)
      } else if (result === 'quantity-limit') {
        setCartMessage(`Maximum ${MAX_ITEM_QUANTITY} units allowed per item.`)
      } else if (result === 'added') {
        setCartMessage(`${item.name} added to your cart.`)
      }
    },
    [addItem, isVendorClosed, slug],
  )

  const handleDecrementMenuItem = useCallback(
    (itemId: string) => {
      setCartMessage(null)
      decrementItem(itemId)
    },
    [decrementItem],
  )

  const menuItemCount = useMemo(
    () =>
      restaurantQuery.data
        ? restaurantQuery.data.uncategorized_items.length +
          restaurantQuery.data.categories.reduce(
            (total, category) => total + category.items.length,
            0,
          )
        : 0,
    [restaurantQuery.data],
  )

  const cartItemCountForRestaurant = useMemo(
    () =>
      cartRestaurantSlug === slug
        ? cartItems.reduce((total, entry) => total + entry.quantity, 0)
        : 0,
    [cartItems, cartRestaurantSlug, slug],
  )
  const hasOtherRestaurantCart = Boolean(
    cartRestaurantSlug && cartRestaurantSlug !== slug && cartItems.length > 0,
  )
  const visibleCategories = useMemo(
    () =>
      selectedCategory === 'all'
        ? (restaurantQuery.data?.categories ?? [])
        : (restaurantQuery.data?.categories ?? []).filter(
            (category) => category.name === selectedCategory,
          ),
    [restaurantQuery.data, selectedCategory],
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
                {availabilityInfo ? (
                  <div className="mt-3 flex flex-wrap items-center gap-2 text-sm">
                    <span
                      className={`inline-block rounded-full border px-2.5 py-0.5 text-xs font-semibold ${
                        availabilityInfo.isOpen
                          ? 'border-sage/30 bg-sage/10 text-sage'
                          : 'border-red-200 bg-red-50 text-red-700'
                      }`}
                    >
                      {availabilityInfo.badgeText}
                    </span>
                    {availabilityInfo.detailText ? (
                      <span className="text-ink-muted">
                        {availabilityInfo.detailText}
                      </span>
                    ) : null}
                  </div>
                ) : null}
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
                {restaurantQuery.data.restaurant.fssai_public_label ? (
                  <p className="mt-2 inline-flex items-center rounded-full border border-line bg-paper px-3 py-1 text-xs font-medium text-ink-muted">
                    {restaurantQuery.data.restaurant.fssai_public_label}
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
                <p className="mt-5 rounded-2xl border border-line bg-card p-8 text-center text-ink-muted">
                  This restaurant has no available menu items right now. Check back shortly or explore another kitchen.
                </p>
              ) : (
                <div className="mt-6 space-y-8">
                  {isVendorClosed && availabilityInfo ? (
                <p
                  className="mt-4 rounded-xl border border-amber-300 bg-amber-50 p-4 text-sm text-amber-950"
                  role="status"
                >
                  This vendor is currently closed{availabilityInfo.detailText ? ` (${availabilityInfo.detailText})` : ''}. New items cannot be ordered right now.
                </p>
              ) : null}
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
                          {category.items.map((item) => (
                            <MenuProductRow
                              key={item.id}
                              item={item}
                              restaurantSlug={slug}
                              categoryName={category.name}
                              vendorClosed={isVendorClosed}
                              onAdd={handleAddMenuItem}
                              onDecrement={handleDecrementMenuItem}
                            />
                          ))}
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
                        {restaurantQuery.data.uncategorized_items.map((item) => (
                          <MenuProductRow
                            key={item.id}
                            item={item}
                            restaurantSlug={slug}
                            vendorClosed={isVendorClosed}
                            onAdd={handleAddMenuItem}
                            onDecrement={handleDecrementMenuItem}
                          />
                        ))}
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
