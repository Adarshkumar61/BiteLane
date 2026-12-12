import { useLocation } from 'react-router-dom'
import { GoogleSignInCard } from '@/components/auth/GoogleSignInCard'
import { AppShell } from '@/components/layout/AppShell'
import { Container } from '@/components/ui/Container'
import { getReturnPathFromLocationState } from '@/lib/auth-redirect'

export function LoginPage() {
  const location = useLocation()
  const returnTo = getReturnPathFromLocationState(location.state, '/app')

  return (
    <AppShell>
      <Container className="max-w-xl py-12 sm:py-16">
        <h1 className="font-display text-3xl font-semibold">Sign in to BiteLane</h1>
        <p className="mt-2 text-ink-muted">
          Use your Google account to sign in or get started in seconds.
        </p>
        <GoogleSignInCard returnTo={returnTo} />
      </Container>
    </AppShell>
  )
}
