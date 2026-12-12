import { useLocation } from 'react-router-dom'
import { GoogleSignInCard } from '@/components/auth/GoogleSignInCard'
import { AppShell } from '@/components/layout/AppShell'
import { Container } from '@/components/ui/Container'
import { getReturnPathFromLocationState } from '@/lib/auth-redirect'

export function SignupPage() {
  const location = useLocation()
  const returnTo = getReturnPathFromLocationState(location.state, '/app')

  return (
    <AppShell>
      <Container className="max-w-xl py-12 sm:py-16">
        <h1 className="font-display text-3xl font-semibold">Get started on BiteLane</h1>
        <p className="mt-2 text-ink-muted">
          Continue with your Google account. Returning customers sign in with the same
          button to keep their existing account and order history.
        </p>
        <GoogleSignInCard returnTo={returnTo} />
      </Container>
    </AppShell>
  )
}
