import { useParams } from 'react-router-dom'
import { useQuery } from '@tanstack/react-query'
import { AppShell } from '@/components/layout/AppShell'
import { buttonClassName } from '@/components/ui/Button'
import { Container } from '@/components/ui/Container'
import { fetchPublicRestaurant } from '@/lib/api'

function formatRupees(price: string): string {
  const [wholePart, fractionPart = ''] = price.split('.')
  const rupees = new Intl.NumberFormat('en-IN', {
    maximumFractionDigits: 0,
  }).format(BigInt(wholePart || '0'))
  const paise = fractionPart.padEnd(2, '0').slice(0, 2)
  return `₹${rupees}.${paise}`
}

export function PublicRestaurantPage() {
  const { slug = '' } = useParams()
  const restaurantQuery = useQuery({
    queryKey: ['public-restaurant', slug],
    queryFn: () => fetchPublicRestaurant(slug),
    enabled: Boolean(slug),
    retry: false,
    refetchOnWindowFocus: false,
    staleTime: 60_000,
  })

  const menuItemCount = restaurantQuery.data
    ? restaurantQuery.data.uncategorized_items.length +
      restaurantQuery.data.categories.reduce(
        (total, category) => total + category.items.length,
        0,
      )
    : 0

  return (
    <AppShell>
      <Container className="max-w-4xl py-12 sm:py-16">
        <a className={buttonClassName('ghost', 'mb-8')} href="/#restaurants">
          All restaurants
        </a>
        {restaurantQuery.isPending ? (
          <p className="mt-6 text-ink-muted" role="status">Loading restaurant menu…</p>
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
            <header className="border-b border-line pb-8">
              <p className="text-xs font-semibold tracking-[0.18em] text-chili uppercase">
                Campus restaurant
              </p>
              <h1 className="mt-3 font-display text-4xl font-semibold tracking-tight">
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
                  This restaurant has no available menu items right now.
                </p>
              ) : (
                <div className="mt-6 space-y-8">
                  {restaurantQuery.data.categories.map((category, index) => (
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
                            <li
                              className="flex items-start justify-between gap-4 p-5 sm:p-6"
                              key={item.id}
                            >
                              <div>
                                <h4 className="font-semibold">{item.name}</h4>
                                {item.description ? (
                                  <p className="mt-1 text-sm leading-relaxed text-ink-muted">
                                    {item.description}
                                  </p>
                                ) : null}
                              </div>
                              <span className="shrink-0 font-semibold">
                                {formatRupees(item.price)}
                              </span>
                            </li>
                          ))}
                        </ul>
                      )}
                    </section>
                  ))}

                  {restaurantQuery.data.uncategorized_items.length > 0 ? (
                    <section>
                      <h3 className="font-display text-2xl font-semibold">
                        Other available items
                      </h3>
                      <ul className="mt-4 divide-y divide-line rounded-2xl border border-line bg-card">
                        {restaurantQuery.data.uncategorized_items.map((item) => (
                          <li
                            className="flex items-start justify-between gap-4 p-5 sm:p-6"
                            key={item.id}
                          >
                            <div>
                              <h4 className="font-semibold">{item.name}</h4>
                              {item.description ? (
                                <p className="mt-1 text-sm leading-relaxed text-ink-muted">
                                  {item.description}
                                </p>
                              ) : null}
                            </div>
                            <span className="shrink-0 font-semibold">
                              {formatRupees(item.price)}
                            </span>
                          </li>
                        ))}
                      </ul>
                    </section>
                  ) : null}
                </div>
              )}
            </section>
          </>
        ) : null}
      </Container>
    </AppShell>
  )
}
