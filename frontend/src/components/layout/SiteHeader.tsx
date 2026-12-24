import { useQuery } from '@tanstack/react-query'
import { Menu, ShoppingCart, UtensilsCrossed, X } from 'lucide-react'
import { Link, useLocation } from 'react-router-dom'
import { PROFILE_QUERY_STALE_TIME_MS } from '@/app/query-client'
import { useAuth } from '@/auth/AuthContext'
import { buttonClassName } from '@/components/ui/Button'
import { Container } from '@/components/ui/Container'
import { Skeleton } from '@/components/ui/Skeleton'
import { useCurrentProfile } from '@/hooks/useCurrentProfile'
import { ApiError, fetchMyRestaurantSummaries, fetchMyRestaurants } from '@/lib/api'
import { cn } from '@/lib/cn'
import { formatRupees } from '@/lib/money'
import { useCartStore } from '@/stores/cart-store'
import { useUiStore } from '@/stores/ui-store'

type NavItem = {
  to: string
  label: string
  exact?: boolean
}

const AUTH_FLOW_PATHS = new Set([
  '/login',
  '/signup',
  '/auth/callback',
  '/complete-profile',
])

const ADMIN_NAV_ITEMS: NavItem[] = [
  { to: '/admin', label: 'Admin dashboard', exact: true },
  { to: '/admin/restaurant-applications', label: 'Restaurant applications' },
  { to: '/admin/restaurants', label: 'Restaurants' },
  { to: '/admin/orders', label: 'Orders and payments' },
  { to: '/admin/payouts', label: 'Vendor payouts' },
  { to: '/admin/refunds', label: 'Refunds and settlements' },
  { to: '/admin/customers', label: 'Customers' },
  { to: '/admin/audit', label: 'Audit history' },
]

function isNavActive(currentPath: string, currentHash: string, item: NavItem): boolean {
  if (item.to.includes('#')) {
    const [targetPath, targetHash] = item.to.split('#')
    return currentPath === targetPath && currentHash === `#${targetHash}`
  }
  if (item.exact) {
    return currentPath === item.to
  }
  return currentPath === item.to || currentPath.startsWith(`${item.to}/`)
}

