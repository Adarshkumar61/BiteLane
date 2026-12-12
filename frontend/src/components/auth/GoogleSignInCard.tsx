import { useEffect, useRef, useState } from 'react'
import { useNavigate } from 'react-router-dom'
import { useAuth } from '@/auth/AuthContext'
import { Button } from '@/components/ui/Button'
import { useCurrentProfile } from '@/hooks/useCurrentProfile'
import { ApiError } from '@/lib/api'
import {
  clearSavedOAuthReturnPath,
  resolveAuthenticatedDestination,
} from '@/lib/auth-redirect'

type GoogleSignInCardProps = {
  returnTo: string
}

function getGoogleAuthError(error: unknown): string {
  const message =
    error instanceof Error
      ? error.message
      : typeof error === 'object' &&
          error !== null &&
          'message' in error &&
          typeof error.message === 'string'
        ? error.message
        : ''
  const normalized = message.toLowerCase()

  if (
    normalized.includes('fetch') ||
    normalized.includes('network') ||
    normalized.includes('internet')
  ) {
    return 'We could not reach Google sign-in right now. Check your connection and try again.'
  }
  if (normalized.includes('provider is not enabled') || normalized.includes('unsupported provider')) {
    return 'Google sign-in is not enabled on this Supabase project yet. Contact support or an administrator.'
  }
  if (normalized.includes('not configured')) {
    return 'Authentication is not configured in this environment yet.'
  }
  return message || 'Google sign-in could not be started. Please try again.'
}

export function GoogleSignInCard({ returnTo }: GoogleSignInCardProps) {
  const { session, loading, signInWithGoogle, signOut, isConfigured, initializationError } = useAuth()
  const navigate = useNavigate()
  const [starting, setStarting] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const startingRef = useRef(false)
  const profileQuery = useCurrentProfile({ enabled: Boolean(!loading && session) })

  useEffect(() => {
    if (loading || !session || !profileQuery.data) {
      return
    }
    const target = resolveAuthenticatedDestination(profileQuery.data, returnTo)
    if (!target.preserveReturnPath) {
      clearSavedOAuthReturnPath()
    }
    navigate(target.path, {
      replace: true,
      state: target.preserveReturnPath ? { from: { pathname: returnTo } } : undefined,
    })
  }, [loading, navigate, profileQuery.data, returnTo, session])

  const isSessionExpired = Boolean(
    session &&
      profileQuery.isError &&
      profileQuery.error instanceof ApiError &&
      profileQuery.error.status === 401,
  )

  useEffect(() => {
    if (isSessionExpired) {
      void signOut().catch(() => undefined)
    }
  }, [isSessionExpired, signOut])

  const recoverableSessionError =
    session && profileQuery.isError && !isSessionExpired
      ? profileQuery.error instanceof Error
        ? profileQuery.error.message
        : 'Could not verify your account profile right now.'
      : null

  async function handleContinueWithGoogle() {
    if (startingRef.current || !isConfigured) {
      return
    }
    startingRef.current = true
    setStarting(true)
    setError(null)
    try {
      await signInWithGoogle(returnTo)
    } catch (caught: unknown) {
      setError(getGoogleAuthError(caught))
      startingRef.current = false
      setStarting(false)
    }
  }

  return (
    <section
      className="mt-8 space-y-5 rounded-2xl border border-line bg-card p-6"
      aria-label="Google sign-in"
    >
      <div>
        <h2 className="font-display text-xl font-semibold">
          Sign in or create your account
        </h2>
        <p className="mt-1 text-sm text-ink-muted">
          New and returning customers use the same Google sign-in button. If it is
          your first time on BiteLane, you will add your mobile number and default
          pickup location next—no SMS code required.
        </p>
      </div>

      {session && !isSessionExpired && profileQuery.isPending ? (
        <p className="rounded-xl border border-line bg-paper px-4 py-3 text-sm text-ink-muted" role="status">
          Restoring your active session…
        </p>
      ) : null}

      {recoverableSessionError ? (
        <div className="space-y-3 rounded-xl border border-amber-300 bg-amber-50 p-4 text-sm text-amber-950" role="alert">
          <p className="font-medium">
            You are signed in with Google, but BiteLane could not verify your profile yet.
          </p>
          <p className="text-xs">{recoverableSessionError}</p>
          <div className="flex flex-wrap gap-2">
            <Button
              type="button"
              variant="secondary"
              disabled={profileQuery.isFetching}
              onClick={() => void profileQuery.refetch()}
            >
              {profileQuery.isFetching ? 'Retrying…' : 'Retry verification'}
            </Button>
            <Button
              type="button"
              variant="ghost"
              onClick={() => void signOut().catch(() => undefined)}
            >
              Sign out
            </Button>
          </div>
        </div>
      ) : null}

      <Button
        type="button"
        className="w-full"
        disabled={!isConfigured || starting}
        onClick={() => void handleContinueWithGoogle()}
      >
        {starting ? 'Redirecting to Google…' : 'Continue with Google'}
      </Button>

      {!isConfigured ? (
        <p className="text-sm text-red-700" role="alert">
          Configure VITE_SUPABASE_URL and a Supabase publishable key to enable Google sign-in.
        </p>
      ) : null}

      {error ?? initializationError ? (
        <p className="text-sm text-red-700" role="alert">
          {error ?? initializationError}
        </p>
      ) : null}
    </section>
  )
}
