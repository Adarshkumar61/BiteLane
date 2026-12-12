import { QueryClientContext } from '@tanstack/react-query'
import { useContext, useEffect, useState, type ReactNode } from 'react'
import { Link, Navigate, useLocation, useNavigate } from 'react-router-dom'
import { PROFILE_QUERY_STALE_TIME_MS } from '@/app/query-client'
import { useAuth } from '@/auth/AuthContext'
import { Button, buttonClassName } from '@/components/ui/Button'
import { RouteSuspenseFallback } from '@/components/ui/Skeleton'
import { ApiError, fetchCurrentProfile } from '@/lib/api'
import type { Profile, UserRole } from '@/types'

type ProfileCheck =
  | { userId: string; profile: Profile }
  | { userId: string; error: unknown }

type ProtectedRouteProps = {
  children: ReactNode
  allowedRole?: UserRole
  requireCompleteProfile?: boolean
  requireRestaurantAccess?: boolean
}

export function ProtectedRoute({
  children,
  allowedRole,
  requireCompleteProfile = false,
  requireRestaurantAccess = false,
}: ProtectedRouteProps) {
  const { session, loading, signOut } = useAuth()
  const location = useLocation()
  const navigate = useNavigate()
  const optionalQueryClient = useContext(QueryClientContext)
  const [profileCheck, setProfileCheck] = useState<ProfileCheck | null>(null)
  const [reloadNonce, setReloadNonce] = useState(0)
  const userId = session?.user.id
  const needsProfileCheck = Boolean(
    allowedRole || requireCompleteProfile || requireRestaurantAccess,
  )

  useEffect(() => {
    if (!needsProfileCheck || !userId) {
      return
    }

    const controller = new AbortController()
    let active = true
    const loadProfile = optionalQueryClient
      ? optionalQueryClient.fetchQuery({
          queryKey: ['current-profile', userId],
          queryFn: ({ signal }) => fetchCurrentProfile({ signal }),
          staleTime: PROFILE_QUERY_STALE_TIME_MS,
        })
      : fetchCurrentProfile({ signal: controller.signal })

    void loadProfile
      .then((profile) => {
        if (active) {
          setProfileCheck({ userId, profile })
        }
      })
      .catch((error: unknown) => {
        if (active && !(error instanceof DOMException && error.name === 'AbortError')) {
          setProfileCheck({ userId, error })
        }
      })

    return () => {
      active = false
      controller.abort()
    }
  }, [needsProfileCheck, optionalQueryClient, reloadNonce, userId])

  useEffect(() => {
    if (!optionalQueryClient || !needsProfileCheck || !userId) {
      return
    }
    const cache = optionalQueryClient.getQueryCache()
    return cache.subscribe((event) => {
      const key = event?.query?.queryKey
      if (
        Array.isArray(key) &&
        key[0] === 'current-profile' &&
        key[1] === userId
      ) {
        const state = event.query.state
        if (state.status === 'success' && state.data) {
          setProfileCheck({ userId, profile: state.data as Profile })
        } else if (state.status === 'error' && state.error) {
          setProfileCheck({ userId, error: state.error })
        }
      }
    })
  }, [needsProfileCheck, optionalQueryClient, userId])

  const isUnauthorizedError = Boolean(
    userId &&
      profileCheck &&
      profileCheck.userId === userId &&
      'error' in profileCheck &&
      profileCheck.error instanceof ApiError &&
      profileCheck.error.status === 401,
  )

  useEffect(() => {
    if (isUnauthorizedError && session) {
      void signOut().catch(() => undefined)
    }
  }, [isUnauthorizedError, session, signOut])

  if (loading) {
    return (
      <div role="status" aria-busy="true">
        <span className="sr-only">Restoring session…</span>
        <RouteSuspenseFallback />
      </div>
    )
  }

  if (!session) {
    return <Navigate to="/login" replace state={{ from: location }} />
  }

  if (!needsProfileCheck) {
    return children
  }

  if (!userId || profileCheck?.userId !== userId) {
    return (
      <div role="status" aria-busy="true">
        <span className="sr-only">Checking your account…</span>
        <RouteSuspenseFallback />
      </div>
    )
  }

  if ('error' in profileCheck) {
    if (profileCheck.error instanceof ApiError && profileCheck.error.status === 401) {
      return <Navigate to="/login" replace state={{ from: location }} />
    }
    if (profileCheck.error instanceof ApiError && profileCheck.error.status === 403) {
      return (
        <div className="mx-auto max-w-md p-8 text-center">
          <p className="text-sm text-red-700" role="alert">
            {profileCheck.error.message || 'Your account access is unavailable or suspended.'}
          </p>
          <div className="mt-4 flex flex-wrap justify-center gap-3">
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
        </div>
      )
    }
    const detail =
      profileCheck.error instanceof Error && profileCheck.error.message
        ? profileCheck.error.message
        : null
    return (
      <div className="mx-auto max-w-md p-8 text-center">
        <p className="text-sm font-medium text-red-700" role="alert">
          We could not verify your account details. Please try again.
        </p>
        {detail ? (
          <p className="mt-2 text-xs text-ink-muted">{detail}</p>
        ) : null}
        <div className="mt-5 flex flex-wrap justify-center gap-3">
          <Button
            type="button"
            onClick={() => {
              if (optionalQueryClient && userId) {
                optionalQueryClient.removeQueries({
                  queryKey: ['current-profile', userId],
                  exact: true,
                })
              }
              setProfileCheck(null)
              setReloadNonce((n) => n + 1)
            }}
          >
            Retry
          </Button>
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
          {location.pathname === '/app' ? (
            <Link className={buttonClassName('ghost')} to="/">
              Back to home
            </Link>
          ) : (
            <Link className={buttonClassName('ghost')} to="/app">
              Return to account
            </Link>
          )}
        </div>
      </div>
    )
  }

  if (allowedRole && profileCheck.profile.role !== allowedRole) {
    return <Navigate to="/app" replace />
  }

  if (
    requireRestaurantAccess &&
    (profileCheck.profile.role !== 'customer' ||
      !profileCheck.profile.has_restaurant_access)
  ) {
    return <Navigate to="/app" replace />
  }

  if (
    requireCompleteProfile &&
    profileCheck.profile.role === 'customer' &&
    !profileCheck.profile.has_restaurant_access &&
    !profileCheck.profile.profile_completed
  ) {
    return (
      <Navigate
        to="/complete-profile"
        replace
        state={{ from: location }}
      />
    )
  }

  return children
}
