import { useEffect, useState } from 'react'
import { useQueryClient } from '@tanstack/react-query'
import { Link, useNavigate } from 'react-router-dom'
import { PROFILE_QUERY_STALE_TIME_MS } from '@/app/query-client'
import { useAuth } from '@/auth/AuthContext'
import { AppShell } from '@/components/layout/AppShell'
import { Button, buttonClassName } from '@/components/ui/Button'
import { Container } from '@/components/ui/Container'
import { Skeleton } from '@/components/ui/Skeleton'
import { ApiError, fetchCurrentProfile } from '@/lib/api'
import {
  clearSavedOAuthReturnPath,
  peekSavedOAuthReturnPath,
  resolveAuthenticatedDestination,
} from '@/lib/auth-redirect'

type CallbackProblem =
  | { kind: 'cancelled'; message: string }
  | { kind: 'error'; message: string }

function classifyOAuthCallbackFailure(
  hasSession: boolean,
  initializationError: string | null,
): CallbackProblem | null {
  const search = new URLSearchParams(window.location.search)
  const hash = new URLSearchParams(window.location.hash.slice(1))
  const error = search.get('error') ?? hash.get('error')
  const errorCode = search.get('error_code') ?? hash.get('error_code')
  const description =
    search.get('error_description') ?? hash.get('error_description')

  const combined = [error, errorCode, description, initializationError]
    .filter(Boolean)
    .join(' ')
    .toLowerCase()

  if (
    error === 'access_denied' ||
    /access_denied|user_cancelled|cancelled|canceled/.test(combined)
  ) {
    return {
      kind: 'cancelled',
      message: 'Google sign-in was cancelled. No changes were made to your account.',
    }
  }

  if (error || errorCode || description || initializationError) {
    if (/expired|invalid_grant|bad_oauth_state|flow_state/.test(combined)) {
      return {
        kind: 'error',
        message: 'This Google sign-in attempt has expired or is invalid. Please try again.',
      }
    }
    return {
      kind: 'error',
      message: 'Google sign-in could not be completed. Please try again.',
    }
  }

  if (search.has('code') && !hasSession) {
    return {
      kind: 'error',
      message:
        'Google sign-in returned a callback code that expired or could not be verified. Please try again.',
    }
  }

  if (!hasSession) {
    return {
      kind: 'error',
      message: 'No active Google sign-in session was found. Please sign in again.',
    }
  }

  return null
}

export function AuthCallbackPage() {
  const { session, loading, initializationError, signOut } = useAuth()
  const navigate = useNavigate()
  const queryClient = useQueryClient()
  const [profileLookupState, setProfileLookupState] = useState<{
    error: string
    blocked: boolean
  } | null>(null)
  const [retryNonce, setRetryNonce] = useState(0)

  const callbackFailure = loading
    ? null
    : classifyOAuthCallbackFailure(Boolean(session), initializationError)

  useEffect(() => {
    if (loading || callbackFailure || !session) {
      return
    }

    const controller = new AbortController()
    let active = true
    const returnPath = peekSavedOAuthReturnPath('/app')

    void queryClient
      .fetchQuery({
        queryKey: ['current-profile', session.user.id],
        queryFn: ({ signal }) => fetchCurrentProfile({ signal }),
        staleTime: PROFILE_QUERY_STALE_TIME_MS,
      })
      .then((profile) => {
        if (!active) {
          return
        }
        const destination = resolveAuthenticatedDestination(profile, returnPath)
        if (!destination.preserveReturnPath) {
          clearSavedOAuthReturnPath()
        }
        navigate(destination.path, {
          replace: true,
          state: destination.preserveReturnPath
            ? { from: { pathname: returnPath } }
            : undefined,
        })
      })
      .catch((caught: unknown) => {
        if (
          !active ||
          (caught instanceof DOMException && caught.name === 'AbortError')
        ) {
          return
        }
        if (caught instanceof ApiError && caught.status === 401) {
          void signOut().catch(() => undefined)
          setProfileLookupState({
            error: 'Your session expired before sign-in finished. Please sign in again.',
            blocked: true,
          })
          return
        }
        if (caught instanceof ApiError && caught.status === 403) {
          setProfileLookupState({
            error:
              caught.message ||
              'Your BiteLane account is suspended or not yet provisioned.',
            blocked: true,
          })
          return
        }
        setProfileLookupState({
          error:
            caught instanceof Error
              ? caught.message
              : 'Could not verify your account profile. Please try again.',
          blocked: false,
        })
      })

    return () => {
      active = false
      controller.abort()
    }
  }, [callbackFailure, loading, navigate, queryClient, retryNonce, session, signOut])

  return (
    <AppShell>
      <Container className="max-w-xl py-16">
        {loading || (!callbackFailure && session && !profileLookupState) ? (
          <section className="space-y-4 rounded-2xl border border-line bg-card p-6" role="status">
            <h1 className="font-display text-3xl font-semibold">
              Finishing Google sign-in
            </h1>
            <p className="text-ink-muted">
              Please wait while we verify your session and check your account.
            </p>
            <Skeleton className="h-4 w-48" />
          </section>
        ) : callbackFailure ? (
          <section className="space-y-4 rounded-2xl border border-line bg-card p-6">
            <h1 className="font-display text-3xl font-semibold">
              {callbackFailure.kind === 'cancelled'
                ? 'Google sign-in cancelled'
                : 'Google sign-in problem'}
            </h1>
            <p
              className={
                callbackFailure.kind === 'cancelled'
                  ? 'text-sm text-ink-muted'
                  : 'text-sm text-red-700'
              }
              role={callbackFailure.kind === 'cancelled' ? 'status' : 'alert'}
            >
              {callbackFailure.message}
            </p>
            <div className="flex flex-wrap gap-3 pt-2">
              <Link className={buttonClassName('primary', 'px-4 py-2')} to="/login">
                Continue with Google
              </Link>
              <Link className={buttonClassName('ghost', 'px-4 py-2')} to="/">
                Back to home
              </Link>
            </div>
          </section>
        ) : (
          <section className="space-y-4 rounded-2xl border border-line bg-card p-6">
            <h1 className="font-display text-3xl font-semibold">
              Could not finish signing in
            </h1>
            <p className="text-sm text-red-700" role="alert">
              {profileLookupState?.error ?? 'Account check failed.'}
            </p>
            <div className="flex flex-wrap gap-3 pt-2">
              {!profileLookupState?.blocked ? (
                <Button
                  type="button"
                  onClick={() => {
                    if (session?.user.id) {
                      queryClient.removeQueries({
                        queryKey: ['current-profile', session.user.id],
                        exact: true,
                      })
                    }
                    setProfileLookupState(null)
                    setRetryNonce((n) => n + 1)
                  }}
                >
                  Retry
                </Button>
              ) : null}
              <Button
                type="button"
                variant="secondary"
                onClick={() =>
                  void signOut()
                    .catch(() => undefined)
                    .finally(() => {
                      navigate('/login', { replace: true })
                    })
                }
              >
                Sign out
              </Button>
            </div>
          </section>
        )}
      </Container>
    </AppShell>
  )
}
