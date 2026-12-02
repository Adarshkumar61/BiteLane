import { useEffect } from 'react'
import { Link, useLocation, useNavigate } from 'react-router-dom'
import { useAuth } from '@/auth/AuthContext'
import { AppShell } from '@/components/layout/AppShell'
import { buttonClassName } from '@/components/ui/Button'
import { Container } from '@/components/ui/Container'

type CallbackResult =
  | { status: 'pending' }
  | { status: 'error'; message: string }
  | { status: 'no-session' }

function getCallbackError(hasSession: boolean): string | null {
  const search = new URLSearchParams(window.location.search)
  const hash = new URLSearchParams(window.location.hash.slice(1))
  const params = [search, hash]
  const errorValues = params.flatMap((values) => [
    values.get('error'),
    values.get('error_code'),
    values.get('error_description'),
  ])
  const hasError = errorValues.some(Boolean)
  const hasUnexchangedCode = search.has('code') && !hasSession

  if (!hasError && !hasUnexchangedCode) {
    return null
  }

  const errorText = errorValues.filter(Boolean).join(' ').toLowerCase()
  if (/expired|already(?:\s+\w+)?\s+used|otp_expired/.test(errorText)) {
    return 'This verification link has expired or has already been used. If you have already verified your email, sign in; otherwise, sign up again to get a new link.'
  }

  return 'This verification link is invalid or could not be used. Sign in if your email is already verified, or sign up again to request a new link.'
}

export function AuthCallbackPage() {
  const { session, loading } = useAuth()
  const location = useLocation()
  const navigate = useNavigate()
  const savedResult = getSavedResult(location.state)
  const callbackError = loading ? null : getCallbackError(Boolean(session))
  const result: CallbackResult = loading
    ? { status: 'pending' }
    : callbackError
      ? { status: 'error', message: callbackError }
      : session
        ? { status: 'pending' }
        : savedResult ?? { status: 'no-session' }

  useEffect(() => {
    if (loading) {
      return
    }

    if (savedResult?.status === 'error') {
      return
    }
    if (callbackError) {
      navigate('/auth/callback', {
        replace: true,
        state: { verificationResult: { status: 'error', message: callbackError } },
      })
      return
    }
    if (session) {
      navigate('/app', { replace: true })
      return
    }

    if (savedResult?.status === 'no-session') {
      return
    }

    if (window.location.search || window.location.hash) {
      navigate('/auth/callback', {
        replace: true,
        state: { verificationResult: { status: 'no-session' } },
      })
    }
  }, [callbackError, loading, navigate, savedResult, session])

  return (
    <AppShell>
      <Container className="max-w-xl py-16">
        {result.status === 'pending' ? (
          <>
            <h1 className="font-display text-3xl font-semibold">Verifying your email</h1>
            <p className="mt-3 text-ink-muted" role="status">
              Please wait while we finish signing you in.
            </p>
          </>
        ) : result.status === 'error' ? (
          <>
            <h1 className="font-display text-3xl font-semibold">
              Verification link problem
            </h1>
            <p className="mt-3 text-sm text-red-700" role="alert">
              {result.message}
            </p>
            <Link
              className={buttonClassName('primary', 'mt-6 inline-flex px-4 py-2')}
              to="/login"
            >
              Sign in
            </Link>
          </>
        ) : (
          <>
            <h1 className="font-display text-3xl font-semibold">
              Email verification complete
            </h1>
            <p className="mt-3 text-ink-muted" role="status">
              Your verification link was processed, but no active session is available.
              Sign in to continue.
            </p>
            <Link
              className={buttonClassName('primary', 'mt-6 inline-flex px-4 py-2')}
              to="/login"
            >
              Sign in
            </Link>
          </>
        )}
      </Container>
    </AppShell>
  )
}

function getSavedResult(state: unknown): CallbackResult | null {
  if (
    typeof state !== 'object' ||
    state === null ||
    !('verificationResult' in state)
  ) {
    return null
  }

  const saved = state.verificationResult
  if (typeof saved !== 'object' || saved === null || !('status' in saved)) {
    return null
  }
  if (saved.status === 'no-session') {
    return { status: 'no-session' }
  }
  if (
    saved.status === 'error' &&
    'message' in saved &&
    typeof saved.message === 'string'
  ) {
    return { status: 'error', message: saved.message }
  }
  return null
}
