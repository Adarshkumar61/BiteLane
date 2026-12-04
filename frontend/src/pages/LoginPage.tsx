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
      <Container className="max-w-xl py-12 sm:py-16">
        <h1 className="font-display text-3xl font-semibold">Sign in</h1>
        <p className="mt-2 text-ink-muted">
          Sign in quickly with your Indian mobile number and a six-digit SMS code.
        </p>
        {!useLegacyLogin ? (
          <section
            className="mt-8 rounded-2xl border border-line bg-card p-6"
            aria-label="Mobile OTP sign-in"
          >
            <h2 className="font-display text-xl font-semibold">
              Continue with mobile OTP
            </h2>
            <p className="mt-1 text-sm text-ink-muted">
              Primary sign-in for customers and linked accounts.
            </p>
            <div className="mt-5">
              <PhoneOtpForm
                mode="sign-in"
                onVerified={() => navigate(getReturnPath(location.state), { replace: true })}
              />
            </div>
          </section>
        ) : (
          <section
            className="mt-8 rounded-2xl border border-line bg-card p-6"
            aria-label="Email and password sign-in"
          >
            <h2 className="font-display text-xl font-semibold">
              Sign in with email
            </h2>
            <p className="mt-1 text-sm text-ink-muted">
              Use your existing email-and-password BiteLane account.
            </p>
            <form className="mt-5 space-y-5" onSubmit={handleSubmit}>
              <label className="block text-sm font-medium">
                Email
                <input
                  className="mt-2 w-full rounded-xl border border-line bg-paper px-4 py-3"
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
                  className="mt-2 w-full rounded-xl border border-line bg-paper px-4 py-3"
                  type="password"
                  autoComplete="current-password"
                  required
                  value={password}
                  onChange={(event) => setPassword(event.target.value)}
                />
              </label>
              <Button
                className="w-full sm:w-auto"
                type="submit"
                disabled={submitting || !isConfigured}
              >
                {submitting ? 'Signing in…' : 'Sign in with email'}
              </Button>
            </form>
          </section>
        )}
        {error ? <p className="mt-4 text-sm text-red-700" role="alert">{error}</p> : null}
        {useLegacyLogin && !isConfigured && !error ? (
          <p className="mt-4 text-sm text-red-700" role="alert">
            Configure the Supabase URL and publishable key to enable sign in.
          </p>
        ) : null}
        <div className="mt-6 border-t border-line pt-5">
          <div className="flex flex-wrap items-center justify-between gap-3">
            <p className="text-sm text-ink-muted">
              {useLegacyLogin
                ? 'Prefer a one-time SMS code?'
                : 'Have an existing email-and-password account?'}
            </p>
            <Button
              variant="ghost"
              onClick={() => {
                setUseLegacyLogin((current) => !current)
                setError(null)
              }}
            >
              {useLegacyLogin ? 'Use mobile OTP instead' : 'Continue with email'}
            </Button>
          </div>
        </div>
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
