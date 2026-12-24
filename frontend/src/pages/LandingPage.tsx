import {
  Building2,
  ClipboardList,
  ShieldCheck,
  Store,
  Users,
  UtensilsCrossed,
} from 'lucide-react'
import { useEffect, useState } from 'react'
import { Link, useLocation } from 'react-router-dom'
import { useQuery } from '@tanstack/react-query'
import { useOptionalAuth } from '@/auth/AuthContext'
import { useCurrentProfile } from '@/hooks/useCurrentProfile'
import {
  PUBLIC_DISCOVERY_GC_TIME_MS,
  PUBLIC_DISCOVERY_STALE_TIME_MS,
} from '@/app/query-client'
import { AppShell } from '@/components/layout/AppShell'
import { Button, buttonClassName } from '@/components/ui/Button'
import { Container } from '@/components/ui/Container'
import { RestaurantCardGridSkeleton } from '@/components/ui/Skeleton'
import { fetchPublicRestaurants } from '@/lib/api'
import { getVendorAvailabilityLabel } from '@/lib/restaurant-schedule'
import { getVendorTypeLabel } from '@/lib/vendor-types'
import type { VendorType } from '@/types'

const DISCOVERY_TABS: readonly { value: 'all' | VendorType; label: string }[] = [
  { value: 'all', label: 'All kitchens' },
  { value: 'shop', label: 'Shops' },
  { value: 'restaurant', label: 'Restaurants' },
  { value: 'street_food', label: 'Street Food' },
]

const steps = [
  {
    title: 'Discover approved campus kitchens',
    body: 'Browse participating restaurants near campus, inspect available menus, and add dishes from one kitchen per checkout.',
  },
  {
    title: 'Pick Campus or Outside Campus pickup',
    body: 'Choose your pickup point, pay securely online with Razorpay, and receive live updates as your order moves from kitchen to counter.',
  },
  {
    title: 'Verify pickup with your 4-digit code',
    body: 'When your order is ready, show your unique four-digit code at the counter so staff can verify and complete pickup safely.',
  },
]

const roles = [
  {
    icon: Users,
    title: 'Customer',
    body: 'Browse campus restaurants, place pickup orders with Razorpay, and track live preparation and pickup codes.',
  },
  {
    icon: Store,
    title: 'Restaurant',
    body: 'Manage incoming paid orders, update preparation stages, verify pickup codes, and toggle menu item availability.',
  },
  {
    icon: ShieldCheck,
    title: 'Admin',
    body: 'Review onboarding applications, oversee restaurants, inspect orders and refunds, and audit platform activity.',
  },
]

