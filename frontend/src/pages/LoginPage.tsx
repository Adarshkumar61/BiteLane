import { Link, useLocation, useNavigate } from 'react-router-dom'
import { AppShell } from '@/components/layout/AppShell'
import { buttonClassName } from '@/components/ui/Button'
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
  const { initializationError } = useAuth()
  const navigate = useNavigate()
  const location = useLocation()

  return (
    <AppShell>
      <Container className="max-w-xl py-12 sm:py-16">
        <h1 className="font-display text-3xl font-semibold">Sign in</h1>
        <p className="mt-2 text-ink-muted">
          Sign in with your Indian mobile number and a six-digit SMS code.
        </p>
        <section
          className="mt-8 rounded-2xl border border-line bg-card p-6"
          aria-label="Mobile OTP sign-in"
        >
          <h2 className="font-display text-xl font-semibold">
            Sign in with mobile OTP
          </h2>
          <p className="mt-1 text-sm text-ink-muted">
            Enter your registered mobile number to access your account and order history.
          </p>
          <div className="mt-5">
            <PhoneOtpForm
              mode="sign-in"
              onVerified={() => navigate(getReturnPath(location.state), { replace: true })}
            />
          </div>
        </section>
        {initializationError ? (
          <p className="mt-4 text-sm text-red-700" role="alert">
            {initializationError}
          </p>
        ) : null}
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
