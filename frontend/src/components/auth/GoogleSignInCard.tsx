import { useRef, useState } from 'react'
import { useAuth } from '@/auth/AuthContext'
import { Button } from '@/components/ui/Button'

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
  const { signInWithGoogle, isConfigured, initializationError } = useAuth()
  const [starting, setStarting] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const startingRef = useRef(false)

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
