import { useState, type ReactNode } from 'react'
import { LoaderCircle, WifiOff } from 'lucide-react'
import { useLocation } from 'react-router-dom'
import { StickyCartBar } from '@/components/cart/StickyCartBar'
import { StickyActiveOrderBar } from '@/components/orders/StickyActiveOrderBar'
import { SiteFooter } from '@/components/layout/SiteFooter'
import { SiteHeader } from '@/components/layout/SiteHeader'
import { Container } from '@/components/ui/Container'
import { useOnlineStatus } from '@/hooks/useOnlineStatus'
import { shouldShowStickyCartBar } from '@/lib/cart-ui'
import { useBackendWakeStore } from '@/stores/backend-wake-store'
import { useCartStore } from '@/stores/cart-store'

export function AppShell({ children }: { children: ReactNode }) {
  const isOnline = useOnlineStatus()
  const isWaking = useBackendWakeStore((state) => state.isWaking)
  const location = useLocation()
  const cartItemCount = useCartStore((state) =>
    state.items.reduce((total, entry) => total + entry.quantity, 0),
  )
  const hasStickyCartBar = shouldShowStickyCartBar(
    location.pathname,
    cartItemCount,
  )

  const [hasStickyActiveOrderBar, setHasStickyActiveOrderBar] = useState(false)

  const bottomPaddingClass =
    hasStickyCartBar && hasStickyActiveOrderBar
      ? 'pb-[calc(10rem+env(safe-area-inset-bottom))] sm:pb-[calc(11rem+env(safe-area-inset-bottom))]'
      : hasStickyCartBar
        ? 'pb-[calc(7.5rem+env(safe-area-inset-bottom))] sm:pb-[calc(5.5rem+env(safe-area-inset-bottom))]'
        : hasStickyActiveOrderBar
          ? 'pb-[calc(6rem+env(safe-area-inset-bottom))] sm:pb-[calc(6.5rem+env(safe-area-inset-bottom))]'
          : 'pb-[calc(5.5rem+env(safe-area-inset-bottom))]'

  return (
    <div className={`flex min-h-svh flex-col ${bottomPaddingClass}`}>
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
      ) : isWaking ? (
        <div
          role="status"
          aria-live="polite"
          className="border-b border-line bg-paper text-ink"
        >
          <Container className="flex items-center gap-2.5 py-2.5 text-xs font-medium sm:text-sm">
            <LoaderCircle size={16} className="shrink-0 animate-spin" aria-hidden />
            <span>
              Waking up BiteLane server — this can take up to 30 seconds on first load…
            </span>
          </Container>
        </div>
      ) : null}
      <main className="flex-1">{children}</main>
      <SiteFooter />
      <StickyActiveOrderBar
        elevatedAboveCart={hasStickyCartBar}
        onVisibilityChange={setHasStickyActiveOrderBar}
      />
      <StickyCartBar />
    </div>
  )
}
