import { useEffect, useState } from 'react'
import { useQueryClient } from '@tanstack/react-query'
import { useLocation, useNavigate } from 'react-router-dom'
import { PROFILE_QUERY_STALE_TIME_MS } from '@/app/query-client'
import { useAuth } from '@/auth/AuthContext'
import { ProfileForm } from '@/components/auth/ProfileForm'
import { AppShell } from '@/components/layout/AppShell'
import { Button } from '@/components/ui/Button'
import { Container } from '@/components/ui/Container'
import { Skeleton } from '@/components/ui/Skeleton'
import { ApiError, fetchCurrentProfile } from '@/lib/api'
import {
  clearSavedOAuthReturnPath,
  getReturnPathFromLocationState,
  peekSavedOAuthReturnPath,
  resolveAuthenticatedDestination,
} from '@/lib/auth-redirect'
import type { Profile } from '@/types'

function extractGoogleMetadataName(userMetadata: unknown): string | null {
  if (typeof userMetadata !== 'object' || userMetadata === null) {
    return null
  }
  const record = userMetadata as Record<string, unknown>
  for (const key of ['full_name', 'name'] as const) {
    const candidate = record[key]
    if (typeof candidate === 'string' && candidate.trim()) {
      return candidate.trim()
    }
  }
  return null
}

export function CompleteProfilePage() {
  const { session, signOut } = useAuth()
  const location = useLocation()
  const navigate = useNavigate()
  const queryClient = useQueryClient()
  const userId = session?.user.id

  const [loadedState, setLoadedState] = useState<{
    userId: string
    profile: Profile | null
    error: string | null
    statusCode: number | null
  } | null>(null)
  const [reloadNonce, setReloadNonce] = useState(0)

  const returnPath = getReturnPathFromLocationState(
    location.state,
    peekSavedOAuthReturnPath('/app'),
  )

  useEffect(() => {
    if (!userId) {
      return
    }
    const controller = new AbortController()
    let active = true
    void queryClient
      .fetchQuery({
        queryKey: ['current-profile', userId],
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
          navigate(destination.path, { replace: true })
          return
        }
        setLoadedState({
          userId,
          profile,
          error: null,
          statusCode: 200,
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
          navigate('/login', { replace: true, state: { from: location } })
          return
        }
        setLoadedState({
          userId,
          profile: null,
          error:
            caught instanceof Error
              ? caught.message
              : 'Could not load your account details.',
          statusCode: caught instanceof ApiError ? caught.status : null,
        })
      })
    return () => {
      active = false
      controller.abort()
    }
  }, [location, navigate, queryClient, reloadNonce, returnPath, signOut, userId])

  const currentLoaded = loadedState?.userId === userId ? loadedState : null
  const googleName = extractGoogleMetadataName(session?.user.user_metadata)

  return (
    <AppShell>
      <Container className="max-w-xl py-12 sm:py-16">
        <h1 className="font-display text-3xl font-semibold">
          Complete your profile
        </h1>
        <p className="mt-2 text-ink-muted">
          Add your name, mobile number, and usual Campus or Outside Campus location to
          finish setting up your BiteLane account.
        </p>

        {!currentLoaded ? (
          <div className="mt-8 space-y-4 rounded-2xl border border-line bg-card p-6" role="status">
            <Skeleton className="h-5 w-40" />
            <Skeleton className="h-11 w-full rounded-xl" />
            <Skeleton className="h-11 w-full rounded-xl" />
            <span className="sr-only">Loading your profile…</span>
          </div>
        ) : currentLoaded.error ? (
          <section className="mt-8 space-y-4 rounded-2xl border border-line bg-card p-6">
            <p className="text-sm text-red-700" role="alert">
              {currentLoaded.error}
            </p>
            <div className="flex flex-wrap gap-3">
              {currentLoaded.statusCode !== 403 ? (
                <Button
                  type="button"
                  onClick={() => {
                    if (userId) {
                      queryClient.removeQueries({
                        queryKey: ['current-profile', userId],
                        exact: true,
                      })
                    }
                    setLoadedState(null)
                    setReloadNonce((n) => n + 1)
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
        ) : currentLoaded.profile ? (
          <section
            className="mt-8 rounded-2xl border border-line bg-card p-6"
            aria-label="Customer profile completion"
          >
            <ProfileForm
              key={currentLoaded.profile.id}
              profile={currentLoaded.profile}
              initialGoogleName={googleName}
              mode="complete"
              onSaved={(savedProfile) => {
                if (userId) {
                  queryClient.setQueryData(['current-profile', userId], savedProfile)
                }
                clearSavedOAuthReturnPath()
                navigate(returnPath, { replace: true })
              }}
            />
            <div className="mt-6 border-t border-line pt-4">
              <Button
                type="button"
                variant="ghost"
                className="px-3 py-1.5 text-xs"
                onClick={() =>
                  void signOut()
                    .catch(() => undefined)
                    .finally(() => {
                      navigate('/login', { replace: true })
                    })
                }
              >
                Sign out and switch Google account
              </Button>
            </div>
          </section>
        ) : null}
      </Container>
    </AppShell>
  )
}
