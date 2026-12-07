import { Menu, ShoppingCart, UtensilsCrossed, X } from 'lucide-react'
import { Link } from 'react-router-dom'
import { useAuth } from '@/auth/AuthContext'
import { Container } from '@/components/ui/Container'
import { buttonClassName } from '@/components/ui/Button'
import { useUiStore } from '@/stores/ui-store'
import { useCartStore } from '@/stores/cart-store'

const links = [
  { href: '#how-it-works', label: 'How it works' },
  { href: '#roles', label: 'Roles' },
  { href: '#restaurants', label: 'Restaurants' },
]

export function SiteHeader() {
  const { session, loading } = useAuth()
  const mobileNavOpen = useUiStore((state) => state.mobileNavOpen)
  const setMobileNavOpen = useUiStore((state) => state.setMobileNavOpen)
  const cartItemCount = useCartStore((state) =>
    state.items.reduce((total, item) => total + item.quantity, 0),
  )

  return (
    <header className="sticky top-0 z-40 border-b border-line/80 bg-paper/90 backdrop-blur">
      <Container className="flex items-center justify-between py-4">
        <Link to="/" className="flex items-center gap-2 text-ink" onClick={() => setMobileNavOpen(false)}>
          <span className="flex h-9 w-9 items-center justify-center rounded-full bg-chili text-white">
            <UtensilsCrossed size={18} aria-hidden />
          </span>
          <span className="font-display text-xl font-semibold tracking-tight">BiteLane</span>
        </Link>

        <nav className="hidden items-center gap-8 text-sm font-medium text-ink-muted md:flex" aria-label="Primary">
          {links.map((link) => (
            <a key={link.href} href={`/${link.href}`} className="hover:text-ink">
              {link.label}
            </a>
          ))}
        </nav>

        <div className="flex items-center gap-1.5 sm:gap-2">
          <Link
            to="/cart"
            className={buttonClassName(
              'ghost',
              'relative min-h-11 min-w-11 px-2.5 py-0 sm:w-auto sm:pr-4 sm:pl-3',
            )}
            aria-label={`Cart, ${cartItemCount} items`}
          >
            <ShoppingCart size={18} aria-hidden />
            <span className="hidden sm:inline">Cart</span>
            <span className="absolute -top-1 -right-1 min-w-5 rounded-full bg-chili px-1 text-center text-[11px] leading-5 text-white">
              {cartItemCount}
            </span>
          </Link>
          {!loading ? (
            session ? (
              <>
                <Link to="/orders" className={buttonClassName('ghost', 'min-h-11 px-3 py-2 text-xs sm:px-4 sm:text-sm')}>
                  Orders
                </Link>
                <Link to="/app" className={buttonClassName('ghost', 'min-h-11 px-3 py-2 text-xs sm:px-4 sm:text-sm')}>
                  Account
                </Link>
              </>
            ) : (
              <Link to="/login" className={buttonClassName('primary', 'min-h-11 px-3.5 py-2 text-xs sm:px-4 sm:text-sm')}>
                Sign in
              </Link>
            )
          ) : null}
          <button
            type="button"
            className="inline-flex h-11 w-11 items-center justify-center rounded-full text-ink md:hidden"
            aria-expanded={mobileNavOpen}
            aria-controls="mobile-nav"
            onClick={() => setMobileNavOpen(!mobileNavOpen)}
          >
            {mobileNavOpen ? <X size={22} /> : <Menu size={22} />}
            <span className="sr-only">Toggle navigation</span>
          </button>
        </div>
      </Container>

      {mobileNavOpen ? (
        <nav id="mobile-nav" className="border-t border-line bg-paper px-5 py-4 md:hidden" aria-label="Mobile">
          <div className="flex flex-col gap-1 text-base">
            {links.map((link) => (
              <a
                key={link.href}
                href={`/${link.href}`}
                className="inline-flex min-h-11 items-center text-ink"
                onClick={() => setMobileNavOpen(false)}
              >
                {link.label}
              </a>
            ))}
          </div>
        </nav>
      ) : null}
    </header>
  )
}