export function SiteHeader() {
  const { session, loading: authLoading } = useAuth()
  const location = useLocation()
  const mobileNavOpen = useUiStore((state) => state.mobileNavOpen)
  const setMobileNavOpen = useUiStore((state) => state.setMobileNavOpen)
  const cartItemCount = useCartStore((state) =>
    state.items.reduce((total, item) => total + item.quantity, 0),
  )

  const isAuthFlowRoute = AUTH_FLOW_PATHS.has(location.pathname)
  const profileQuery = useCurrentProfile({ enabled: !isAuthFlowRoute })
  const profile = profileQuery.data ?? null

  const roleLoading = Boolean(
    authLoading || (session && !isAuthFlowRoute && profileQuery.isPending),
  )
  const isSessionRejected = Boolean(
    session &&
      profileQuery.isError &&
      profileQuery.error instanceof ApiError &&
      (profileQuery.error.status === 401 ||
        (profileQuery.error.status === 403 &&
          /not provisioned|disabled|suspended/i.test(profileQuery.error.message))),
  )
  const hasProfileLoadError = Boolean(session && profileQuery.isError && !isSessionRejected)
  const isAdmin = Boolean(session && profile?.role === 'admin')
  const hasRestaurantAccess = Boolean(
    session && profile?.role === 'customer' && profile?.has_restaurant_access,
  )

  const restaurantsQuery = useQuery({
    queryKey: ['restaurants', session?.user.id ?? 'anonymous', 'mine'],
    queryFn: async ({ signal }) => (await fetchMyRestaurants({ signal })) ?? [],
    enabled: Boolean(
      session?.user.id &&
        hasRestaurantAccess &&
        !isAuthFlowRoute &&
        typeof fetchMyRestaurants === 'function',
    ),
    staleTime: PROFILE_QUERY_STALE_TIME_MS,
    retry: false,
  })

  const summariesQuery = useQuery({
    queryKey: ['restaurants', session?.user.id ?? 'anonymous', 'summary'],
    queryFn: async ({ signal }) =>
      (await fetchMyRestaurantSummaries({ signal })) ?? [],
    enabled: Boolean(
      session?.user.id &&
        hasRestaurantAccess &&
        !isAuthFlowRoute &&
        typeof fetchMyRestaurantSummaries === 'function',
    ),
    staleTime: PROFILE_QUERY_STALE_TIME_MS,
    retry: false,
  })

  const activeApprovedRestaurant =
    restaurantsQuery.data?.find((entry) => entry.status === 'approved') ?? null
  const primarySummary =
    summariesQuery.data?.find((entry) => entry.status === 'approved') ?? null

  const customerNavItems: NavItem[] = [
    { to: '/#restaurants', label: 'Discover restaurants' },
    ...(session
      ? [
          { to: '/orders', label: 'My orders' },
        ]
      : [{ to: '/#how-it-works', label: 'How it works' }]),
  ]

  const restaurantWorkspaceItems: NavItem[] = hasRestaurantAccess
    ? [
        { to: '/restaurants', label: 'Restaurant dashboard', exact: true },
        ...(activeApprovedRestaurant
          ? [
              {
                to: `/restaurants/${encodeURIComponent(activeApprovedRestaurant.id)}/orders`,
                label: 'Incoming orders',
              },
              ...(activeApprovedRestaurant.role !== 'staff'
                ? [
                    {
                      to: `/restaurants/${encodeURIComponent(activeApprovedRestaurant.id)}/earnings`,
                      label: 'Earnings & payouts',
                    },
                  ]
                : []),
              {
                to: `/restaurants/${encodeURIComponent(activeApprovedRestaurant.id)}`,
                label: 'Menu and restaurant management',
                exact: true,
              },
              {
                to: `/restaurants/${encodeURIComponent(activeApprovedRestaurant.id)}#availability`,
                label: 'Availability controls',
              },
            ]
          : []),
      ]
    : []

  const primaryDesktopNavItems: NavItem[] = roleLoading
    ? []
    : isAdmin
      ? ADMIN_NAV_ITEMS.slice(0, 4)
      : hasRestaurantAccess
        ? [
            { to: '/restaurants', label: 'Restaurant dashboard', exact: true },
            { to: '/#restaurants', label: 'Discover restaurants' },
          ]
        : customerNavItems

  const workspaceSubnavItems: NavItem[] = roleLoading
    ? []
    : isAdmin
      ? ADMIN_NAV_ITEMS
      : hasRestaurantAccess
        ? restaurantWorkspaceItems
        : []

  const mobileNavItems: NavItem[] = roleLoading
    ? []
    : isAdmin
      ? [...ADMIN_NAV_ITEMS, { to: '/app', label: 'Account', exact: true }]
      : hasRestaurantAccess
        ? [
            ...restaurantWorkspaceItems,
            { to: '/#restaurants', label: 'Discover restaurants' },
            ...(session && !isSessionRejected
              ? [
                  { to: '/app', label: 'Account', exact: true },
                  ...(hasProfileLoadError
                    ? [{ to: '/login', label: 'Sign in', exact: true }]
                    : []),
                ]
              : [{ to: '/login', label: 'Sign in', exact: true }]),
          ]
        : [
            ...customerNavItems,
            { to: '/cart', label: `Cart (${cartItemCount})` },
            ...(session && !isSessionRejected
              ? [
                  { to: '/app', label: 'Account', exact: true },
                  ...(hasProfileLoadError
                    ? [{ to: '/login', label: 'Sign in', exact: true }]
                    : []),
                ]
              : [{ to: '/login', label: 'Sign in', exact: true }]),
          ]

  return (
    <header className="sticky top-0 z-40 border-b border-line/80 bg-paper/95 backdrop-blur">
      <Container className="flex items-center justify-between gap-2 py-3 sm:gap-3 sm:py-3.5">
        <Link
          to={isAdmin ? '/admin' : '/'}
          className="flex min-w-0 shrink-0 items-center gap-1.5 text-ink sm:gap-2"
          onClick={() => setMobileNavOpen(false)}
        >
          <span className="flex h-8 w-8 shrink-0 items-center justify-center rounded-full bg-chili text-white sm:h-9 sm:w-9">
            <UtensilsCrossed size={16} className="sm:h-[18px] sm:w-[18px]" aria-hidden />
          </span>
          <span className="font-display text-lg font-semibold tracking-tight sm:text-xl">
            BiteLane
          </span>
        </Link>

        <nav
          className="hidden min-w-0 items-center gap-6 text-sm font-medium text-ink-muted md:flex"
          aria-label="Primary"
        >
          {roleLoading ? (
            <div className="flex items-center gap-3" aria-label="Loading navigation" aria-busy="true">
              <span className="sr-only">Loading navigation…</span>
              <Skeleton className="h-5 w-24 rounded-full" />
              <Skeleton className="h-5 w-20 rounded-full" />
            </div>
          ) : (
            primaryDesktopNavItems.map((item) => {
              const active = isNavActive(location.pathname, location.hash, item)
              return (
                <Link
                  key={item.to}
                  to={item.to}
                  aria-current={active ? 'page' : undefined}
                  className={cn(
                    'whitespace-nowrap transition hover:text-ink',
                    active && 'font-semibold text-ink',
                  )}
                >
                  {item.label}
                </Link>
              )
            })
          )}
        </nav>

        <div className="flex shrink-0 items-center gap-1 sm:gap-2">
          {!roleLoading &&
          hasRestaurantAccess &&
          primarySummary &&
          primarySummary.today_net_income != null &&
          primarySummary.lifetime_net_income != null ? (
            <div className="hidden items-center gap-2 text-xs lg:flex">
              <span className="rounded-full border border-sage/35 bg-sage/10 px-2.5 py-1 font-semibold text-ink">
                Today: {formatRupees(primarySummary.today_net_income)}
              </span>
              <span className="rounded-full border border-line bg-card px-2.5 py-1 font-semibold text-ink">
                Lifetime: {formatRupees(primarySummary.lifetime_net_income)}
              </span>
            </div>
          ) : null}
          {!roleLoading && !isAdmin && !hasRestaurantAccess ? (
            <Link
              to="/cart"
              className={buttonClassName(
                'ghost',
                'relative min-h-10 min-w-10 px-2 py-0 sm:min-h-11 sm:w-auto sm:pr-4 sm:pl-3',
              )}
              aria-label={`Cart, ${cartItemCount} items`}
            >
              <ShoppingCart size={18} aria-hidden />
              <span className="hidden sm:inline">Cart</span>
              <span className="absolute -top-0.5 -right-0.5 min-w-4 rounded-full bg-chili px-1 text-center text-[10px] leading-4 text-white sm:-top-1 sm:-right-1 sm:min-w-5 sm:text-[11px] sm:leading-5">
                {cartItemCount}
              </span>
            </Link>
          ) : null}

          {roleLoading ? (
            <Skeleton className="h-10 w-20 rounded-full sm:w-24" />
          ) : session && !isSessionRejected ? (
            <>
              {hasProfileLoadError ? (
                <Link
                  to="/login"
                  className={buttonClassName(
                    'secondary',
                    'hidden min-h-11 px-3 py-2 text-xs sm:inline-flex sm:px-4 sm:text-sm',
                  )}
                >
                  Sign in
                </Link>
              ) : null}
              <Link
                to="/app"
                onClick={() => {
                  if (profileQuery.isError) {
                    void profileQuery.refetch()
                  }
                }}
                className={buttonClassName(
                  'ghost',
                  'min-h-10 px-2.5 py-1.5 text-xs sm:min-h-11 sm:px-4 sm:py-2 sm:text-sm',
                )}
              >
                Account
              </Link>
            </>
          ) : (
            <Link
              to="/login"
              className={buttonClassName(
                'primary',
                'min-h-10 px-2.5 py-1.5 text-xs sm:min-h-11 sm:px-4 sm:py-2 sm:text-sm',
              )}
            >
              Sign in
            </Link>
          )}

          <button
            type="button"
            className="inline-flex h-9 w-9 items-center justify-center rounded-full text-ink sm:h-11 sm:w-11 md:hidden"
            aria-expanded={mobileNavOpen}
            aria-controls="mobile-nav"
            onClick={() => setMobileNavOpen(!mobileNavOpen)}
          >
            {mobileNavOpen ? <X size={22} /> : <Menu size={22} />}
            <span className="sr-only">Toggle navigation</span>
          </button>
        </div>
      </Container>

      {workspaceSubnavItems.length > 0 ? (
        <div className="hidden border-t border-line/70 bg-card/80 md:block">
          <Container>
            <nav
              aria-label={isAdmin ? 'Admin workspace' : 'Restaurant workspace'}
              className="flex flex-wrap items-center gap-2 py-2 text-xs font-medium"
            >
              <span className="mr-1 rounded-full bg-paper px-2.5 py-1 text-[11px] font-semibold tracking-wide text-ink-muted uppercase">
                {isAdmin ? 'Admin workspace' : 'Restaurant workspace'}
              </span>
              {workspaceSubnavItems.map((item) => {
                const active = isNavActive(location.pathname, location.hash, item)
                return (
                  <Link
                    key={item.to}
                    to={item.to}
                    aria-current={active ? 'page' : undefined}
                    className={cn(
                      'rounded-full px-3 py-1.5 transition',
                      active
                        ? 'bg-ink text-paper'
                        : 'text-ink-muted hover:bg-paper hover:text-ink',
                    )}
                  >
                    {item.label}
                  </Link>
                )
              })}
            </nav>
          </Container>
        </div>
      ) : null}

      {mobileNavOpen ? (
        <nav
          id="mobile-nav"
          className="border-t border-line bg-paper px-4 py-3 md:hidden"
          aria-label="Mobile"
        >
          {roleLoading ? (
            <div className="space-y-2 py-2" aria-label="Loading mobile navigation" aria-busy="true">
              <span className="sr-only">Loading navigation…</span>
              <Skeleton className="h-10 w-full rounded-xl" />
              <Skeleton className="h-10 w-3/4 rounded-xl" />
            </div>
          ) : (
            <div className="flex flex-col gap-1 text-base">
              {mobileNavItems.map((item) => {
                const active = isNavActive(location.pathname, location.hash, item)
                return (
                  <Link
                    key={item.to}
                    to={item.to}
                    aria-current={active ? 'page' : undefined}
                    className={cn(
                      'inline-flex min-h-11 items-center rounded-xl px-3 text-ink transition',
                      active ? 'bg-card font-semibold text-chili' : 'hover:bg-card',
                    )}
                    onClick={() => setMobileNavOpen(false)}
                  >
                    {item.label}
                  </Link>
                )
              })}
            </div>
          )}
        </nav>
      ) : null}
    </header>
  )
}
