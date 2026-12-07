import type { ReactNode } from 'react'
import { WifiOff } from 'lucide-react'
import { SiteFooter } from '@/components/layout/SiteFooter'
import { SiteHeader } from '@/components/layout/SiteHeader'
import { Container } from '@/components/ui/Container'
import { useOnlineStatus } from '@/hooks/useOnlineStatus'

export function AppShell({ children }: { children: ReactNode }) {
  const isOnline = useOnlineStatus()

  return (
    <div className="flex min-h-svh flex-col">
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
    </div>
  )
}
