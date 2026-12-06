import { useEffect } from 'react'
import { useLocation, useNavigate } from 'react-router-dom'
import { useAuth } from '@/auth/AuthContext'
import { GoogleSignInCard } from '@/components/auth/GoogleSignInCard'
import { AppShell } from '@/components/layout/AppShell'
import { Container } from '@/components/ui/Container'
import { getReturnPathFromLocationState } from '@/lib/auth-redirect'

export function SignupPage() {
  const { session, loading } = useAuth()
  const location = useLocation()
  const navigate = useNavigate()
  const returnTo = getReturnPathFromLocationState(location.state, '/app')

  useEffect(() => {
    if (!loading && session) {
      navigate(returnTo, { replace: true })
    }
  }, [loading, navigate, returnTo, session])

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
