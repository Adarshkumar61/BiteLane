import { ShoppingBag, ArrowRight } from 'lucide-react'
import { useMemo } from 'react'
import { Link, useLocation } from 'react-router-dom'
import { useQuery } from '@tanstack/react-query'
import {
  PUBLIC_DISCOVERY_GC_TIME_MS,
  PUBLIC_DISCOVERY_STALE_TIME_MS,
} from '@/app/query-client'
import { buttonClassName } from '@/components/ui/Button'
import { Container } from '@/components/ui/Container'
import { fetchPublicRestaurant } from '@/lib/api'
import { shouldShowStickyCartBar } from '@/lib/cart-ui'
import { amountToPaise, formatPaise } from '@/lib/money'
import { useCartStore } from '@/stores/cart-store'

function computeStickyCartEstimate(
  menuData: Awaited<ReturnType<typeof fetchPublicRestaurant>> | undefined,
  items: ReadonlyArray<{ menuItemId: string; quantity: number }>,
): { estimatedTotalPaise: bigint | null; hasUnresolvedPrices: boolean } {
  if (!menuData || items.length === 0) {
    return { estimatedTotalPaise: null, hasUnresolvedPrices: false }
  }
  const priceById = new Map<string, string>()
  for (const category of menuData.categories) {
    for (const item of category.items) {
      if (item.is_available !== false) {
        priceById.set(item.id, item.price)
      }
    }
  }
  for (const item of menuData.uncategorized_items) {
    if (item.is_available !== false) {
      priceById.set(item.id, item.price)
    }
  }
  let total = 0n
  for (const cartItem of items) {
    const unitPrice = priceById.get(cartItem.menuItemId)
    if (unitPrice === undefined) {
      return { estimatedTotalPaise: null, hasUnresolvedPrices: true }
    }
    total += amountToPaise(unitPrice) * BigInt(cartItem.quantity)
  }
  return { estimatedTotalPaise: total, hasUnresolvedPrices: false }
}

export function StickyCartBar() {
  const location = useLocation()
  const restaurantSlug = useCartStore((state) => state.restaurantSlug)
  const items = useCartStore((state) => state.items)

  const totalCount = useMemo(
    () => items.reduce((total, entry) => total + entry.quantity, 0),
    [items],
  )
  const visible = shouldShowStickyCartBar(location.pathname, totalCount)

  // Shares the public menu cache key with PublicRestaurantPage; never stores or trusts persisted client prices.
  const menuQuery = useQuery({
    queryKey: ['public-restaurant', restaurantSlug ?? '', 'full'],
    queryFn: ({ signal }) =>
      fetchPublicRestaurant(restaurantSlug ?? '', {
        signal,
        includeUnavailable: true,
      }),
    enabled: Boolean(visible && restaurantSlug),
    staleTime: PUBLIC_DISCOVERY_STALE_TIME_MS,
    gcTime: PUBLIC_DISCOVERY_GC_TIME_MS,
  })

  const menuData = menuQuery.data
  const { estimatedTotalPaise, hasUnresolvedPrices } = useMemo(
    () => computeStickyCartEstimate(menuData, items),
    [items, menuData],
  )

  if (!visible) {
    return null
  }

  return (
    <div
      className="pointer-events-none fixed inset-x-0 bottom-0 z-40 pb-[max(0.75rem,env(safe-area-inset-bottom))]"
      role="region"
      aria-label="Cart summary"
    >
      <Container className="max-w-4xl">
        <div className="pointer-events-auto flex flex-wrap items-center justify-between gap-3 rounded-2xl border border-ink/15 bg-ink px-4 py-3 text-paper shadow-lg">
          <div className="flex min-w-0 items-center gap-3">
            <span
              aria-hidden="true"
              className="flex h-10 w-10 shrink-0 items-center justify-center rounded-xl bg-chili text-white"
            >
              <ShoppingBag size={18} />
            </span>
            <div className="min-w-0">
              <p className="text-sm font-semibold leading-tight text-paper">
                {totalCount} {totalCount === 1 ? 'item' : 'items'}
                {estimatedTotalPaise !== null ? (
                  <>
                    {' · '}
                    <span>{formatPaise(estimatedTotalPaise)}</span>
                  </>
                ) : hasUnresolvedPrices ? (
                  <>
                    {' · '}
                    <span>Price unverified</span>
                  </>
                ) : null}
              </p>
              <p className="mt-0.5 truncate text-xs text-paper/75">
                {menuQuery.data?.restaurant.name ?? restaurantSlug ?? 'Selected kitchen'}
                {hasUnresolvedPrices
                  ? ' · Some items unavailable or unpriced — review in cart'
                  : estimatedTotalPaise === null
                    ? ' · Price verified at checkout'
                    : ' · Est. payable'}
              </p>
            </div>
          </div>

          <Link
            to="/cart"
            className={buttonClassName(
              'primary',
              'min-h-11 shrink-0 px-4 py-2 text-sm',
            )}
          >
            <span>View Cart</span>
            <ArrowRight size={16} aria-hidden />
          </Link>
        </div>
      </Container>
    </div>
  )
}
