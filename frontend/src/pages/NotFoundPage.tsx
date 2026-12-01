import { Link } from 'react-router-dom'
import { AppShell } from '@/components/layout/AppShell'
import { buttonClassName } from '@/components/ui/Button'
import { Container } from '@/components/ui/Container'

export function NotFoundPage() {
  return (
    <AppShell>
      <Container className="py-24 text-center">
        <p className="text-sm font-semibold tracking-[0.2em] text-chili uppercase">404</p>
        <h1 className="mt-4 font-display text-4xl">This lane does not exist.</h1>
        <p className="mx-auto mt-4 max-w-md text-ink-muted">
          The page you requested is not part of the BiteLane application.
        </p>
        <Link to="/" className={buttonClassName('primary', 'mt-8')}>
          Back to BiteLane
        </Link>
      </Container>
    </AppShell>
  )
}
