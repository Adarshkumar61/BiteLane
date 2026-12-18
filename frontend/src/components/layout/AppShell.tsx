import type { ReactNode } from 'react'
import { WifiOff } from 'lucide-react'
import { useLocation } from 'react-router-dom'
import { StickyCartBar } from '@/components/cart/StickyCartBar'
import { SiteFooter } from '@/components/layout/SiteFooter'
import { SiteHeader } from '@/components/layout/SiteHeader'
import { Container } from '@/components/ui/Container'
import { useOnlineStatus } from '@/hooks/useOnlineStatus'
import { shouldShowStickyCartBar } from '@/lib/cart-ui'
import { useCartStore } from '@/stores/cart-store'

export function AppShell({ children }: { children: ReactNode }) {
  const isOnline = useOnlineStatus()
  const location = useLocation()
  const cartItemCount = useCartStore((state) =>
    state.items.reduce((total, entry) => total + entry.quantity, 0),
  )
  const hasStickyCartBar = shouldShowStickyCartBar(
    location.pathname,
    cartItemCount,
  )

  return (
    <div
      className={
        hasStickyCartBar
          ? 'flex min-h-svh flex-col pb-[calc(7.5rem+env(safe-area-inset-bottom))] sm:pb-[calc(5.5rem+env(safe-area-inset-bottom))]'
          : 'flex min-h-svh flex-col'
      }
    >
      <SiteHeader />
      {!isOnline ? (
        <div
          role="status"
          aria-live="polite"
          className="border-b border-amber-300 bg-amber-50 text-amber-950"
        >
          <Container className="flex items-center gap-2.5 py-2.5 text-xs font-medium sm:text-sm">
            <WifiOff size={16} className="shrink-0" aria-hidden />
            <span>
              You&apos;re offline. Previously opened pages remain visible, while checkout and live order updates need an active connection.
            </span>
          </Container>
        </div>
      ) : null}
      <main className="flex-1">{children}</main>
      <SiteFooter />
      <StickyCartBar />
    </div>
  )
}
