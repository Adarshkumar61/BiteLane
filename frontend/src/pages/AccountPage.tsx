import { useState } from 'react'
import { useNavigate } from 'react-router-dom'
import { useAuth } from '@/auth/AuthContext'
import { AppShell } from '@/components/layout/AppShell'
import { Button } from '@/components/ui/Button'
import { Container } from '@/components/ui/Container'

export function AccountPage() {
  const { session, signOut } = useAuth()
  const [error, setError] = useState<string | null>(null)
  const [submitting, setSubmitting] = useState(false)
  const navigate = useNavigate()

  async function handleSignOut() {
    setError(null)
    setSubmitting(true)
    try {
      await signOut()
      navigate('/', { replace: true })
    } catch (caught: unknown) {
      setError(caught instanceof Error ? caught.message : 'Sign out failed.')
    } finally {
      setSubmitting(false)
    }
  }

  return (
    <AppShell>
      <Container className="max-w-xl py-16">
        <h1 className="font-display text-3xl font-semibold">Account</h1>
        <p className="mt-3 text-ink-muted">
          Signed in as {session?.user.email ?? 'your account'}.
        </p>
        {error ? <p className="mt-4 text-sm text-red-700" role="alert">{error}</p> : null}
        <Button className="mt-6" disabled={submitting} onClick={() => void handleSignOut()}>
          {submitting ? 'Signing out…' : 'Sign out'}
        </Button>
      </Container>
    </AppShell>
  )
}