export function LandingPage() {
  const location = useLocation()
  const auth = useOptionalAuth()
  const session = auth?.session ?? null
  const profileQuery = useCurrentProfile({ enabled: Boolean(session?.user.id) })
  const profile = profileQuery.data ?? null
  const isVendorOrAdmin = Boolean(
    session &&
      (profile?.role === 'admin' || profile?.has_restaurant_access),
  )
  const [searchTerm, setSearchTerm] = useState('')
  const [selectedVendorType, setSelectedVendorType] = useState<'all' | VendorType>('all')
  const restaurantsQuery = useQuery({
    queryKey: ['public-restaurants'],
    queryFn: ({ signal }) => fetchPublicRestaurants({ signal }),
    staleTime: PUBLIC_DISCOVERY_STALE_TIME_MS,
    gcTime: PUBLIC_DISCOVERY_GC_TIME_MS,
  })

  useEffect(() => {
    if (location.hash && restaurantsQuery.isFetched) {
      document.getElementById(location.hash.slice(1))?.scrollIntoView()
    }
  }, [location.hash, restaurantsQuery.isFetched])

  const normalizedSearch = searchTerm.trim().toLowerCase()
  const visibleRestaurants = (restaurantsQuery.data ?? []).filter((restaurant) => {
    const resolvedType: VendorType = restaurant.vendor_type ?? 'restaurant'
    if (selectedVendorType !== 'all' && resolvedType !== selectedVendorType) {
      return false
    }
    if (!normalizedSearch) {
      return true
    }
    return [restaurant.name, restaurant.description ?? '', restaurant.address ?? '']
      .join(' ')
      .toLowerCase()
      .includes(normalizedSearch)
  })

  return (
    <AppShell>
      <section className="relative overflow-hidden border-b border-line">
        <div className="pointer-events-none absolute inset-0 bg-[radial-gradient(circle_at_top_right,#c2410c22,transparent_42%),radial-gradient(circle_at_bottom_left,#3f5c4b18,transparent_36%)]" />
        <Container className="relative grid gap-12 py-16 lg:grid-cols-[1.15fr_0.85fr] lg:items-center lg:py-24">
          <div>
            <p className="mb-4 inline-flex items-center gap-2 rounded-full border border-line bg-card px-3 py-1 text-xs font-semibold tracking-[0.18em] text-chili uppercase">
              <UtensilsCrossed size={14} aria-hidden />
              Campus food marketplace
            </p>
            <h1 className="font-display text-4xl leading-[1.1] font-semibold tracking-tight text-ink sm:text-6xl">
              Discover food from campus restaurants.
            </h1>
            <p className="mt-6 max-w-xl text-lg leading-relaxed text-ink-muted">
              Browse approved campus kitchens, explore live menus without signing in,
              and place online pickup orders directly from your phone or laptop.
            </p>
            <div className="mt-8 flex flex-wrap gap-3">
              <a href="#restaurants" className={buttonClassName('primary')}>
                Browse restaurants
              </a>
              {isVendorOrAdmin ? (
                <Link
                  to={profile?.role === 'admin' ? '/admin' : '/restaurants'}
                  className={buttonClassName('ghost')}
                >
                  {profile?.role === 'admin' ? 'Admin dashboard' : 'Open Vendor Dashboard'}
                </Link>
              ) : (
                <>
                  <Link to="/orders" className={buttonClassName('ghost')}>
                    My orders
                  </Link>
                  <Link to="/partner/apply" className={buttonClassName('ghost')}>
                    Register your Shop / Restaurant
                  </Link>
                </>
              )}
            </div>
          </div>

          <div className="rounded-3xl border border-line bg-card p-6 shadow-[0_24px_80px_-40px_rgba(28,25,23,0.55)]">
            <p className="text-xs font-semibold tracking-[0.2em] text-ink-muted uppercase">
              Pickup-only campus ordering
            </p>
            <ClipboardList className="mt-5 text-chili" size={30} aria-hidden />
            <p className="mt-4 font-display text-2xl font-semibold">
              Fresh menus, transparent totals, 4-digit pickup
            </p>
            <p className="mt-5 text-sm text-ink-muted">
              Select dishes from one kitchen, set your Campus or Outside Campus pickup
              spot, and pay online via Razorpay with instant status tracking.
            </p>
          </div>
        </Container>
      </section>

      <section id="restaurants" className="scroll-mt-24 border-b border-line py-16 lg:py-20">
        <Container>
          <div className="flex flex-wrap items-end justify-between gap-4">
            <div>
              <p className="text-xs font-semibold tracking-[0.18em] text-chili uppercase">
                Campus food
              </p>
              <h2 className="mt-3 font-display text-3xl font-semibold tracking-tight">
                Restaurants to explore
              </h2>
            </div>
            <p className="max-w-md text-sm text-ink-muted">
              Browse participating restaurants and see their currently available menu.
            </p>
          </div>

          {restaurantsQuery.data && restaurantsQuery.data.length > 0 ? (
            <div className="mt-6 space-y-4">
              <div
                className="flex flex-wrap gap-2"
                role="tablist"
                aria-label="Filter by vendor type"
              >
                {DISCOVERY_TABS.map((tab) => {
                  const active = selectedVendorType === tab.value
                  const count =
                    tab.value === 'all'
                      ? restaurantsQuery.data.length
                      : restaurantsQuery.data.filter(
                          (entry) => (entry.vendor_type ?? 'restaurant') === tab.value,
                        ).length
                  return (
                    <button
                      key={tab.value}
                      type="button"
                      role="tab"
                      aria-selected={active}
                      onClick={() => setSelectedVendorType(tab.value)}
                      className={`min-h-11 cursor-pointer rounded-full border px-4 py-1.5 text-sm font-medium transition duration-150 active:scale-[0.98] motion-reduce:active:scale-100 ${
                        active
                          ? 'border-chili bg-chili text-white'
                          : 'border-line bg-card text-ink hover:border-ink/40'
                      }`}
                    >
                      {tab.label} ({count})
                    </button>
                  )
                })}
              </div>
              <div className="flex flex-wrap items-center justify-between gap-3">
                <label className="relative block w-full max-w-md text-sm">
                  <span className="sr-only">Search restaurants</span>
                  <input
                    type="search"
                    value={searchTerm}
                    onChange={(event) => setSearchTerm(event.target.value)}
                    placeholder="Search kitchens by name or campus location…"
                    className="min-h-11 w-full rounded-full border border-line bg-card px-4 py-2 text-sm text-ink placeholder:text-ink-muted"
                  />
                </label>
                <p className="text-xs font-medium text-ink-muted">
                  Showing {visibleRestaurants.length} of {restaurantsQuery.data.length} approved kitchens
                </p>
              </div>
            </div>
          ) : null}

          {restaurantsQuery.isPending ? (
            <RestaurantCardGridSkeleton label="Loading restaurants…" />
          ) : restaurantsQuery.isError ? (
            <div className="mt-8 rounded-2xl border border-line bg-card p-6">
              <p className="text-sm text-red-700" role="alert">
                {restaurantsQuery.error.message || 'Restaurants could not be loaded.'}
              </p>
              <Button
                className="mt-4"
                disabled={restaurantsQuery.isFetching}
                onClick={() => void restaurantsQuery.refetch()}
              >
                {restaurantsQuery.isFetching ? 'Retrying…' : 'Retry'}
              </Button>
            </div>
          ) : restaurantsQuery.data.length === 0 ? (
            <p className="mt-8 rounded-2xl border border-line bg-card p-8 text-center text-ink-muted">
              No approved restaurants are available yet. Please check back soon.
            </p>
          ) : visibleRestaurants.length === 0 ? (
            <div className="mt-8 rounded-2xl border border-line bg-card p-8 text-center">
              <p className="text-ink-muted">
                {normalizedSearch
                  ? `No kitchens match "${searchTerm}".`
                  : 'No approved vendors in this category yet.'}
              </p>
              <Button
                variant="ghost"
                className="mt-4"
                onClick={() => {
                  setSearchTerm('')
                  setSelectedVendorType('all')
                }}
              >
                {normalizedSearch ? 'Clear search' : 'Show all kitchens'}
              </Button>
            </div>
          ) : (
            <ul className="mt-8 grid gap-5 sm:grid-cols-2 lg:grid-cols-3">
              {visibleRestaurants.map((restaurant) => {
                const availability = getVendorAvailabilityLabel(restaurant)
                return (
                <li
                  className="flex flex-col rounded-2xl border border-line bg-card p-6 transition duration-150 hover:border-ink/25 hover:shadow-xs"
                  key={restaurant.slug}
                >
                  <div className="flex items-start gap-4">
                    {restaurant.logo_url ? (
                      <img
                        src={restaurant.logo_url}
                        alt=""
                        width={56}
                        height={56}
                        loading="lazy"
                        decoding="async"
                        className="h-14 w-14 shrink-0 rounded-2xl border border-line bg-paper object-cover"
                      />
                    ) : (
                      <span
                        aria-hidden="true"
                        className="flex h-14 w-14 shrink-0 items-center justify-center rounded-2xl border border-line bg-paper text-chili"
                      >
                        <UtensilsCrossed size={20} />
                      </span>
                    )}
                    <div className="min-w-0 flex-1">
                      <div className="flex flex-wrap items-center gap-1.5">
                        <span className="inline-block rounded-full border border-line bg-paper px-2.5 py-0.5 text-[11px] font-semibold text-ink">
                          {getVendorTypeLabel(restaurant.vendor_type)}
                        </span>
                        <span
                          className={`inline-block rounded-full border px-2.5 py-0.5 text-[11px] font-semibold ${
                            availability.isOpen
                              ? 'border-sage/30 bg-sage/10 text-sage'
                              : 'border-red-200 bg-red-50 text-red-700'
                          }`}
                        >
                          {availability.badgeText}
                        </span>
                      </div>
                      <h3 className="mt-1.5 font-display text-xl font-semibold">{restaurant.name}</h3>
                      {availability.detailText ? (
                        <p className="mt-1 text-xs text-ink-muted">{availability.detailText}</p>
                      ) : null}
                    </div>
                  </div>
                  {restaurant.description ? (
                    <p className="mt-3 flex-1 text-sm leading-relaxed text-ink-muted">
                      {restaurant.description}
                    </p>
                  ) : <div className="flex-1" />}
                  {restaurant.address ? (
                    <p className="mt-4 text-sm text-ink-muted">{restaurant.address}</p>
                  ) : null}
                  <Link
                    className={buttonClassName('primary', 'mt-5 self-start')}
                    to={`/r/${encodeURIComponent(restaurant.slug)}`}
                  >
                    View menu &amp; order
                  </Link>
                </li>
                )
              })}
            </ul>
          )}
        </Container>
      </section>

      <section id="how-it-works" className="scroll-mt-24 border-b border-line py-16 lg:py-20">
        <Container>
          <h2 className="font-display text-3xl font-semibold tracking-tight">How BiteLane works</h2>
          <p className="mt-3 max-w-2xl text-ink-muted">
            One application backed by Supabase Auth, PostgreSQL, and FastAPI authorization.
          </p>
          <ol className="mt-10 grid gap-6 md:grid-cols-3">
            {steps.map((step, index) => (
              <li key={step.title} className="rounded-3xl border border-line bg-card p-6">
                <span className="font-display text-3xl text-chili">{String(index + 1).padStart(2, '0')}</span>
                <h3 className="mt-4 text-lg font-semibold">{step.title}</h3>
                <p className="mt-2 text-sm leading-relaxed text-ink-muted">{step.body}</p>
              </li>
            ))}
          </ol>
        </Container>
      </section>

      <section id="roles" className="scroll-mt-24 border-b border-line py-16 lg:py-20">
        <Container>
          <h2 className="font-display text-3xl font-semibold tracking-tight">Three interfaces, one product</h2>
          <p className="mt-3 max-w-2xl text-ink-muted">
            Every signed-in account sees the exact controls authorized for its role.
          </p>
          <div className="mt-10 grid gap-6 md:grid-cols-3">
            {roles.map((role) => (
              <article key={role.title} className="rounded-3xl border border-line bg-card p-6">
                <role.icon className="text-sage" size={28} aria-hidden />
                <h3 className="mt-4 font-display text-2xl">{role.title}</h3>
                <p className="mt-2 text-sm leading-relaxed text-ink-muted">{role.body}</p>
              </article>
            ))}
          </div>
        </Container>
      </section>

      <section id="for-restaurants" className="scroll-mt-24 py-16 lg:py-20">
        <Container className="grid gap-10 lg:grid-cols-[0.9fr_1.1fr] lg:items-center">
          <div>
            <p className="text-xs font-semibold tracking-[0.18em] text-chili uppercase">For kitchens</p>
            <h2 className="mt-3 font-display text-3xl font-semibold tracking-tight">
              Restaurants stay operators, not plugins.
            </h2>
            <p className="mt-4 text-ink-muted">
              Approved restaurant owners, managers, and staff manage menus, item availability,
              live incoming orders, and counter pickup verification from one workspace.
            </p>
            {!isVendorOrAdmin ? (
              <div className="mt-6">
                <Link to="/partner/apply" className={buttonClassName('primary')}>
                  Register your Shop / Restaurant
                </Link>
              </div>
            ) : (
              <div className="mt-6">
                <Link
                  to={profile?.role === 'admin' ? '/admin' : '/restaurants'}
                  className={buttonClassName('primary')}
                >
                  {profile?.role === 'admin' ? 'Admin dashboard' : 'Open Vendor Dashboard'}
                </Link>
              </div>
            )}
          </div>
          <div className="grid gap-4 sm:grid-cols-2">
            <div className="rounded-3xl bg-sage p-6 text-paper">
              <Building2 size={24} aria-hidden />
              <h3 className="mt-4 font-display text-xl">Campus-first</h3>
              <p className="mt-2 text-sm text-paper/80">
                Built for campus restaurants and the people eating between classes.
              </p>
            </div>
            <div className="rounded-3xl bg-chili p-6 text-white">
              <ShieldCheck size={24} aria-hidden />
              <h3 className="mt-4 font-display text-xl">Authoritative ledger</h3>
              <p className="mt-2 text-sm text-white/85">
                Verified Razorpay payments, recorded commission entries, and durable refunds without fake states.
              </p>
            </div>
          </div>
        </Container>
      </section>
    </AppShell>
  )
}
