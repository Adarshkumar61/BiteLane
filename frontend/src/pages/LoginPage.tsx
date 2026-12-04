import { useState, type FormEvent } from 'react'
import { Link, useLocation, useNavigate } from 'react-router-dom'
import { AppShell } from '@/components/layout/AppShell'
import { Button, buttonClassName } from '@/components/ui/Button'
import { Container } from '@/components/ui/Container'
import { useAuth } from '@/auth/AuthContext'
import { PhoneOtpForm } from '@/components/auth/PhoneOtpForm'

function getReturnPath(state: unknown): string {
  if (typeof state !== 'object' || state === null || !('from' in state)) {
    return '/app'
  }
  const from = state.from
  if (typeof from !== 'object' || from === null || !('pathname' in from)) {
    return '/app'
  }
  const requestedPath = from.pathname
  if (typeof requestedPath !== 'string') {
    return '/app'
  }
  return requestedPath.startsWith('/') && !requestedPath.startsWith('//')
    ? requestedPath
    : '/app'
}

export function LoginPage() {
  const { signIn, isConfigured, initializationError } = useAuth()
  const [email, setEmail] = useState('')
  const [password, setPassword] = useState('')
  const [error, setError] = useState<string | null>(initializationError)
  const [submitting, setSubmitting] = useState(false)
  const [useLegacyLogin, setUseLegacyLogin] = useState(false)
  const navigate = useNavigate()
  const location = useLocation()

  async function handleSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    setError(null)
    setSubmitting(true)
    try {
      await signIn(email, password)
      navigate(getReturnPath(location.state), { replace: true })
    } catch (caught: unknown) {
      setError(caught instanceof Error ? caught.message : 'Sign in failed.')
    } finally {
      setSubmitting(false)
    }
  }

  return (
    <AppShell>
      <Container className="max-w-xl py-16">
        <h1 className="font-display text-3xl font-semibold">Sign in</h1>
        <p className="mt-2 text-ink-muted">
          Sign in with your mobile number and a one-time code.
        </p>
        {!useLegacyLogin ? (
          <div className="mt-8">
            <PhoneOtpForm
              mode="sign-in"
              onVerified={() => navigate(getReturnPath(location.state), { replace: true })}
            />
          </div>
        ) : (
          <form className="mt-8 space-y-5" onSubmit={handleSubmit}>
            <label className="block text-sm font-medium">
              Email
              <input
                className="mt-2 w-full rounded-xl border border-line bg-card px-4 py-3"
                type="email"
                autoComplete="email"
                required
                value={email}
                onChange={(event) => setEmail(event.target.value)}
              />
            </label>
            <label className="block text-sm font-medium">
              Password
              <input
                className="mt-2 w-full rounded-xl border border-line bg-card px-4 py-3"
                type="password"
                autoComplete="current-password"
                required
                value={password}
                onChange={(event) => setPassword(event.target.value)}
              />
            </label>
            <Button type="submit" disabled={submitting || !isConfigured}>
              {submitting ? 'Signing in…' : 'Sign in with email'}
            </Button>
          </form>
        )}
        {error ? <p className="mt-4 text-sm text-red-700" role="alert">{error}</p> : null}
        {useLegacyLogin && !isConfigured && !error ? (
          <p className="mt-4 text-sm text-red-700" role="alert">
            Configure the Supabase URL and publishable key to enable sign in.
          </p>
        ) : null}
        <p className="mt-5 text-sm text-ink-muted">
          Have an older email-and-password account?{' '}
          <button
            className="underline underline-offset-2"
            type="button"
            onClick={() => {
              setUseLegacyLogin((current) => !current)
              setError(null)
            }}
          >
            {useLegacyLogin ? 'Use phone sign-in' : 'Sign in with email and password'}
          </button>
          {useLegacyLogin ? (
            <span> to access your existing account and order history.</span>
          ) : null}
        </p>
        <p className="mt-6 text-sm text-ink-muted">
          New to BiteLane?{' '}
          <Link className={buttonClassName('ghost', 'px-3 py-1')} to="/signup">
            Create an account
          </Link>
        </p>
      </Container>
    </AppShell>
  )
}
